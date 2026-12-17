# -*- coding: utf-8 -*-
#
# This file is part of the CenterOneGauge project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" VacuumGauge

Single-Channel Vacuum Gauge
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
# PROTECTED REGION ID(CenterOneGauge.additionnal_import) ENABLED START #
import os
import sys
import time
import serial
# PROTECTED REGION END #    //  CenterOneGauge.additionnal_import

class CenterOneError(Exception):
    """The controller did not answer, or refused the mnemonic with a NAK.
    One exception for both, because to every caller they mean the same
    thing: there is nothing to trust on this port.
    """
    pass


# UNI reports which unit the controller is displaying and sending. The codes
# are from the TPG 261 / TPG 262 Communication Protocol, BG 805 198 BE
# (0109), section 2.2.4 -- the Inficon-designed sibling of this controller,
# which is the nearest document there is: no CENTER ONE manual is in the
# repository, and its mnemonic set matches this one command for command.
# Confirmed on the real gauge, which answers 0 while displaying mbar.
UNIT_CODES = {"0": "mbar", "1": "Torr", "2": "Pascal"}

__all__ = ["CenterOneGauge", "main"]


class CenterOneGauge(Device):
    """
    Single-Channel Vacuum Gauge
    """
    # PROTECTED REGION ID(CenterOneGauge.class_variable) ENABLED START #

    def formatdata(self,str_data):
        status = str_data[0]
        data = str_data[2:]
        return status , float(data)

    def sendcommand(self, str_command):
        self.ser.write(str_command.encode("ascii"))
        resp=self.ser.read_until(b"\r\n")
        return resp.decode("ascii")

    def ask(self, mnemonic):
        """Send one parameterless mnemonic and return its data, or raise.

        The protocol is a two-step handshake: the mnemonic is acknowledged
        first and the data is fetched afterwards with ENQ.

            MNE<CR>      ->  <ACK><CR><LF>       (or <NAK><CR><LF>)
            <ENQ>        ->  <data><CR><LF>

        A mnemonic sent with no parameter reports; the same mnemonic with a
        parameter would set. Nothing here ever appends one, so `ask` cannot
        change a unit, a setpoint, a baud rate or a relay.

        read_Pressure deliberately does not go through this: it has to set
        the state and the status on every path and return INVALID rather
        than raise, and routing it through an exception would change what a
        failed read does to a device an interlock watches.
        """
        self.ser.reset_input_buffer()
        self.ser.write((mnemonic+"\r").encode("ascii"))
        control=self.ser.read_until(b"\r\n")
        # A read that times out returns short rather than raising, so the
        # empty case has to be told apart from the refused one by name.
        if (control==b""):
            raise CenterOneError("no answer to %s"%mnemonic)
        if (control.startswith(b"\x15")):
            raise CenterOneError("the controller refused %s with NAK"%mnemonic)
        if (not control.startswith(b"\x06")):
            raise CenterOneError("unrecognised answer to %s: %r"
                                 %(mnemonic,control))
        self.ser.write(b"\x05")
        data=self.ser.read_until(b"\r\n")
        if (data==b""):
            raise CenterOneError("%s was acknowledged but no data followed"
                                 %mnemonic)
        return data.decode("ascii","replace").strip()

    # PROTECTED REGION END #    //  CenterOneGauge.class_variable

    # -----------------
    # Device Properties
    # -----------------

    SerialPort = device_property(
        dtype='str',
    )

    # The gauge head the controller reports to TID. This gauge answers ITR,
    # a Leybold Ionivac transmitter; the Inficon-designed sibling documents
    # TPR, IKR9, IKR11, PKR, PBR, IMR, CMR, noSEn and noid for the same
    # field, so a head swapped for another kind, or unplugged, shows up here
    # as a different string and is refused.
    ExpectedTransmitter = device_property(
        dtype='str', default_value="ITR"
    )

    # The nearest thing this controller has to a serial number: PNR, the
    # firmware part number with its modification index. It is NOT unique to
    # the unit -- two CENTER ONEs with the same firmware answer the same
    # string -- so it tells a CENTER ONE from another instrument, not one
    # CENTER ONE from another. Nothing in the mnemonic set returns a
    # per-unit serial number; see the README. Left empty, any program
    # number is accepted and the server logs the one it found.
    ExpectedProgram = device_property(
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
        # PROTECTED REGION ID(CenterOneGauge.init_device) ENABLED START #
        # An exception escaping init_device makes PyTango exit the whole
        # server, and the Starter then leaves it for dead. FAULT with the
        # reason instead, so an unplugged gauge leaves a device that says so.
        self.ser=None
        try:
            self.ser=serial.Serial(self.SerialPort,9600,bytesize=8,parity="N",stopbits=1,timeout=1)
        except (serial.SerialException,ValueError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Can't open %s: %s"%(self.SerialPort,e))
            self.error_stream("Can't open %s: %s"%(self.SerialPort,e))
            return
        # Opening the port used to be the whole of init_device: the device
        # said ON without ever asking what was on the other end. Anything
        # that enumerated as a serial port -- another gauge, another
        # Arduino, a moved cable -- was accepted, and the first wrong
        # pressure was the first sign. Ask, and refuse what does not answer.
        try:
            program = self.ask("PNR")
            head = self.ask("TID")
            unit = self.ask("UNI")
        except (CenterOneError, serial.SerialException, OSError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("No usable answer on %s: %s"%(self.SerialPort,e))
            self.error_stream("No usable answer on %s: %s"%(self.SerialPort,e))
            return
        if (head.strip().upper()!=self.ExpectedTransmitter.strip().upper()):
            self.set_state(tango.DevState.FAULT)
            self.set_status("The controller on %s reports gauge head %r, not "
                            "the expected %r. Refusing to read it."
                            %(self.SerialPort,head,self.ExpectedTransmitter))
            self.error_stream("Wrong gauge head on %s: %r"
                              %(self.SerialPort,head))
            return
        if (self.ExpectedProgram
                and program.strip()!=self.ExpectedProgram.strip()):
            self.set_state(tango.DevState.FAULT)
            self.set_status("The controller on %s runs program %r, not the "
                            "expected %r: this is not the same unit."
                            %(self.SerialPort,program,self.ExpectedProgram))
            self.error_stream("Wrong program number on %s: %r (wanted %r)"
                              %(self.SerialPort,program,self.ExpectedProgram))
            return
        # Pressure is published as mbar, and the number the gauge sends
        # carries no unit: the unit is a front-panel setting. Torr read as
        # mbar is a factor of 1.33 wrong in the safe direction and Pascal is
        # a factor of 100 wrong in the dangerous one, and nothing in the
        # protocol would say so. Converting here would hide the setting
        # instead of surfacing it, so a gauge set to anything but mbar is
        # refused rather than silently reinterpreted.
        if (unit.strip()!="0"):
            self.set_state(tango.DevState.FAULT)
            self.set_status("The gauge on %s is set to %s (UNI=%s), but "
                            "Pressure is published as mbar. Set the gauge "
                            "back to mbar, or the readings are wrong by that "
                            "factor."
                            %(self.SerialPort,
                              UNIT_CODES.get(unit.strip(),"an unknown unit"),
                              unit.strip()))
            self.error_stream("Wrong unit on %s: UNI=%r"
                              %(self.SerialPort,unit))
            return
        if (not self.ExpectedProgram):
            self.warn_stream(
                "ExpectedProgram is not set, so any CENTER ONE on %s is "
                "accepted. Set it to %r to refuse a controller that is not "
                "this one. Note that it is a firmware number, not a per-unit "
                "serial number: this protocol has none."
                %(self.SerialPort,program))
        self.set_state(tango.DevState.ON)
        self.set_status("Connected to a CENTER ONE, program %s, gauge head "
                        "%s, reading in %s"%(program,head,UNIT_CODES["0"]))
        # PROTECTED REGION END #    //  CenterOneGauge.init_device
    def always_executed_hook(self):
        # PROTECTED REGION ID(CenterOneGauge.always_executed_hook) ENABLED START #
        # Read-on-demand: every read_* talks to the hardware when called, no
        # background loop and no cached value to freeze. UpdateCount would be
        # decorative here -- a count of client reads, not a heartbeat -- so
        # none is published; a dead instrument surfaces as an unreadable
        # attribute, which AnalogInterlock already reports as FAULT.
        pass
        # PROTECTED REGION END #    //  CenterOneGauge.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(CenterOneGauge.delete_device) ENABLED START #
        if (self.ser is not None):
            self.ser.close()
        # PROTECTED REGION END #    //  CenterOneGauge.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_Pressure(self):
        # PROTECTED REGION ID(CenterOneGauge.Pressure_read) ENABLED START #
        """Read the pressure, and make the state say what this read found.

        The state used to be set ON once in init_device and moved to OFF by a
        failed read, with nothing that could ever move it back. One transient
        exchange therefore left the device reading pressure correctly and
        reporting OFF for ever: leem/vacuum/gaugeEvap was found at 3.6 mbar,
        ATTR_VALID, state OFF, and came back ON the moment it was restarted.
        Every path here sets the state, in both directions.

        The same was true of the status, and it outlived the fix above by a
        few days. Only the failing paths wrote one, so the text kept whatever
        the last failure had said, for ever. On 20-sep-2026 gaugeEvap read
        4.3 mbar at ATTR_VALID, state ON, while its status still said "The
        gauge did not acknowledge PR1" from a collision with the hygrometer
        that had been resolved the evening before -- a device working
        perfectly and describing itself as broken, which is the same lie as
        the reverse and costs the same time to chase. The good path now says
        what it read and when, so a status that stops moving is visibly a
        status that stopped moving.

        0.0 on a pressure gauge reads as perfect vacuum, which is the most
        dangerous value this attribute can hand to an interlock or an alarm:
        it says the chamber is fine at exactly the moment nothing is known.
        Every path with no reading returns INVALID instead. Same reasoning as
        LeyboldIG3, SEAWaterflowmeter and TempSensorDS18B20.
        """
        rcontrol = self.sendcommand("PR1 \r")
        if (not rcontrol.startswith("\x06")):
            # rcontrol[0] on an empty string was an IndexError, which is what a
            # read that times out now produces.
            self.set_state(tango.DevState.FAULT)
            self.set_status("The gauge did not acknowledge PR1: %r"%rcontrol)
            self.error_stream("The gauge did not acknowledge PR1: %r"%rcontrol)
            return (0.0,time.time(),tango.AttrQuality.ATTR_INVALID)
        rdata = self.sendcommand("\x05")
        try:
            (status,data)=self.formatdata(rdata)
        except (IndexError,ValueError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Unreadable answer to PR1: %r (%s)"%(rdata,e))
            self.error_stream("Unreadable answer to PR1: %r"%rdata)
            return (0.0,time.time(),tango.AttrQuality.ATTR_INVALID)
        # The first field is the measurement status, and 0 is the only value
        # that means the number after it is a reading. Confirmed against the
        # gauge: PR1 answers \x06, ENQ answers "0, 3.6000E+00". The non-zero
        # codes are not told apart here because no manual for this gauge is in
        # the repository; the code is reported verbatim so it can be looked up.
        if (status!="0"):
            self.set_state(tango.DevState.FAULT)
            self.set_status("The gauge reports measurement status %s, not 0, "
                            "so there is no reading"%status)
            self.debug_stream("The gauge reports measurement status %s"%status)
            return (0.0,time.time(),tango.AttrQuality.ATTR_INVALID)
        self.set_state(tango.DevState.ON)
        self.set_status("Pressure %g mbar, read at %s"
                        %(data,time.strftime("%Y-%m-%d %H:%M:%S")))
        return data
        # PROTECTED REGION END #    //  CenterOneGauge.Pressure_read


    # --------
    # Commands
    # --------

    @command(
    )
    @DebugIt()
    def Reset(self):
        # PROTECTED REGION ID(CenterOneGauge.Reset) ENABLED START #
        self.set_state(tango.DevState.OFF)

        rcontrol = self.sendcommand("RES [,1] \r")
        if rcontrol[0] == "\x06":
            rdata = self.sendcommand("\x05")
            if rdata[0] == "0":
                self.set_state(tango.DevState.ON)
            else:
                return rdata

        # PROTECTED REGION END #    //  CenterOneGauge.Reset

    @command(
    dtype_in='str', 
    dtype_out='str', 
    )
    @DebugIt()
    def sendCommand(self, argin):
        # PROTECTED REGION ID(CenterOneGauge.sendCommand) ENABLED START #
        rdata = self.sendcommand(argin)			
        return rdata
        # PROTECTED REGION END #    //  CenterOneGauge.sendCommand

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(CenterOneGauge.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((CenterOneGauge,), args=args, **kwargs)
    # PROTECTED REGION END #    //  CenterOneGauge.main

if __name__ == '__main__':
    main()
