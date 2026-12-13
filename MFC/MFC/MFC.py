# -*- coding: utf-8 -*-
#
# This file is part of the MFC project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" KISS Mass Flow Controller Driver

Simple driver for the Bronkhorst Mass Flow Controllers.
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
# PROTECTED REGION ID(MFC.additionnal_import) ENABLED START #
import os
import sys
import serial
# PROTECTED REGION END #    //  MFC.additionnal_import

class MFCError(Exception):
    """The controller did not answer, or answered something that is not a
    FLOW-BUS frame. One exception for all of it: to every caller the causes
    mean the same thing, that nothing on this port can be trusted to be the
    right mass flow controller.
    """
    pass


# FLOW-BUS node. The reads below use the same node as the existing SetPoint
# and Measure frames (":0680..."), so an instrument that answers those answers
# these.
NODE = 0x80

# Identification parameters, from the Bronkhorst RS232 interface manual
# (917027), "IDENTIFICATION PARAMETERS". Process 113 holds them; the type
# nibble 0x60 marks a string.
PROC_IDENT = 113
PARAM_SERIAL = 3
PARAM_USERTAG = 6
PARAM_MODEL = 2

__all__ = ["MFC", "main"]


class MFC(Device):
    """
    Simple driver for the Bronkhorst Mass Flow Controllers.
    """
    # PROTECTED REGION ID(MFC.class_variable) ENABLED START #
    def ask_string(self, process, param):
        """Read one string identification parameter, or raise MFCError.

        The request is the manual's own example for the serial number,
        generalised: `:07 <node> 04 <proc> <0x60|param> <proc> <0x60|param> 00`
        -- the trailing 00 is "string length not defined", so the instrument
        returns however long the value is. For the serial number of node 0x80
        that is literally `:0780047163716300`, the frame printed in the manual.

        The answer is `:<len><node> 02 <proc> <param> <strlen> <bytes...>` with
        the value NUL-terminated. A command byte of 00 is a status message, not
        a value: that is what an instrument that dislikes the request sends,
        and reading it as a string gave mojibake instead of an error.
        """
        tag = "%02X%02X" % (process, 0x60 | param)
        req = (":07%02X04%s%s00\r\n" % (NODE, tag, tag)).encode("ascii")
        self.ser.reset_input_buffer()
        self.ser.write(req)
        line = self.ser.readline()
        text = line.decode("ascii", "replace").strip()
        if not text.startswith(":"):
            raise MFCError("no FLOW-BUS reply to process %d parameter %d "
                           "(read %r)" % (process, param, line))
        try:
            data = bytes.fromhex(text[1:])
        except ValueError:
            raise MFCError("reply to process %d parameter %d is not hex: %r"
                           % (process, param, line))
        # Every index below is guarded: a short read returns a short frame
        # rather than raising, and data[2] on a 2-byte frame was an IndexError.
        if len(data) < 3:
            raise MFCError("truncated reply (%d bytes): %r" % (len(data), line))
        if data[2] == 0x00:
            raise MFCError("the instrument refused process %d parameter %d "
                           "with status %s"
                           % (process, param,
                              data[3] if len(data) > 3 else "(none given)"))
        if data[2] != 0x02:
            raise MFCError("unrecognised reply command 0x%02x: %r"
                           % (data[2], line))
        if len(data) < 7:
            raise MFCError("reply carries no value: %r" % line)
        body = data[6:]
        if b"\x00" in body:
            body = body[:body.index(b"\x00")]
        return body.decode("ascii", "replace").strip()
    # PROTECTED REGION END #    //  MFC.class_variable

    # -----------------
    # Device Properties
    # -----------------

    SerialPort = device_property(
        dtype='str',
        mandatory=True
    )

    # The serial number is the only thing that tells two identical controllers
    # apart. Left empty, any Bronkhorst on this port is accepted -- which is
    # what would let a swapped cable dose one gas through the other's
    # controller, with both devices healthy and ON. Same reasoning and the
    # same empty default as MotorApertura's ExpectedIdentity.
    ExpectedSerial = device_property(
        dtype='str', default_value=""
    )

    # ----------
    # Attributes
    # ----------

    SetPoint = attribute(
        dtype='double',
        access=AttrWriteType.READ_WRITE,
        label="setPoint",
        unit="%",
        standard_unit="%",
        display_unit="%",
        format="%4.1f",
        max_value=100.0,
        min_value=0.0,
    )

    Measure = attribute(
        dtype='double',
        label="Measured",
        unit="%",
        standard_unit="%",
        display_unit="%",
        format="%4.1f",
        max_value=100.0,
        min_value=0.0,
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(MFC.init_device) ENABLED START #
        # An exception escaping init_device makes PyTango exit the whole
        # server, and the Starter then leaves it for dead. FAULT with the
        # reason, not OFF: OFF means an instrument that answered and has
        # its output disabled.
        self.ser=None
        try:
            self.ser=serial.Serial(self.SerialPort,baudrate=38400,bytesize=8,parity="N",stopbits=1,timeout=1)
        except (serial.SerialException,ValueError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Can't open %s: %s"%(self.SerialPort,e))
            self.error_stream("Can't open %s: %s"%(self.SerialPort,e))
            return
        # Opening the port used to be the whole of init_device: the device
        # said ON without ever asking what was on the other end. A mass flow
        # controller that is not the one meant still accepts a setpoint, so
        # the first sign of a swapped cable was the wrong gas flowing. Ask who
        # it is, and refuse anything that cannot say.
        try:
            sn = self.ask_string(PROC_IDENT, PARAM_SERIAL)
        except (MFCError, serial.SerialException, OSError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Nothing on %s answers as a Bronkhorst FLOW-BUS "
                            "instrument: %s"%(self.SerialPort,e))
            self.error_stream("No FLOW-BUS identity on %s: %s"
                              %(self.SerialPort,e))
            return
        # Best effort only: these are for the status line, and an instrument
        # that gave its serial number has already proved what it is.
        try:
            model = self.ask_string(PROC_IDENT, PARAM_MODEL)
        except (MFCError, serial.SerialException, OSError):
            model = "(model unread)"
        try:
            usertag = self.ask_string(PROC_IDENT, PARAM_USERTAG)
        except (MFCError, serial.SerialException, OSError):
            usertag = ""
        if self.ExpectedSerial and sn != self.ExpectedSerial.strip():
            self.set_state(tango.DevState.FAULT)
            self.set_status("The controller on %s has serial %r, not the "
                            "expected %r: this is the wrong instrument, and "
                            "driving it would dose the wrong line."
                            %(self.SerialPort,sn,self.ExpectedSerial))
            self.error_stream("Wrong serial on %s: %r (wanted %r)"
                              %(self.SerialPort,sn,self.ExpectedSerial))
            return
        if not self.ExpectedSerial:
            self.warn_stream(
                "ExpectedSerial is not set, so any Bronkhorst on %s is "
                "accepted. Set it to %r to make a swapped cable FAULT "
                "instead of dosing the wrong gas."%(self.SerialPort,sn))
        self.set_state(tango.DevState.ON)
        self.set_status("Connected to Bronkhorst %s, serial %s%s"
                        %(model,sn," (%s)"%usertag if usertag else ""))
        # PROTECTED REGION END #    //  MFC.init_device
    def always_executed_hook(self):
        # PROTECTED REGION ID(MFC.always_executed_hook) ENABLED START #
        pass
        # PROTECTED REGION END #    //  MFC.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(MFC.delete_device) ENABLED START #
        if (self.ser is not None):
            self.ser.close()
        pass
        # PROTECTED REGION END #    //  MFC.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_SetPoint(self):
        # PROTECTED REGION ID(MFC.SetPoint_read) ENABLED START #
        message=b":06800401210121\r\n"
        self.ser.write(message)
        response=self.ser.readline()
        value=int(response[11:15],16)
        return(value/320.0)
        # PROTECTED REGION END #    //  MFC.SetPoint_read

    def write_SetPoint(self, value):
        # PROTECTED REGION ID(MFC.SetPoint_write) ENABLED START #
        value=int(320.0*value)
        hx='{:04x}'.format(value)
        message=(":0680010121"+hx+"\r\n").encode("ascii")
        self.ser.write(message)
        response=self.ser.readline()
        print(response)
        # PROTECTED REGION END #    //  MFC.SetPoint_write

    def read_Measure(self):
        # PROTECTED REGION ID(MFC.Measure_read) ENABLED START #
        message=b":06800401210120\r\n"
        self.ser.write(message)
        response=self.ser.readline()
        value=int(response[11:15],16)
        return(value/320.0)
        # PROTECTED REGION END #    //  MFC.Measure_read


    # --------
    # Commands
    # --------

    @command(
    )
    @DebugIt()
    def Blink(self):
        # PROTECTED REGION ID(MFC.Blink) ENABLED START #
        message=b":06800100600139\r\n"
        self.ser.write(message)
        response=self.ser.readline()
        print(response)
        # PROTECTED REGION END #    //  MFC.Blink

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(MFC.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((MFC,), args=args, **kwargs)
    # PROTECTED REGION END #    //  MFC.main

if __name__ == '__main__':
    main()
