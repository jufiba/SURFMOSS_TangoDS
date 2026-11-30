# -*- coding: utf-8 -*-
#
# This file is part of the MotorApertura project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" MotorApertura

Stepper driving a LEEM aperture, through an Arduino with a DRV8825 step/dir
driver and two Omron EE-SX770 slot sensors as limit switches, on a
USB-serial link. Home-made hardware: this file, README.md and
firmware/MotorApertura/MotorApertura.ino are the specification.

There are two of these, contrast and illumination, one board each. The two
boards are identical CH340 clones and report an identical USB serial number,
so the port name cannot tell them apart; each board carries the name of its
aperture in its identity line and ExpectedIdentity is what makes a swapped
cable a FAULT at start-up rather than the wrong aperture moving.

SIGN: a positive step count drives the aperture IN, towards the end flag; a
negative one drives it OUT, towards the zero flag. This is the opposite of
protocol version 1, which is why the version is checked and not merely the
name.

The aperture has four working positions -- out of the beam, and three holes
of decreasing size. Those live here, in PresetPositions, rather than in the
board: a position that has drifted is then a number typed into Jive, not a
reflash -- and reflashing means either unplugging the board from the Pi or
putting an AVR toolchain into the shared NFS root that every Pi boots from.
The Tango database is also backed up, where one board's EEPROM is not.

What does live on the board is where the aperture *is*. Opening the serial
port resets the Arduino, so a counter in its RAM would be lost on every
connection; it is kept in EEPROM instead, over a ring of slots so the write
endurance is not a worry (see the sketch). The board is therefore the single
source of truth for the position and this server only asks.

BACKLASH. The mechanism has slack, so where it ends up depends on which way
it was travelling when it got there. Everything that positions the aperture
therefore ARRIVES FROM THE SAME SIDE, moving out: homing approaches the zero
flag outwards twice, and GoToPreset overshoots a move that runs inwards by
BacklashSteps and comes back. Set BacklashSteps to a little more than the
measured slack and the four positions stop wandering; leave it 0 and nothing
compensates, which is the behaviour before this was written.

Failure modes and what this server does about each:

  port missing at start-up   -> FAULT with the reason; the server stays up
                                rather than taking the whole process down
  board does not identify,   -> FAULT. Another Arduino on the same USB tree,
  or is the other aperture,     or the other aperture's board, would
  or speaks an older protocol   otherwise be driven as if it were this one
  a move while the motor is  -> refused, here and by the board. The pulses
  released                      would go out to a disabled driver: the
                                aperture would stand still while the count
                                advanced, and nothing would say so
  no reply to a move         -> FAULT; the move may or may not have happened,
                                so the position is marked unknown rather than
                                guessed
  board answers ERR          -> ON, with the reason in Status. It understood
                                and declined, so its step count is still good
  limit switch stops a move  -> ON, with the reason in Status. Not a fault:
                                the board reports how far it actually got
  a move while one is running -> refused. The board would queue it in its
                                64-byte serial buffer and run it afterwards,
                                which is not what anyone asking twice means
  asked past MaxStepsPerMove -> refused, with the number named
