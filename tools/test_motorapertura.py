#!/usr/bin/env python3
"""Regression tests for MotorApertura: the protocol, and what it refuses.

There is no encoder, so the things that matter are that a move is only ever
believed when the board confirms it, and that the server refuses what it
cannot do safely rather than doing something approximate. Specifically:

  a move is reported at the position the BOARD returns, never at the one
  this end expected, because a stepper that stalls still gets its pulses;

  a limit switch cutting a move short is reported, not treated as success,
  and the rest of a multi-leg move is abandoned rather than driven from the
  wrong place;

  a failed or unanswered move leaves the position INVALID rather than a
  number that would be read as a measurement, while a board that answers
  ERR keeps its position, because it counted every step it took;

  a second move while one is running is refused -- the board would queue it
  in its 64-byte serial buffer and run it afterwards;

  a move while the motor is released is refused at both ends, because the
  step pulses would go out to a disabled driver: the aperture would stand
  still while the count advanced. The board is believed about the hold
  state too, so a terminal that released it behind this server's back is
  noticed;

  a board that is the other aperture, or speaks the old protocol where the
  direction was reversed, is FAULT and not driven anyway. The two boards are
  identical CH340 clones and share a port name, so this is the only check
  that catches a swapped cable;

  backlash compensation arrives at every position from the same side.

Everything runs against a stub serial port, so no board is contacted and
nothing moves. Needs PyTango, so it runs on a Pi or on wolframite.

Usage:  python3 tools/test_motorapertura.py [--root PATH]
Exit:   0 all passed, 1 failures, 2 could not run.
"""

import os
import queue
import sys
import threading
import time
import types

DEFAULT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAILS = 0


def check(what, got, want):
    global FAILS
    if got != want:
        FAILS += 1
        print("  FAIL %-46s got %r want %r" % (what, got, want))
    else:
        print("  ok   %-46s %r" % (what, got))


def check_true(what, got):
    check(what, bool(got), True)


class StubSerial:
    """The Arduino sketch, in Python: enough of it to answer the protocol.

    `home_at` and `end_at` are where the two flags sit, in the same counted
    frame as `position`; None means that flag is not fitted, which is what
    an unwired INPUT_PULLUP pin looks like to the sketch. `identity` and
    `fail_after` are the other switches the tests need -- a board that is
    something else, and one that stops answering mid-run.
    """

    def __init__(self, identity="MotorApertura 3 contraste", position=0,
                 home_at=None, end_at=None):
        self.identity = identity
        self.position = position
        self.home_at = home_at
        self.end_at = end_at
        self.timeout = 2.0
        self.sent = []
        self.replies = []
        self.fail_after = None        # stop answering after N commands
        self.answered = 0
        self.moves = []
        self.holding = True

    # --- the pyserial surface the server uses ---
    def reset_input_buffer(self):
        pass

    def close(self):
        pass

    def write(self, data):
        text = data.decode("ascii").strip()
        self.sent.append(text)
        if self.fail_after is not None and self.answered >= self.fail_after:
            return                                  # silence: no reply queued
        self.answered += 1
        self.replies.append(self._answer(text))

    def readline(self):
        if not self.replies:
            return b""                              # what a timeout looks like
        return (self.replies.pop(0) + "\n").encode("ascii")

    # --- the sketch's own logic ---
    def at_home(self):
        return self.home_at is not None and self.position <= self.home_at

    def at_end(self):
        return self.end_at is not None and self.position >= self.end_at

    def _fields(self, tag, moved):
        return "%s %d %d %d %d" % (tag, moved, self.position,
                                   1 if self.at_home() else 0,
                                   1 if self.at_end() else 0)

    def _step(self, steps):
        """Move, stopping at whichever flag is in the way."""
        target = self.position + steps
        limited = False
        if steps < 0 and self.home_at is not None and target < self.home_at:
            target, limited = self.home_at, True
        if steps > 0 and self.end_at is not None and target > self.end_at:
            target, limited = self.end_at, True
        moved = target - self.position
        self.position = target
        return moved, limited

    def _answer(self, text):
        if text == "I":
            return self.identity
        if text == "?":
            return "POS %d %d %d %d" % (self.position,
                                        1 if self.at_home() else 0,
                                        1 if self.at_end() else 0,
                                        1 if self.holding else 0)
        # Z is allowed while released: it is the command that declares a
        # reference wherever the shaft was left.
        if text == "Z":
            self.position = 0
            return self._fields("OK", 0)
        if text in ("E0", "E1"):
            self.holding = text == "E1"
            return self._fields("OK", 0)
        if text == "H" or (text and text[0] in "+-"):
            if not self.holding:
                return "ERR nohold"
        if text == "H":
            if self.home_at is None:
                return "ERR nohome"
            moved = self.home_at - self.position
            # The flag becomes the new zero, so the whole frame shifts.
            if self.end_at is not None:
                self.end_at -= self.home_at
            self.position, self.home_at = 0, 0
            return self._fields("OK", moved)
        if text and text[0] in "+-":
            try:
                steps = int(text)
            except ValueError:
                return "ERR formato"
            self.moves.append(steps)
            moved, limited = self._step(steps)
            return self._fields("STOP" if limited else "OK", moved)
        return "ERR formato"


