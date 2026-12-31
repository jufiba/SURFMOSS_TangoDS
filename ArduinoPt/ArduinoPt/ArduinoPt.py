# -*- coding: utf-8 -*-
#
# This file is part of the ArduinoPt project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" ArduinoPt

An Arduino connected to a Pt module.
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
# PROTECTED REGION ID(ArduinoPt.additionnal_import) ENABLED START #
import os
import sys
import math
import time
import serial


class ArduinoPtError(Exception):
    """The board gave no temperature. The text says why."""


class NoRTD(ArduinoPtError):
    """The board answers, and says that it has no resistor to read."""

# PROTECTED REGION END #    //  ArduinoPt.additionnal_import

__all__ = ["ArduinoPt", "main"]


class ArduinoPt(Device):
    """
    An Arduino connected to a Pt module.
    """
    # PROTECTED REGION ID(ArduinoPt.class_variable) ENABLED START #

    # Opening the port resets the Arduino, and what it is sent while it starts
    # is lost. Asked 3 s after opening, it always answered (31-dic-2026).
    BootTime = 3.0
    # The firmware answers once per turn of its loop: 0.6 to 2.6 s measured.
    ReplyTime = 4.0
    # How many times init_device asks before giving up.
    Tries = 3

    def open_port(self):
        self.ser=serial.Serial(self.SerialPort,9600,bytesize=8,parity="N",stopbits=1,
                               timeout=self.ReplyTime,write_timeout=1)
        self.ready_at=time.monotonic()+self.BootTime

    def close_port(self):
        ser,self.ser=self.ser,None
        if (ser is not None):
            try:
                ser.close()
            except Exception as e:
                self.debug_stream("Closing %s: %s"%(self.SerialPort,e))

    def ask(self):
        """One *PT exchange: the temperature, or ArduinoPtError."""
        try:
            # A reply that came after its own request timed out is not the
            # reply to this one.
            self.ser.reset_input_buffer()
            self.ser.write(b"*PT\n")
            raw=self.ser.readline()
        except Exception as e:
            # Not only SerialException: a USB adapter that went away also
            # raises OSError or termios.error. This descriptor is dead even if
            # the adapter comes back, so the next read opens a new one.
            self.close_port()
            raise ArduinoPtError("Lost %s: %s"%(self.SerialPort,e))
        if (not raw):
            raise ArduinoPtError("No response from the Arduino on %s"%self.SerialPort)
        pt=raw.decode("ascii","replace").strip()
        if (pt=="Fault"):
            raise NoRTD("The Arduino answers, but reports no Pt resistor connected")
        # A line cut short by the timeout can still look like a number.
        try:
            value=float(pt) if raw.endswith(b"\n") else math.nan
        except ValueError:
            value=math.nan
        if (not math.isfinite(value)):
            raise ArduinoPtError("Unusable answer from the Arduino on %s: %r"
                                 %(self.SerialPort,raw))
        return value

    def good(self,value):
        self.set_state(tango.DevState.ON)
        self.set_status("Pt resistor connected, %.2f C read at %s"
                        %(value,time.strftime("%Y-%m-%d %H:%M:%S")))

    def bad(self,why):
        self.set_state(tango.DevState.FAULT)
        self.set_status(str(why))
        self.error_stream(str(why))
    # PROTECTED REGION END #    //  ArduinoPt.class_variable

    # -----------------
    # Device Properties
    # -----------------

    SerialPort = device_property(
        dtype='str', default_value="/dev/ttyS0"
    )

    # ----------
    # Attributes
    # ----------

    Temperature = attribute(
        dtype='double',
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(ArduinoPt.init_device) ENABLED START #
        # An exception escaping init_device makes PyTango exit the whole
        # server, and the Starter then leaves it for dead. FAULT with the
        # reason, not OFF: OFF means an instrument that answered and has
        # its output disabled.
        self.ser=None
        self.ready_at=0.0
        try:
            self.open_port()
        except Exception as e:
            self.bad("Can't open %s: %s"%(self.SerialPort,e))
            return
        # It used to ask once, at once, while the board was still restarting:
        # FAULT on every start with a board that worked.
        time.sleep(self.BootTime)
        for i in range(self.Tries):
            try:
                self.good(self.ask())
                return
            except NoRTD as e:
                self.bad(e)
                return
            except ArduinoPtError as e:
                self.bad(e)
                if (self.ser is None):
                    return
        # PROTECTED REGION END #    //  ArduinoPt.init_device
    def always_executed_hook(self):
        # PROTECTED REGION ID(ArduinoPt.always_executed_hook) ENABLED START #
        pass
        # PROTECTED REGION END #    //  ArduinoPt.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(ArduinoPt.delete_device) ENABLED START #
        if (getattr(self,"ser",None) is not None):
            self.close_port()
        # PROTECTED REGION END #    //  ArduinoPt.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_Temperature(self):
        # PROTECTED REGION ID(ArduinoPt.Temperature_read) ENABLED START #
        # 0.0 is a believable temperature, so without a reading the value is
        # INVALID. A good reading sets ON: before, a FAULT stayed for ever.
        try:
            if (self.ser is None):
                try:
                    self.open_port()
                except Exception as e:
                    raise ArduinoPtError("Can't open %s: %s"%(self.SerialPort,e))
            if (time.monotonic()<self.ready_at):
                # No sleep here: it would hold the client.
                raise ArduinoPtError("%s open again, the Arduino is restarting"
                                     %self.SerialPort)
            value=self.ask()
        except ArduinoPtError as e:
            self.bad(e)
            return (0.0,time.time(),AttrQuality.ATTR_INVALID)
        self.good(value)
        return value
        # PROTECTED REGION END #    //  ArduinoPt.Temperature_read


    # --------
    # Commands
    # --------

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(ArduinoPt.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((ArduinoPt,), args=args, **kwargs)
    # PROTECTED REGION END #    //  ArduinoPt.main

if __name__ == '__main__':
    main()
