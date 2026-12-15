# -*- coding: utf-8 -*-
#
# This file is part of the MKSGauge project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" MKSGauge Reader

This is a very simple reader for the PDR9000 unit with a 972B transducer.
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
# PROTECTED REGION ID(MKSGauge.additionnal_import) ENABLED START #
import os
import sys
import time
import serial
# PROTECTED REGION END #    //  MKSGauge.additionnal_import

class MKSError(Exception):
    """The transducer did not answer, or answered something that is not a
    frame. One exception for all of it, because to every caller the three
    causes mean the same thing: there is nothing to trust on this port.
    """
    pass


__all__ = ["MKSGauge", "main"]


class MKSGauge(Device):
    """
    This is a very simple reader for the PDR9000 unit with a 972B transducer.
    """
    # PROTECTED REGION ID(MKSGauge.class_variable) ENABLED START #
    def ask(self, query):
        """Send one status query and return its payload, or raise MKSError.

        Syntax, from the 972B manual: a query is `@<addr><query>?;FF` and the
        answer `@<addr>ACK<data>;FF`, or `@<addr>NAK<code>;FF` when the
        transducer refuses it. The queries go to 254, the universal address,
        and the transducer answers with its OWN address -- 253 here. The
        address in the reply is therefore parsed rather than compared against
        the one written, which is also what makes this work if the transducer
        is ever readdressed.
        """
        self.ser.reset_input_buffer()
        self.ser.write(("@254%s;FF" % query).encode("ascii"))
        raw = self.ser.read_until(b";FF")
        text = raw.decode("ascii", "replace")
        # A read that times out returns short rather than raising, so every
        # check below is on length first and content second.
        if not text.startswith("@") or not text.endswith(";FF"):
            raise MKSError("no reply to %s (read %r)" % (query, raw))
        body = text[1:-3]
        i = 0
        while i < len(body) and body[i].isdigit():
            i += 1
        kind, data = body[i:i + 3], body[i + 3:]
        if kind == "NAK":
            raise MKSError("the transducer refused %s with NAK %s"
                           % (query, data))
        if kind != "ACK":
            raise MKSError("unrecognised reply to %s: %r" % (query, raw))
        return data
    # PROTECTED REGION END #    //  MKSGauge.class_variable

    # -----------------
    # Device Properties
    # -----------------

    SerialPort = device_property(
        dtype='str',
        mandatory=True
    )

    Speed = device_property(
        dtype='uint',
        mandatory=True
    )

    # The transducer answers MD? with `972`, not with the `972B` printed on
    # its label, on its manual and in the manual's own example reply. Read
    # from the real one on sputtering (serial 1020131642, firmware 1.22) on
    # 15-dic-2026: a default of "972B" taken from the manual would have
    # faulted the only transducer there is, on every start.
    ExpectedModel = device_property(
        dtype='str', default_value="972"
    )

    # The one field that tells two identical transducers apart. Left empty,
    # any 972B on this port is accepted -- which is what lets a swapped cable
    # read the wrong chamber with a perfectly healthy ON. Same reasoning, and
    # the same empty default, as MotorApertura's ExpectedIdentity.
    ExpectedSerial = device_property(
        dtype='str', default_value=""
    )

    # ----------
    # Attributes
    # ----------

    Pressure = attribute(
        dtype='double',
        label="Pressure",
        unit="mbar",
        standard_unit="mbar",
        display_unit="mbar",
        format="%4.2e",
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(MKSGauge.init_device) ENABLED START #
        # An exception escaping init_device makes PyTango exit the whole
        # server, and the Starter then leaves it for dead. FAULT with the
        # reason, not OFF: OFF means an instrument that answered and has
        # its output disabled.
        self.ser=None
        try:
            self.ser=serial.Serial(self.SerialPort,baudrate=self.Speed,bytesize=8,parity="N",stopbits=1,timeout=0.5)
        except (serial.SerialException,ValueError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Can't open %s: %s"%(self.SerialPort,e))
            self.error_stream("Can't open %s: %s"%(self.SerialPort,e))
            return
        # Opening the port used to be the whole of init_device: the device
        # said ON without ever asking what was on the other end. Anything that
        # enumerated as a serial port -- another gauge, another Arduino, a
        # moved cable -- was accepted, and the first wrong pressure reading
        # was the first sign. Ask, and refuse what does not answer.
        # Not named `serial`: that would shadow the module for the whole of
        # init_device and turn the serial.Serial() call above into an
        # UnboundLocalError.
        try:
            maker = self.ask("MF?")
            model = self.ask("MD?")
            sn = self.ask("SN?")
        except (MKSError, serial.SerialException, OSError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("No usable answer on %s: %s"%(self.SerialPort,e))
            self.error_stream("No usable answer on %s: %s"%(self.SerialPort,e))
            return
        if model.strip().upper() != self.ExpectedModel.strip().upper():
            self.set_state(tango.DevState.FAULT)
            self.set_status("The transducer on %s is a %r by %r, not the "
                            "expected %r. Refusing to read it as one."
                            %(self.SerialPort,model,maker,self.ExpectedModel))
            self.error_stream("Wrong model on %s: %r"%(self.SerialPort,model))
            return
        if self.ExpectedSerial and sn.strip() != self.ExpectedSerial.strip():
            self.set_state(tango.DevState.FAULT)
            self.set_status("The %s on %s has serial %r, not the expected "
                            "%r: this is the wrong transducer."
                            %(model,self.SerialPort,sn,self.ExpectedSerial))
            self.error_stream("Wrong serial on %s: %r (wanted %r)"
                              %(self.SerialPort,sn,self.ExpectedSerial))
            return
        if not self.ExpectedSerial:
            self.warn_stream(
                "ExpectedSerial is not set, so any %s on %s is accepted. "
                "Set it to %r to make a swapped cable FAULT instead of "
                "reading the wrong chamber."
                %(model,self.SerialPort,sn))
        self.set_state(tango.DevState.ON)
        self.set_status("Connected to %s %s, serial %s"%(maker,model,sn))
        # PROTECTED REGION END #    //  MKSGauge.init_device
    def always_executed_hook(self):
        # PROTECTED REGION ID(MKSGauge.always_executed_hook) ENABLED START #
        # Read-on-demand: every read_* talks to the hardware when called, no
        # background loop and no cached value to freeze. UpdateCount would be
        # decorative here -- a count of client reads, not a heartbeat -- so
        # none is published; a dead instrument surfaces as an unreadable
        # attribute, which AnalogInterlock already reports as FAULT.
        pass
        # PROTECTED REGION END #    //  MKSGauge.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(MKSGauge.delete_device) ENABLED START #
        if (self.ser is not None):
            self.ser.close()
        # PROTECTED REGION END #    //  MKSGauge.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_Pressure(self):
        # PROTECTED REGION ID(MKSGauge.Pressure_read) ENABLED START #
        if self.ser is None:
            return (0.0, time.time(), tango.AttrQuality.ATTR_INVALID)
        self.ser.write(b"@254PR4?;FF")
        a=self.ser.read_until(b";FF")
        if (a[0:7]==b"@253ACK"):
            try:
                return float(a[7:15])
            except ValueError:
                pass
        # 0.0 on a pressure gauge reads as perfect vacuum -- the worst value
        # to hand an interlock or an alarm. A non-ACK, empty or unparseable
        # reply is INVALID, not 9999 mbar (a number a client could act on).
        return (0.0, time.time(), tango.AttrQuality.ATTR_INVALID)
        # PROTECTED REGION END #    //  MKSGauge.Pressure_read


    # --------
    # Commands
    # --------

    @command(
    dtype_in='str', 
    dtype_out='str', 
    display_level=DispLevel.EXPERT,
    )
    @DebugIt()
    def sendCommand(self, argin):
        # PROTECTED REGION ID(MKSGauge.sendCommand) ENABLED START #
        self.ser.write((argin+";FF").encode("ascii"))
        return self.ser.read_until(b";FF").decode("ascii")
        # PROTECTED REGION END #    //  MKSGauge.sendCommand

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(MKSGauge.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((MKSGauge,), args=args, **kwargs)
    # PROTECTED REGION END #    //  MKSGauge.main

if __name__ == '__main__':
    main()