def build(module, tango, stub, **props):
    """The server with the Device machinery stubbed out."""

    class Fake(module.MotorApertura):
        SerialPort = "stub"
        ExpectedIdentity = ""
        Baudrate = 9600
        MaxStepsPerMove = 20000
        StepsPerRevolution = 200
        BacklashSteps = 0
        HomeTimeout = 180
        PresetPositions = [0, 1000, 2000, 3000]
        PresetNames = ["sin apertura", "apertura grande",
                       "apertura mediana", "apertura pequena"]

        def __init__(self):
            self.state = tango.DevState.UNKNOWN
            self.statustext = ""
            self.ser = stub
            self.lock = threading.Lock()
            self.jobs = queue.Queue()
            self.mover = None
            self.position = 0
            self.position_known = False
            self.at_home = None
            self.at_end = None
            self.identity = ""
            self.holding = True
            self.released_since_reference = False

        def set_state(self, state):
            self.state = state

        def get_state(self):
            return self.state

        def set_status(self, text):
            self.statustext = text

        def get_name(self):
            return "leem/motion/apertura"

        def error_stream(self, *a):
            pass

        def warn_stream(self, *a):
            pass

        def debug_stream(self, *a):
            pass

    for key, value in props.items():
        setattr(Fake, key, value)
    return Fake()


