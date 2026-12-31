# -*- coding: utf-8 -*-
#
# This file is part of the VarianTV301nav project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" Varian TV301NAV

Driver for interfacing with the Varian/Agilent TV301 Navigator pump with integrated controller.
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
# PROTECTED REGION ID(VarianTV301nav.additionnal_import) ENABLED START #
import os
import sys
import serial
# PROTECTED REGION END #    //  VarianTV301nav.additionnal_import

__all__ = ["VarianTV301nav", "main"]


class VarianError(Exception):
    pass


class VarianTV301nav(Device):
    """
    Driver for interfacing with the Varian/Agilent TV301 Navigator pump with integrated controller.
    """
    # PROTECTED REGION ID(VarianTV301nav.class_variable) ENABLED START #

    status_code=["Stop","WaitinIntlk","Starting","Auto-tuning","Braking","Normal","Fail"]

    def sendcommand(self,win,data):
        cmd=b'\x02\x80'+win.encode("ascii")+b'\x31'+data.encode("ascii")+b'\x03'
        full_cmd=cmd+self.crc_code(cmd).encode("ascii")
        self.ser.write(full_cmd)
        return(self.ser.read(6)[2])

    def readcommand(self,win,nb):
        """Send a window-read request and return its validated data field.

        Frame: STX ADDR WIN(3) COM DATA(n) ETX CRC(2), confirmed against the
        controller manual ("RS 232/RS 485 COMMUNICATION DESCRIPTION"): a read
        reply mirrors the request, so WIN and COM are echoed and DATA holds
        the value. Every field but DATA is checked before anything is
        trusted: STX marks the frame start, WIN and COM confirm this is the
        reply to *this* request and not a stale or mismatched one still in
        the pipe -- the failure mode where read_power's reply could be read
        back as read_temperature, both being 6 ASCII digits at the same
        offset with nothing checking which window answered -- and the CRC is
        the same XOR crc_code() computes for outgoing frames, verified by
        hand against the manual's own worked example. Any mismatch raises
        VarianError; nothing downstream sees an unvalidated byte.
        """
        self.ser.reset_input_buffer()
        cmd=b'\x02\x80'+win.encode("ascii")+b'\x30\x03'
        full_cmd=cmd+self.crc_code(cmd).encode("ascii")
        self.ser.write(full_cmd)
        resp=self.ser.read(nb)
        if len(resp)!=nb:
            raise VarianError("short reply to window %s: %d of %d bytes "
                              "arrived (timeout, cable, or wrong baud rate)"
                              %(win,len(resp),nb))
        if resp[0:1]!=b'\x02':
            raise VarianError("reply to window %s does not start with STX: "
                              "%r"%(win,resp))
        rwin=resp[2:5].decode("ascii","replace")
        if rwin!=win:
            raise VarianError("asked for window %s and the reply is for %s "
                              "(the exchange is out of step)"%(win,rwin))
        if resp[5:6]!=b'0':
            raise VarianError("reply to window %s is not a read reply: "
                              "command byte %r"%(win,resp[5:6]))
        if resp[-3:-2]!=b'\x03':
            raise VarianError("reply to window %s has no ETX where expected "
                              "-- the frame is not %d bytes for this window"
                              %(win,nb))
        rcrc=resp[-2:].decode("ascii","replace")
        want=self.crc_code(resp[:-2])
        if rcrc.lower()!=want.lower():
            raise VarianError("checksum mismatch on the reply to window %s: "
                              "computed %s, received %s"%(win,want,rcrc))
        return resp[6:-3].decode("ascii")

    def crc_code(self,a):
        result=0
        for i in range(1,len(a)):
            result = result ^ a[i]
        return('{:02x}'.format(result))

    def setSerialMode(self):
        self.sendcommand("008","0") # Serial mode, full control.

    # PROTECTED REGION END #    //  VarianTV301nav.class_variable

    # -----------------
    # Device Properties
    # -----------------

    serialPort = device_property(
        dtype='str',
        mandatory=True
    )

    # ----------
    # Attributes
    # ----------

    setSpeed = attribute(
        dtype='uint16',
        access=AttrWriteType.READ_WRITE,
        display_level=DispLevel.EXPERT,
        label="Set Speed",
        unit="Hz",
        standard_unit="Hz",
        display_unit="Hz",
        max_value=950,
        min_value=0,
    )

    temperature = attribute(
        dtype='uint16',
        label="temperature",
        unit="°C",
        standard_unit="°C",
        display_unit="°C",
        max_value=50,
        min_value=0,
    )

    power = attribute(
        dtype='uint16',
        label="power",
        unit="W",
        standard_unit="W",
        display_unit="W",
        max_value=150,
        min_value=0,
    )

    turboStatus = attribute(
        dtype='str',
        label="status",
    )

    running = attribute(
        dtype='bool',
        access=AttrWriteType.READ_WRITE,
        display_level=DispLevel.EXPERT,
        label="Running",
    )

    valveOperation = attribute(
        dtype='bool',
        access=AttrWriteType.READ_WRITE,
        display_level=DispLevel.EXPERT,
        label="valveOperation",
        unit="(false=automatic)",
    )

    ventValve = attribute(
        dtype='bool',
        access=AttrWriteType.READ_WRITE,
        display_level=DispLevel.EXPERT,
        label="ventValve",
        unit="(1=closed)",
    )

    errorCode = attribute(
        dtype='uint16',
        display_level=DispLevel.EXPERT,
        label="errorCode",
    )

    current = attribute(
        dtype='uint16',
        label="current",
        unit="mA",
        standard_unit="mA",
        display_unit="mA",
        format="%d",
    )

    voltage = attribute(
        dtype='uint16',
        label="voltage",
        unit="V",
        standard_unit="V",
        display_unit="V",
        format="%d",
    )

    frequency = attribute(
        dtype='uint16',
        label="frequency",
        unit="Hz",
        standard_unit="Hz",
        display_unit="Hz",
        max_value=963,
        min_value=0,
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(VarianTV301nav.init_device) ENABLED START #
        # An exception escaping init_device makes PyTango exit the whole
        # server, and the Starter then leaves it for dead: a switched-off
        # instrument took the process with it instead of leaving a device that
        # says why. FAULT, not OFF -- OFF is used below for an instrument that
        # answers and has its output disabled, which is a different fact.
        self.ser=None
        try:
            self.ser=serial.Serial(self.serialPort,baudrate=9600,bytesize=8,parity="N",stopbits=1,timeout=0.5)
        except (serial.SerialException,ValueError) as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("Can't open %s: %s"%(self.serialPort,e))
            self.error_stream("Can't open %s: %s"%(self.serialPort,e))
            return
        # read_running() does int(...[6:7]) on the reply, which is a
        # ValueError on the empty string a silent pump returns.
        try:
            running=self.read_running()
            self.setSerialMode() # Set comunicacion mode, not "remote"
            self.sendcommand("000","1" if running else "0")
        except Exception as e:
            self.set_state(tango.DevState.FAULT)
            self.set_status("No usable answer on %s: %s"%(self.serialPort,e))
            self.error_stream("No usable answer on %s: %s"%(self.serialPort,e))
            return
        if (running):
            self.set_state(tango.DevState.ON)
            self.set_status("VarianTV301 connected and running")
        else:
            self.set_state(tango.DevState.OFF)
            self.set_status("VarianTV301 connected")
        # PROTECTED REGION END #    //  VarianTV301nav.init_device
    def always_executed_hook(self):
        # PROTECTED REGION ID(VarianTV301nav.always_executed_hook) ENABLED START #
        # Read-on-demand: every read_* talks to the hardware when called, no
        # background loop and no cached value to freeze. UpdateCount would be
        # decorative here -- a count of client reads, not a heartbeat -- so
        # none is published; a dead instrument surfaces as an unreadable
        # attribute, which AnalogInterlock already reports as FAULT.
        pass
        # PROTECTED REGION END #    //  VarianTV301nav.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(VarianTV301nav.delete_device) ENABLED START #
        # Closes the port and says nothing to the pump. It used to put it back
        # in remote mode (window 008 = 1) "just in case", and that can START
        # it: in remote mode the START/STOP input rules, and the cover
        # connector this pump wears ties START and INTERLOCK to their active
        # level (manual, p. 74, "Plug & Pump"). Stopping the server, or an
        # Init, must leave the pump as it was.
        if (getattr(self,"ser",None) is not None):
            self.ser.close()
        # PROTECTED REGION END #    //  VarianTV301nav.delete_device
    def read_setSpeed(self):
        # PROTECTED REGION ID(VarianTV301nav.setSpeed_read) ENABLED START #
        return(int(self.readcommand("120",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.setSpeed_read

    def write_setSpeed(self, value):
        # PROTECTED REGION ID(VarianTV301nav.setSpeed_write) ENABLED START #
        if value>150:
            speed_str="%06d"%value
            res=self.sendcommand("120",speed_str)
            if (res==21):
                self.set_status("SetSpeed not done")
                self.debug_stream("SetSpeed not done")
            elif (res==6):
                print("OK")
            else:
                print(res)
        # PROTECTED REGION END #    //  VarianTV301nav.setSpeed_write

    def read_temperature(self):
        # PROTECTED REGION ID(VarianTV301nav.temperature_read) ENABLED START #
        return(int(self.readcommand("204",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.temperature_read

    def read_power(self):
        # PROTECTED REGION ID(VarianTV301nav.power_read) ENABLED START #
        return(int(self.readcommand("202",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.power_read

    def read_turboStatus(self):
        # PROTECTED REGION ID(VarianTV301nav.turboStatus_read) ENABLED START #
        return(self.status_code[int(self.readcommand("205",15))])
        # PROTECTED REGION END #    //  VarianTV301nav.turboStatus_read

    def read_running(self):
        # PROTECTED REGION ID(VarianTV301nav.running_read) ENABLED START #
        response=int(self.readcommand("000",10))
        if (response==0):
            return False
        else:
            return True
        # PROTECTED REGION END #    //  VarianTV301nav.running_read

    def write_running(self, value):
        # PROTECTED REGION ID(VarianTV301nav.running_write) ENABLED START #
        if (value==True):
            res=self.sendcommand("000","1")
        else:
            res=self.sendcommand("000","0")
        # PROTECTED REGION END #    //  VarianTV301nav.running_write

    def read_valveOperation(self):
        # PROTECTED REGION ID(VarianTV301nav.valveOperation_read) ENABLED START #
        response=int(self.readcommand("125",10))
        if (response==0):
            return False
        elif (response==1):
            return True
        return False # Default
        # PROTECTED REGION END #    //  VarianTV301nav.valveOperation_read

    def write_valveOperation(self, value):
        # PROTECTED REGION ID(VarianTV301nav.valveOperation_write) ENABLED START #
        if (value==True):
            res=self.sendcommand("125","1")
        else:
            res=self.sendcommand("125","0")
        # PROTECTED REGION END #    //  VarianTV301nav.valveOperation_write

    def read_ventValve(self):
        # PROTECTED REGION ID(VarianTV301nav.ventValve_read) ENABLED START #
        response=int(self.readcommand("122",10))
        if (response==0):
            return False
        elif (response==1):
            return True
        return True # Default True, closed
        # PROTECTED REGION END #    //  VarianTV301nav.ventValve_read

    def write_ventValve(self, value):
        # PROTECTED REGION ID(VarianTV301nav.ventValve_write) ENABLED START #
        if (value==True):
            res=self.sendcommand("122","1")
        else:
            res=self.sendcommand("122","0")
        # PROTECTED REGION END #    //  VarianTV301nav.ventValve_write

    def read_errorCode(self):
        # PROTECTED REGION ID(VarianTV301nav.errorCode_read) ENABLED START #
        # Window 206 ("Error code", Numeric, 6 bytes) per the controller
        # manual -- this used to read window 125 ("Set the vent valve
        # operation", Logic, 1 byte), the same window read_valveOperation
        # reads, so this attribute never reported a fault code: only ever 0
        # or 1, borrowed from the wrong window. Window 206 is an 8-bit fault
        # mask (NO CONNECTION / PUMP OVERTEMP / CONTROLL. OVERTEMP /
        # POWER FAIL / AUX FAIL / OVERVOLTAGE / SHORT CIRCUIT / TOO HIGH
        # LOAD per the manual's bit figure); returned raw here, as
        # turboStatus's code is the only one decoded in this server.
        return(int(self.readcommand("206",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.errorCode_read

    def read_current(self):
        # PROTECTED REGION ID(VarianTV301nav.current_read) ENABLED START #
        return(int(self.readcommand("200",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.current_read

    def read_voltage(self):
        # PROTECTED REGION ID(VarianTV301nav.voltage_read) ENABLED START #
        return(int(self.readcommand("201",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.voltage_read

    def read_frequency(self):
        # PROTECTED REGION ID(VarianTV301nav.frequency_read) ENABLED START #
        return(int(self.readcommand("203",15)))
        # PROTECTED REGION END #    //  VarianTV301nav.frequency_read


    # --------
    # Commands
    # --------

    @command(
    )
    @DebugIt()
    def Start(self):
        # PROTECTED REGION ID(VarianTV301nav.Start) ENABLED START #
        self.sendcommand("000","1")
        self.set_state(tango.DevState.ON)
        # PROTECTED REGION END #    //  VarianTV301nav.Start

    @command(
    )
    @DebugIt()
    def Stop(self):
        # PROTECTED REGION ID(VarianTV301nav.Stop) ENABLED START #
        self.sendcommand("000","0")
        self.set_state(tango.DevState.OFF)
        # PROTECTED REGION END #    //  VarianTV301nav.Stop

    @command(
    dtype_in='uint16', 
    dtype_out='bool', 
    )
    @DebugIt()
    def SetSpeed(self, argin):
        # PROTECTED REGION ID(VarianTV301nav.SetSpeed) ENABLED START #
        if (argin>950):
            argin=950
        elif (argin<150):
            argin=150
        speed_str="%06d"%argin
        res=self.sendcommand("120",speed_str)
        if (res==21):
            return(False)
        elif (res==6):
            return(True)
        else:
            return(False)
        # PROTECTED REGION END #    //  VarianTV301nav.SetSpeed

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(VarianTV301nav.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((VarianTV301nav,), args=args, **kwargs)
    # PROTECTED REGION END #    //  VarianTV301nav.main

if __name__ == '__main__':
    main()