"""

# PyTango imports
import tango
from tango import DebugIt
from tango.server import run
from tango.server import Device
from tango.server import attribute, command
from tango.server import device_property
from tango import AttrQuality, DispLevel, DevState
from tango import AttrWriteType
# Additional import
# PROTECTED REGION ID(MotorApertura.additionnal_import) ENABLED START #
import os
import sys
import time
import queue
import threading
import serial

# Seconds per step, from the sketch: two 1200 us half-periods. Used only to
# work out how long to wait for the "OK" line, never to decide that a move
# has finished -- the board says that itself.
SECONDS_PER_STEP = 0.0024

# Added to the computed duration before giving up on the reply, to cover the
# serial round trip and a board that is a little slower than the arithmetic.
REPLY_MARGIN = 5.0

# The sketch's protocol version. Checked rather than assumed because every
# version so far changed something that goes wrong silently: version 2
# reversed the sign of the direction, so a version 1 board would move the
# aperture the wrong way on every command, and version 3 made a move while
# the motor is released a refusal instead of a step count that advances
# while the aperture stands still.
PROTOCOL_VERSION = 3


class BoardRefused(Exception):
    """The board understood the command and declined it.

    Distinct from no reply at all, and the difference matters: a board that
    answers ERR has still counted every step it took, so the position stays
    trustworthy and the device stays usable. Silence means the position is
    anyone's guess.
    """


class MoveThread(threading.Thread):
    """Runs the moves, so a Tango call never waits for one.

    A move of any size takes seconds -- 2.4 ms a step -- and a client call
    that blocks that long hits the default 3 s Tango timeout and is reported
    as a failure while the aperture is moving perfectly well. So the commands
    hand the work to this thread and return at once, the state is MOVING
    until the board answers, and Position is served from the last value the
    board gave.

    A job is a list of legs, run in order under one MOVING state, which is
    how backlash compensation stays one operation: a client watching State
    must not see it go briefly ON between the overshoot and the come-back.

    It also owns the serial port, which is what keeps a Position read from
    landing in the middle of a move's reply.
    """

    def __init__(self, ds):
        threading.Thread.__init__(self, name="MotorApertura-move")
        self.daemon = True
        self.ds = ds

    def run(self):
        ds = self.ds
        while True:
            job = ds.jobs.get()
            if job is None:
                return
            legs, what, reference, hold_after = job
            try:
                ds.set_state(tango.DevState.MOVING)
                ds.set_status(what)
                stopped = False
                for text, steps, wait in legs:
                    reply = ds.exchange(text, wait)
                    if ds.parse_reply(reply):
                        # A limit switch ended this leg, so the remaining
                        # legs were worked out for a journey that did not
                        # happen. Running them would drive from the wrong
                        # place.
                        stopped = True
                        break
                ds.set_state(tango.DevState.ON)
                if stopped:
                    ds.set_status(
                        "%s: stopped by a limit switch at %d steps"
                        % (what, ds.position))
                    ds.warn_stream("%s: stopped by a limit switch at %d"
                                   % (what, ds.position))
                else:
                    # Applied here rather than in the command that asked for
                    # it, so that Status is never written from a state the
                    # board has not reached: setting it in the command would
                    # race this thread for the one case -- SetHold -- where
                    # the two disagree.
                    if hold_after is not None:
                        ds.holding = hold_after
                        if not hold_after:
                            # The shaft is free from here on, so the count
                            # can no longer be vouched for until there is a
                            # new physical reference.
                            ds.released_since_reference = True
                    if reference:
                        ds.released_since_reference = False
                    ds.set_status(ds.idle_status())
            except BoardRefused as exc:
                # It declined, so its step count is still good -- but the
                # search may have moved the aperture, so ask where it is.
                ds.set_state(tango.DevState.ON)
                ds.set_status("%s refused by the board: %s" % (what, exc))
                ds.warn_stream("%s refused: %s" % (what, exc))
                try:
                    ds.read_board_position()
                except Exception:                             # noqa: BLE001
                    ds.position_known = False
            except Exception as exc:                          # noqa: BLE001
                # Whether the move happened is now unknown, and a position
                # that is quietly wrong is worse than one that admits it.
                ds.position_known = False
                ds.set_state(tango.DevState.FAULT)
                ds.set_status("%s failed: %s. The position is no longer "
                              "known; Home() or Zero() at a known place to "
                              "recover it." % (what, exc))
                ds.error_stream("%s failed: %s" % (what, exc))


# PROTECTED REGION END #    //  MotorApertura.additionnal_import

__all__ = ["MotorApertura", "main"]


class MotorApertura(Device):
    """
    Stepper driving a LEEM aperture, through an Arduino with a DRV8825.
    """
    # PROTECTED REGION ID(MotorApertura.class_variable) ENABLED START #
    # These live here because class_variable is the only region inside the
    # class body that this POGO template emits, and so the only one it keeps
    # if the code is ever regenerated from the .xmi.

    def exchange(self, text, extra_wait=0.0):
        """One command, one line of reply. Never called from two threads at
        once: everything that touches the port goes through MoveThread, or
        runs in init_device before it starts."""
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write((text + "\n").encode("ascii"))
            # A read without a deadline is how a device server stops
            # answering altogether, so the timeout is set per exchange from
            # how long this particular move should take.
            self.ser.timeout = REPLY_MARGIN + extra_wait
            line = self.ser.readline()
        if not line:
            raise RuntimeError("no reply to %r within %.1f s"
                               % (text, REPLY_MARGIN + extra_wait))
        return line.decode("ascii", "replace").strip()

    def parse_reply(self, reply):
        """OK|STOP <moved> <position> <home> <end>.

        Returns True if a limit switch ended the move. The position taken is
        always the BOARD's: a stepper that stalls still gets its pulses, so
        what this end expected is not evidence.
        """
        parts = reply.split()
        if parts and parts[0] == "ERR":
            raise BoardRefused(" ".join(parts[1:]) or "no reason given")
        if len(parts) != 5 or parts[0] not in ("OK", "STOP"):
            raise RuntimeError("expected 'OK|STOP <moved> <position> <home> "
                               "<end>', got %r" % reply)
        self.position = int(parts[2])
        self.at_home = parts[3] == "1"
        self.at_end = parts[4] == "1"
        self.position_known = True
        return parts[0] == "STOP"

    def read_board_position(self):
        """Ask the board where it is: POS <position> <home> <end> <hold>.

        The hold state comes from the board for the same reason the position
        does: this server is not the only thing that can have set it -- a
        serial terminal typing E0 by hand during commissioning is the likely
        one -- and a stale copy of it here would decide whether moves are
        refused.
        """
        reply = self.exchange("?")
        parts = reply.split()
        if len(parts) != 5 or parts[0] != "POS":
            raise RuntimeError("expected 'POS <position> <home> <end> "
                               "<hold>', got %r" % reply)
        self.position = int(parts[1])
        self.at_home = parts[2] == "1"
        self.at_end = parts[3] == "1"
        self.holding = parts[4] == "1"
        self.position_known = True

    def preset_list(self):
        """PresetPositions as a list, or [] if it is not set."""
        return list(self.PresetPositions or [])

    def preset_name(self, index):
        """The operator's name for preset `index`, counting from 1.

        The names are a separate property from the positions because they
        change for different reasons -- a position drifts and is re-saved,
        a name only changes if the aperture strip itself is swapped -- and
        a short list of names should not stop a position being used.
        """
        names = list(self.PresetNames or [])
        if 1 <= index <= len(names) and names[index - 1]:
            return names[index - 1]
        return "preset %d" % index

    def where_name(self):
        """' (sin apertura)' if the position is exactly a preset, else ''."""
        for i, value in enumerate(self.preset_list(), start=1):
            if value == self.position:
                return " (%s)" % self.preset_name(i)
        return ""

    def idle_status(self):
        """What Status says when nothing is running.

        A released motor has to be visible here and not only in the reply to
        the command that released it: that state outlives the command, and
        it is the one where the position quietly stops meaning anything.

        And it leaves a mark once it is over. Re-energising the motor does
        not re-establish where the aperture is -- it only stops it moving
        from here on -- so the warning changes rather than disappears, and
        goes away when Home() or Zero() gives the count a reference again.
        """
        text = "At %d steps%s" % (self.position, self.where_name())
        if not self.holding:
            text += (". The motor is RELEASED: the aperture can be turned "
                     "by hand, nothing counts it, and moves are refused "
                     "until SetHold(True)")
        elif self.released_since_reference:
            text += (". The motor has been released since the last "
                     "reference, so this number is only right if nothing "
                     "moved the aperture meanwhile; Home() to be sure")
        return text

    def move_leg(self, steps):
        """One leg of a job: the command text, the steps, and how long to
        allow for the reply."""
        if abs(steps) > self.MaxStepsPerMove:
            raise ValueError(
                "%d steps is more than MaxStepsPerMove (%d). A move this "
                "long is refused rather than driven into the end stop"
                % (steps, self.MaxStepsPerMove))
        return ("%+d" % steps, steps, abs(steps) * SECONDS_PER_STEP)

    def approach_legs(self, target):
        """How to get to `target` arriving from the same side every time.

        Homing approaches the zero flag moving OUT, so every other move
        arrives moving out too and the slack is always taken up the same
        way. A move that already runs outwards needs nothing; one that runs
        inwards overshoots by BacklashSteps and comes back.

        A move of zero is left alone. Asking for the preset you are already
        at should not make the aperture twitch, and the slack is wherever
        the move that brought it here put it.
        """
        delta = int(target) - self.position
        backlash = int(self.BacklashSteps or 0)
        if delta == 0:
            return []
        if backlash > 0 and delta > 0:
            return [self.move_leg(delta + backlash),
                    self.move_leg(-backlash)]
        return [self.move_leg(delta)]

    def submit(self, legs, what, moves=True, reference=False,
               hold_after=None):
        """Hand a job to MoveThread, having checked what can be checked here.

        Refusing in the command, rather than in the thread, is what lets the
        caller see why: a command that returns and then quietly does nothing
        is the failure this whole server is written to avoid.

        `moves` says the job turns the motor, and defaults to true so that a
        command added later gets the released-motor check without anyone
        having to remember it. `reference` marks a job that establishes
        where the aperture is. `hold_after` is the hold state the board will
        be in once the job has succeeded, applied by the thread.
        """
        if self.ser is None:
            raise ValueError("the serial port is not open; see Status")
        if moves and not self.holding:
            raise ValueError(
                "the motor is RELEASED, so this would step a disabled "
                "driver: the aperture would stand still while the count "
                "advanced, and the position would be wrong from then on. "
                "SetHold(True) first, and then Home() -- the aperture may "
                "have been turned by hand meanwhile. The board refuses it "
                "too, with ERR nohold; it is checked here as well so that "
                "the caller is told why")
        if self.get_state() == tango.DevState.MOVING:
            raise ValueError("already moving. The board would queue a second "
                             "command in its serial buffer and run it "
                             "afterwards, which is not what asking twice "
                             "usually means")
        if not legs:
            return
        self.jobs.put((legs, what, reference, hold_after))
    # PROTECTED REGION END #    //  MotorApertura.class_variable

    # -----------------
    # Device Properties
    # -----------------

    SerialPort = device_property(
        dtype='str',
        default_value="/dev/serial/by-path/pci-0000:08:00.3-usb-0:3:1.0-port0",
        doc="The port. A CH340 clone reports no USB serial number of its "
            "own -- every one of them is ID_SERIAL=1a86_USB_Serial -- so its "
            "by-id path does not identify the board and two of them collide. "
            "Use the by-path name, which identifies the physical socket, and "
            "rely on ExpectedIdentity to catch a board moved to another one. "
            "A genuine Arduino does have a serial number, and then the by-id "
            "path is the better choice.",
    )

    ExpectedIdentity = device_property(
        dtype='str', default_value="",
        doc="Which aperture this device drives: the name the board prints "
            "in its identity line, e.g. 'contraste' or 'iluminacion'. SET "
            "THIS ON BOTH DEVICES. The two boards are indistinguishable by "
            "port name, so this is the only thing that catches a swapped "
            "cable; left empty, any MotorApertura board is accepted and the "
            "name it gave is reported in Status.",
    )

    Baudrate = device_property(dtype='int', default_value=9600)

    MaxStepsPerMove = device_property(
        dtype='int', default_value=20000,
        doc="A single move larger than this is refused. The limit switches "
            "are the real protection; this catches a mistyped "
            "MoveSteps(200000) before it spends eight minutes grinding "
            "against a flag. 20000 steps is 100 turns at the driver's "
            "current full-step setting.",
    )

    StepsPerRevolution = device_property(
        dtype='int', default_value=200,
        doc="Informational: nothing here divides by it. 200 is full step on "
            "this motor; keep it in step with the DRV8825's microstep "
            "jumpers if those are ever changed, so the number of steps in a "
            "turn is written down somewhere.",
    )

    BacklashSteps = device_property(
        dtype='int', default_value=0,
        doc="Slack in the mechanism, in steps. A move that runs inwards "
            "overshoots by this much and comes back, so every position is "
            "reached moving outwards -- the same direction homing arrives "
            "from -- and the slack never lands in the answer. Set it to a "
            "little more than the measured backlash. 0 disables it.",
    )

    HomeTimeout = device_property(
        dtype='int', default_value=180,
        doc="Seconds to allow for Home(). It must cover the sketch's whole "
            "search: 40000 steps out at 2.4 ms, then a slow approach at "
            "8 ms. Raise it here and in the sketch together.",
    )

    PresetPositions = device_property(
        dtype=('int',),
        doc="The aperture's working positions, in steps, in order. Set them "
            "by driving the aperture there with MoveSteps and calling "
            "SavePreset, or by typing the numbers in Jive. Kept here rather "
            "than in the board so that changing one does not mean "
            "reflashing, and so they are covered by the database backup.",
    )

    PresetNames = device_property(
        dtype=('str',),
        default_value=["sin apertura", "apertura grande",
                       "apertura mediana", "apertura pequena"],
        doc="What each preset is, for Status and for whoever reads Jive. "
            "Preset 1 is the zero flag: the aperture out of the beam.",
    )

    # ----------
    # Attributes
    # ----------

    Position = attribute(
        dtype='int', label="Position", unit="steps",
        doc="Where the board says the aperture is. INVALID after a failed "
            "move, when it is no longer known.",
    )

    AtHome = attribute(
        dtype='bool', label="At home",
        doc="The zero flag, as of the last answer from the board. True means "
            "the aperture is out of the beam, at the outer end.",
    )

    AtEnd = attribute(
        dtype='bool', label="At end",
        doc="The far flag, as of the last answer from the board.",
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(MotorApertura.init_device) ENABLED START #
        self.ser = None
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.mover = None
        self.position = 0
        self.position_known = False
        self.at_home = None
        self.at_end = None
        self.identity = ""
        # A default until the board is asked: read_board_position() below
        # takes the hold state from its answer. Opening the port resets the
        # board and the sketch enables the driver in setup(), so this is
        # also what it will say -- but it is read rather than assumed,
        # because during commissioning a serial terminal is the other thing
        # that can have set it.
        self.holding = True
        # Whether the motor has been let go since the count last had a
        # physical reference. Cleared by Home() and Zero().
        self.released_since_reference = False

        # An exception escaping init_device makes PyTango exit the whole
        # process, and the Starter cannot then bring it back. FAULT with the
        # reason instead; OFF would be a lie, it means an instrument that
        # answered and is switched off.
        try:
            self.ser = serial.Serial(self.SerialPort, baudrate=self.Baudrate,
                                     bytesize=8, parity="N", stopbits=1,
                                     timeout=2)
        except Exception as exc:                              # noqa: BLE001
            self.set_state(tango.DevState.FAULT)
            self.set_status("Can't open %s: %s" % (self.SerialPort, exc))
            self.error_stream("Can't open %s: %s" % (self.SerialPort, exc))
            return

        # Opening the port resets the Arduino, which then needs a moment
        # before it is listening, and prints its identity line on the way
        # up. Ask anyway rather than relying on catching that banner.
        try:
            identity = ""
            for _attempt in range(10):
                try:
                    identity = self.exchange("I")
                except Exception:                             # noqa: BLE001
                    identity = ""
                if identity.startswith("MotorApertura"):
                    break
                time.sleep(0.5)
            problem = self.identity_problem(identity)
            if problem:
                self.set_state(tango.DevState.FAULT)
                self.set_status("The board on %s: %s. Refusing to drive it."
                                % (self.SerialPort, problem))
                self.error_stream("Bad identity on %s: %r -- %s"
                                  % (self.SerialPort, identity, problem))
                return
            self.identity = identity
            self.read_board_position()
        except Exception as exc:                              # noqa: BLE001
            self.set_state(tango.DevState.FAULT)
            self.set_status("No usable answer from %s: %s"
                            % (self.SerialPort, exc))
            self.error_stream("No usable answer from %s: %s"
                              % (self.SerialPort, exc))
            return

        if not self.ExpectedIdentity:
            self.warn_stream(
                "ExpectedIdentity is not set, so any MotorApertura board on "
                "%s is accepted. With two apertures on identical boards, "
                "that is what lets a swapped cable drive the wrong one."
                % self.SerialPort)

        self.mover = MoveThread(self)
        self.mover.start()
        self.set_state(tango.DevState.ON)
        self.set_status("%s (%s)" % (self.idle_status(), identity))
        # PROTECTED REGION END #    //  MotorApertura.init_device

    def always_executed_hook(self):
        # PROTECTED REGION ID(MotorApertura.always_executed_hook) ENABLED START #
        # Nothing to refresh: the state is maintained by MoveThread as moves
        # start and finish, so State is already current when it is read.
        # Polling the board here would put a second talker on the port.
        pass
        # PROTECTED REGION END #    //  MotorApertura.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(MotorApertura.delete_device) ENABLED START #
        if getattr(self, "mover", None) is not None:
            self.jobs.put(None)
            self.mover.join(timeout=5.0)
        if getattr(self, "ser", None) is not None:
            try:
                self.ser.close()
            except Exception:                                 # noqa: BLE001
                pass
        # PROTECTED REGION END #    //  MotorApertura.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_Position(self):
        # PROTECTED REGION ID(MotorApertura.Position_read) ENABLED START #
        if not self.position_known:
            # A number that is quietly wrong would be read as a measurement.
            return (self.position, time.time(),
                    tango.AttrQuality.ATTR_INVALID)
        return self.position
        # PROTECTED REGION END #    //  MotorApertura.Position_read

    def read_AtHome(self):
        # PROTECTED REGION ID(MotorApertura.AtHome_read) ENABLED START #
        if self.at_home is None:
            return (False, time.time(), tango.AttrQuality.ATTR_INVALID)
        return self.at_home
        # PROTECTED REGION END #    //  MotorApertura.AtHome_read

    def read_AtEnd(self):
        # PROTECTED REGION ID(MotorApertura.AtEnd_read) ENABLED START #
        if self.at_end is None:
            return (False, time.time(), tango.AttrQuality.ATTR_INVALID)
        return self.at_end
        # PROTECTED REGION END #    //  MotorApertura.AtEnd_read

    # --------
    # Commands
    # --------

    @command(dtype_in='int',
             doc_in="steps, signed: positive drives the aperture IN, "
                    "negative OUT towards the zero flag")
    @DebugIt()
    def MoveSteps(self, argin):
        # PROTECTED REGION ID(MotorApertura.MoveSteps) ENABLED START #
        self.do_movesteps(argin)
        # PROTECTED REGION END #    //  MotorApertura.MoveSteps

    @command(dtype_in='int', doc_in="which preset, counting from 1")
    @DebugIt()
    def GoToPreset(self, argin):
        # PROTECTED REGION ID(MotorApertura.GoToPreset) ENABLED START #
        self.do_gotopreset(argin)
        # PROTECTED REGION END #    //  MotorApertura.GoToPreset

    @command(dtype_in='int',
             doc_in="which preset to overwrite with the position now")
    @DebugIt()
    def SavePreset(self, argin):
        # PROTECTED REGION ID(MotorApertura.SavePreset) ENABLED START #
        self.do_savepreset(argin)
        # PROTECTED REGION END #    //  MotorApertura.SavePreset

    @command()
    @DebugIt()
    def Home(self):
        # PROTECTED REGION ID(MotorApertura.Home) ENABLED START #
        self.do_home()
        # PROTECTED REGION END #    //  MotorApertura.Home

    @command()
    @DebugIt()
    def Settle(self):
        # PROTECTED REGION ID(MotorApertura.Settle) ENABLED START #
        self.do_settle()
        # PROTECTED REGION END #    //  MotorApertura.Settle

    @command(dtype_in='bool',
             doc_in="True holds the motor, False releases it so the aperture "
                    "can be turned by hand. Moves are refused while it is "
                    "released, and the position needs a Home() afterwards")
    @DebugIt()
    def SetHold(self, argin):
        # PROTECTED REGION ID(MotorApertura.SetHold) ENABLED START #
        self.do_sethold(argin)
        # PROTECTED REGION END #    //  MotorApertura.SetHold

    @command()
    @DebugIt()
    def Zero(self):
        # PROTECTED REGION ID(MotorApertura.Zero) ENABLED START #
        self.do_zero()
        # PROTECTED REGION END #    //  MotorApertura.Zero

    # PROTECTED REGION ID(MotorApertura.protected_methods) ENABLED START #
    # The bodies of the commands live here, out of the @DebugIt() wrappers,
    # so they can be driven without a logger -- as do_bypass and do_arm do
    # in AnalogInterlock, and for the same reason: tools/test_motorapertura.py
    # cannot call a decorated command outside a running server.

    def identity_problem(self, identity):
        """Why this board must not be driven, or '' if it is the right one.

        Three separate things, because the three go wrong differently: a
        board that is not one of ours at all, one of ours speaking the old
        protocol where the direction was reversed, and the other aperture's
        board on a cable that got swapped.
        """
        if not identity.startswith("MotorApertura"):
            return ("did not identify itself as MotorApertura: %r"
                    % identity)
        parts = identity.split()
        if len(parts) < 2:
            return "gave no protocol version: %r" % identity
        try:
            version = int(parts[1])
        except ValueError:
            return "gave an unreadable protocol version: %r" % identity
        if version != PROTOCOL_VERSION:
            return ("speaks protocol version %d, this server speaks %d. "
                    "Version 2 reversed the sign of the direction, so a "
                    "version 1 board moves the aperture the wrong way, and "
                    "a version 2 board counts steps it never took if the "
                    "motor is released while ENABLE is wired. Reflash it "
                    "from firmware/" % (version, PROTOCOL_VERSION))
        name = parts[2] if len(parts) > 2 else ""
        if self.ExpectedIdentity and name != self.ExpectedIdentity:
            return ("is the %r aperture, not %r. The two boards are "
                    "identical and share a port name, so check which cable "
                    "went where" % (name or "unnamed", self.ExpectedIdentity))
        return ""

    def do_movesteps(self, steps):
        steps = int(steps)
        if steps == 0:
            return
        self.submit([self.move_leg(steps)], "Moving %+d steps" % steps)

    def do_gotopreset(self, index):
        presets = self.preset_list()
        index = int(index)
        if not presets:
            raise ValueError("no PresetPositions are set on this device")
        if index < 1 or index > len(presets):
            raise ValueError("preset %d does not exist; there are %d"
                             % (index, len(presets)))
        if not self.position_known:
            raise ValueError(
                "the position is not known, so the distance to preset %d "
                "cannot be worked out. Home(), or drive there with MoveSteps "
                "and call Zero()." % index)
        self.submit(self.approach_legs(presets[index - 1]),
                    "Going to %s" % self.preset_name(index))

    def do_savepreset(self, index):
        """Save where it is now as preset `index`.

        Writes the device property, so it survives a restart and shows up in
        Jive beside the others. The in-memory copy is updated too: a property
        otherwise only takes effect at Init, and GoToPreset must not go on
        using the old number until someone remembers to do that.

        With BacklashSteps set, call Settle() first: GoToPreset will always
        arrive here moving outwards, so a spot recorded after arriving
        inwards is recorded with the slack on the other side.
        """
        presets = self.preset_list()
        index = int(index)
        if index < 1:
            raise ValueError("presets count from 1")
        if not self.position_known:
            raise ValueError("the position is not known, so there is nothing "
                             "worth saving. Home() or Zero() at a known "
                             "place first.")
        if not self.holding:
            # The number here is where the aperture was when the motor was
            # let go, not where it is. Saving it would write that mistake
            # into the database, where it outlives the session that made it.
            raise ValueError("the motor is released, so this number is only "
                             "where the aperture was before it was let go. "
                             "SetHold(True) and Home(), or Zero() here if "
                             "this spot is the reference.")
        if self.get_state() == tango.DevState.MOVING:
            raise ValueError("still moving; wait for it to stop before "
                             "calling this spot a preset")
        while len(presets) < index:
            presets.append(0)
        presets[index - 1] = self.position
        tango.Database().put_device_property(
            self.get_name(), {"PresetPositions": [str(p) for p in presets]})
        self.PresetPositions = presets
        self.set_status("At %d steps; saved as %s"
                        % (self.position, self.preset_name(index)))

    def do_home(self):
        """Find the zero flag and call it 0.

        The sketch does the searching, because only the board can watch the
        flag between one step and the next. It approaches twice and always
        from the same side, so zero is repeatable on a mechanism with slack.
        """
        self.submit([("H", 0, float(self.HomeTimeout))],
                    "Homing on the zero flag", reference=True)

    def do_settle(self):
        """Take the slack up in the same direction a move would leave it.

        For use before SavePreset: drive the aperture to the right spot by
        eye, call this, check it is still right, then save. Without it a
        preset can be recorded with the mechanism loaded the other way, and
        GoToPreset will then stop a backlash's worth short of it.
        """
        backlash = int(self.BacklashSteps or 0)
        if backlash <= 0:
            raise ValueError("BacklashSteps is 0, so there is nothing to "
                             "settle. Set it to a little more than the "
                             "measured slack.")
        self.submit([self.move_leg(backlash), self.move_leg(-backlash)],
                    "Settling %d steps" % backlash)

    def do_sethold(self, hold):
        """Hold the motor energised, or let it go.

        Released, the aperture can be turned by hand -- which is what you
        want while the coupling is being worked on, and exactly what you do
        not want otherwise, because nothing then counts the movement. The
        board comes up holding, and refuses to move while it is not.

        Worth doing between moves rather than only for maintenance: a
        stepper holding at the driver's set current is a continuous heat
        source bolted to the aperture mechanism, and that heat conducts
        into the one thing whose alignment matters. Whether it can be let
        go depends on the mechanism holding its position without current,
        which is a thing to try by hand, not to assume.

        This does not touch self.holding: the thread does that when the
        board has answered, so Status is never written from a state the
        board is not in yet.
        """
        hold = bool(hold)
        self.submit([("E1" if hold else "E0", 0, 0.0)],
                    "Holding the motor" if hold else "Releasing the motor",
                    moves=False, hold_after=hold)

    def do_zero(self):
        """Call this spot zero, without looking for the flag.

        Home() is the better way once the flags are fitted: it finds a
        physical reference instead of trusting where someone left it.

        Allowed while the motor is released, unlike a move, because this is
        the command that MEANS "wherever it has ended up, call it zero" --
        which is the way out after turning the shaft by hand.
        """
        self.submit([("Z", 0, 0.0)], "Zeroing here",
                    moves=False, reference=True)
    # PROTECTED REGION END #    //  MotorApertura.protected_methods

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(MotorApertura.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((MotorApertura,), args=args, **kwargs)
    # PROTECTED REGION END #    //  MotorApertura.main


if __name__ == '__main__':
    main()