def main(argv):
    args = argv[1:]
    repo = DEFAULT_ROOT
    if "--root" in args:
        i = args.index("--root")
        repo = args[i + 1]
        del args[i:i + 2]

    # A stub pyserial before the import, so this runs where it is absent.
    if "serial" not in sys.modules:
        stub = types.ModuleType("serial")
        stub.Serial = lambda *a, **kw: None
        stub.SerialException = Exception
        sys.modules["serial"] = stub

    sys.path.insert(0, os.path.join(repo, "MotorApertura"))
    try:
        import tango
        import importlib
        importlib.import_module("MotorApertura.MotorApertura")
        module = sys.modules["MotorApertura.MotorApertura"]
    except ImportError as exc:
        print("cannot import the server (%s); needs PyTango" % exc)
        return 2

    def start(dev, position, state=None):
        dev.position, dev.position_known = position, True
        dev.set_state(state or tango.DevState.ON)
        dev.mover = module.MoveThread(dev)
        dev.mover.start()

    def wait_idle(dev, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if dev.get_state() != tango.DevState.MOVING and dev.jobs.empty():
                return
            time.sleep(0.02)

    print("\na move is believed at the position the board reports")
    port = StubSerial(position=500)
    dev = build(module, tango, port)
    start(dev, 500)
    dev.do_movesteps(250)
    wait_idle(dev)
    check("the command sent", port.sent[-1], "+250")
    check("position from the board", dev.position, 750)
    check("state back to ON", dev.state, tango.DevState.ON)
    check("Position reads plainly", dev.read_Position(), 750)

    print("\nand at the board's number even if it is not the expected one")
    # A stalled stepper still gets its pulses, so the board is the authority.
    port.position = 700                      # the board disagrees
    dev.do_movesteps(100)
    wait_idle(dev)
    check("takes the board's answer, not 750+100", dev.position, 800)

    print("\na move nobody answers leaves the position INVALID")
    port.fail_after = port.answered          # from now on, silence
    dev.do_movesteps(10)
    wait_idle(dev, timeout=20.0)
    check("state", dev.state, tango.DevState.FAULT)
    check("Position is INVALID", dev.read_Position()[2],
          tango.AttrQuality.ATTR_INVALID)
    check_true("status says the position is lost",
               "no longer known" in dev.statustext)

    print("\na limit switch cutting a move short is reported, not a fault")
    port5 = StubSerial(position=0, home_at=-200, end_at=400)
    dev5 = build(module, tango, port5)
    start(dev5, 0)
    dev5.do_movesteps(1000)                  # the end flag is at 400
    wait_idle(dev5)
    check("asked for 1000", port5.sent[-1], "+1000")
    check("stopped at the flag", dev5.position, 400)
    check("not a fault", dev5.state, tango.DevState.ON)
    check_true("status says a limit switch stopped it",
               "limit switch" in dev5.statustext)
    check("AtEnd is set", dev5.read_AtEnd(), True)
    check("AtHome is not", dev5.read_AtHome(), False)

    print("\nand moving away from a made switch still works")
    dev5.do_movesteps(-100)
    wait_idle(dev5)
    check("came back off the flag", dev5.position, 300)
    check("AtEnd cleared", dev5.read_AtEnd(), False)

    print("\nhoming makes the flag the zero")
    dev5.do_home()
    wait_idle(dev5)
    check("sent H", port5.sent[-1], "H")
    check("zero is the flag", dev5.position, 0)
    check("and the board agrees", port5.position, 0)
    check("state", dev5.state, tango.DevState.ON)

    print("\nhoming with no flag fitted keeps the position, and is not FAULT")
    port6 = StubSerial(position=640)         # home_at is None: no flag
    dev6 = build(module, tango, port6)
    start(dev6, 640)
    dev6.do_home()
    wait_idle(dev6)
    check("state stays ON", dev6.state, tango.DevState.ON)
    check("position still known", dev6.position_known, True)
    check("and still the board's", dev6.position, 640)
    check_true("status says the board refused",
               "refused" in dev6.statustext and "nohome" in dev6.statustext)

    print("\na second move while one runs is refused, not queued")
    port2 = StubSerial(position=0)
    dev2 = build(module, tango, port2)
    dev2.position, dev2.position_known = 0, True
    dev2.set_state(tango.DevState.MOVING)    # as if one were running
    try:
        dev2.do_movesteps(10)
        check("refused", False, True)
    except ValueError as exc:
        check("refused", True, True)
        check_true("and says why", "already moving" in str(exc))

    print("\ntoo long a move is refused, with the limit named")
    dev2.set_state(tango.DevState.ON)
    try:
        dev2.do_movesteps(99999)
        check("refused", False, True)
    except ValueError as exc:
        check("refused", True, True)
        check_true("names MaxStepsPerMove", "20000" in str(exc))
    check("nothing was sent to the board", port2.sent, [])

    print("\nGoToPreset works out the distance from where it is")
    start(dev2, 250)
    port2.position = 250
    dev2.do_gotopreset(3)                       # presets are 0,1000,2000,3000
    wait_idle(dev2)
    check("moved the difference to 2000", port2.sent[-1], "+1750")
    check("arrived", dev2.position, 2000)
    check_true("status names the preset",
               "apertura mediana" in dev2.statustext)

    print("\nand refuses what it cannot work out")
    for index, why in ((9, "does not exist"), (0, "does not exist")):
        try:
            dev2.do_gotopreset(index)
            check("preset %d refused" % index, False, True)
        except ValueError as exc:
            check_true("preset %d refused: %s" % (index, why), why in str(exc))
    dev2.position_known = False
    try:
        dev2.do_gotopreset(2)
        check("refused with an unknown position", False, True)
    except ValueError as exc:
        check_true("refused with an unknown position",
                   "not known" in str(exc))
    dev2.position_known = True

    print("\nbacklash: a move inwards overshoots and comes back")
    port7 = StubSerial(position=0)
    dev7 = build(module, tango, port7, BacklashSteps=40)
    start(dev7, 0)
    dev7.do_gotopreset(2)                       # 0 -> 1000, inwards
    wait_idle(dev7)
    check("overshot then returned", port7.sent[-2:], ["+1040", "-40"])
    check("landed on the preset", dev7.position, 1000)
    check("one job, so State never went ON between the legs",
          dev7.state, tango.DevState.ON)

    print("\nand a move outwards goes straight there: it already arrives out")
    port7.sent = []
    dev7.do_gotopreset(1)                       # 1000 -> 0, outwards
    wait_idle(dev7)
    check("a single leg", port7.sent, ["-1000"])
    check("arrived", dev7.position, 0)

    print("\na limit switch abandons the rest of a multi-leg move")
    port8 = StubSerial(position=0, end_at=500)
    dev8 = build(module, tango, port8, BacklashSteps=40)
    start(dev8, 0)
    dev8.do_gotopreset(2)                       # wants +1040 then -40
    wait_idle(dev8)
    check("only the first leg was sent", port8.sent, ["+1040"])
    check("stopped at the flag", dev8.position, 500)
    check_true("and says so", "limit switch" in dev8.statustext)

    print("\nSettle takes the slack up, and refuses when there is none")
    port9 = StubSerial(position=600)
    dev9 = build(module, tango, port9, BacklashSteps=40)
    start(dev9, 600)
    dev9.do_settle()
    wait_idle(dev9)
    check("in and back out", port9.sent[-2:], ["+40", "-40"])
    check("same place", dev9.position, 600)
    dev9.BacklashSteps = 0
    try:
        dev9.do_settle()
        check("refused with no backlash set", False, True)
    except ValueError as exc:
        check_true("refused with no backlash set",
                   "BacklashSteps is 0" in str(exc))

    print("\nSetHold releases and re-holds the motor")
    dev9.BacklashSteps = 40
    dev9.do_sethold(False)
    wait_idle(dev9)
    check("sent E0", port9.sent[-1], "E0")
    check("the board let go", port9.holding, False)
    check("and the server knows it", dev9.holding, False)
    # The warning has to outlive the command that caused it: that state is
    # exactly when the position quietly stops meaning anything.
    check_true("status still warns once the command is over",
               "RELEASED" in dev9.statustext)

    print("\na move while released is refused, and nothing is sent")
    port9.sent = []
    for what, call in (("MoveSteps", lambda: dev9.do_movesteps(10)),
                       ("GoToPreset", lambda: dev9.do_gotopreset(2)),
                       ("Home", dev9.do_home),
                       ("Settle", dev9.do_settle)):
        try:
            call()
            check("%s refused" % what, False, True)
        except ValueError as exc:
            check_true("%-10s refused: released, and says what to do" % what,
                       "RELEASED" in str(exc) and "SetHold(True)" in str(exc))
    check("the board was never asked", port9.sent, [])
    check("so the position is untouched", dev9.position, 600)

    print("\nnor is a preset saved from a number that has stopped meaning it")
    try:
        dev9.do_savepreset(2)
        check("SavePreset refused", False, True)
    except ValueError as exc:
        check_true("SavePreset refused", "released" in str(exc))
    check("the property was not written", list(dev9.PresetPositions),
          [0, 1000, 2000, 3000])

    print("\nZero is allowed while released: it declares the reference")
    dev9.do_zero()
    wait_idle(dev9)
    check("sent Z", port9.sent[-1], "Z")
    check("position is zero", dev9.position, 0)

    print("\nand re-holding warns that the count needs a reference again")
    dev9.do_sethold(True)
    wait_idle(dev9)
    check("sent E1", port9.sent[-1], "E1")
    check("holding again", port9.holding, True)
    check("and the server knows it", dev9.holding, True)
    dev9.released_since_reference = True     # as a release before Z left it
    dev9.do_movesteps(10)
    wait_idle(dev9)
    check("the move now goes through", dev9.position, 10)
    check_true("status says the count needs a Home()",
               "Home()" in dev9.statustext)
    dev9.do_home()                           # no flag fitted: ERR nohome
    wait_idle(dev9)
    check_true("a failed Home does not clear the warning",
               dev9.released_since_reference)
    dev9.do_zero()
    wait_idle(dev9)
    check("a reference clears it", dev9.released_since_reference, False)
    check_true("and the warning is gone from Status",
               "Home()" not in dev9.statustext)

    print("\nthe board is believed about the hold state, not this end")
    # Someone on a serial terminal types E0 behind the server's back: the
    # board refuses the move, and the refusal path re-reads the truth.
    port9.holding = False
    dev9.do_movesteps(50)                    # the server thinks it may
    wait_idle(dev9)
    check("not a fault: the board declined", dev9.state, tango.DevState.ON)
    check_true("status carries the board's reason",
               "nohold" in dev9.statustext)
    check("and the server has caught up", dev9.holding, False)
    try:
        dev9.do_movesteps(50)
        check("the next move is refused here", False, True)
    except ValueError:
        check("the next move is refused here", True, True)

    print("\nthe wrong board is not driven")
    cases = (
        ("Motor Sputtering v2", "did not identify itself"),
        ("MotorApertura 1 contraste", "protocol version 1"),
        # Version 2 is one of ours, and the direction is already right on
        # it: it is refused because it would count steps it never took once
        # the motor is released with ENABLE wired.
        ("MotorApertura 2 contraste", "protocol version 2"),
        ("MotorApertura 3 iluminacion", "is the 'iluminacion' aperture"),
        ("MotorApertura", "gave no protocol version"),
    )
    for identity, why in cases:
        other = build(module, tango, StubSerial(identity=identity),
                      ExpectedIdentity="contraste")
        problem = other.identity_problem(identity)
        check_true("%-32s -> %s" % (identity, why), why in problem)
    right = build(module, tango, StubSerial(), ExpectedIdentity="contraste")
    check("the contrast board passes",
          right.identity_problem("MotorApertura 3 contraste"), "")
    check("and any name passes when none is expected",
          build(module, tango, StubSerial()).identity_problem(
              "MotorApertura 3 iluminacion"), "")

    print("\nevery exchange carries a deadline")
    # A read with no timeout is how a device server stops answering at all.
    slow = StubSerial()
    dev4 = build(module, tango, slow)
    dev4.exchange("?", extra_wait=12.0)
    check("timeout sized for the move", slow.timeout,
          module.REPLY_MARGIN + 12.0)
    dev4.do_home()
    check("and homing gets the long one", dev4.jobs.get()[0][0][2], 180.0)

    print("\n%s" % ("FAILURES: %d" % FAILS if FAILS else "all checks passed"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
