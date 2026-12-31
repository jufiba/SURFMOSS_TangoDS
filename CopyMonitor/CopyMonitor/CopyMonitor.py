# -*- coding: utf-8 -*-
#
# This file is part of the CopyMonitor project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" CopyMonitor

Says when an instrument computer last copied its data to hematite, and goes to
ALARM when it has stopped doing so. One device per computer.

It copies nothing. Each computer copies its own data on a schedule, with no
Tango involved, and after a copy that went well it leaves a small status file
on hematite. This server looks for the *absence* of that file being renewed,
so the reason does not matter: expired credentials, network, full disk, a
script that never ran.

  computer switched off    -> OFF. Normal for an instrument nobody is using.
  on, copied recently      -> ON
  on, no copy for longer
  than MaxAgeHours         -> ALARM. Counted from when the computer was seen
                              to come on, so that one started after a week off
                              gets the time to make its first copy.
  status files unreadable  -> FAULT. That is about this end or hematite, and
                              says nothing about whether the computer copies.

The status directory is a network mount, and a mount whose server has gone can
block a read for minutes. All of that happens in a thread of its own; the
Tango side only looks at the last result, and goes to FAULT if the thread has
stopped producing them.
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
# PROTECTED REGION ID(CopyMonitor.additionnal_import) ENABLED START #
import os
import sys
import time
import socket
import threading

# Consecutive failed connections before the computer counts as switched off.
# One is not enough: calling it off restarts the MaxAgeHours count, so a lossy
# network would keep the alarm from ever going off.
OFF_AFTER = 3

CONNECT_TIMEOUT = 3.0

# How far ahead of this clock a status file may be. Its date is set by
# hematite. Beyond this the two clocks disagree and the age means nothing.
CLOCK_SLACK = 600.0


def host_answers(host, port):
    """True if something at the other end replied, even to refuse."""
    try:
        socket.create_connection((host, port), CONNECT_TIMEOUT).close()
        return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return False


def read_status(directory, name):
    """(time of the last copy, fields), or (None, {}) if it never copied.

    Raises OSError if the directory itself cannot be read. An unmounted share
    must not look like a computer that has never copied, hence the listing.
    """
    if name not in os.listdir(directory):
        return None, {}
    with open(os.path.join(directory, name), "rb") as stream:
        text = stream.read(4096).decode("utf-8", "replace")
        copied = os.fstat(stream.fileno()).st_mtime
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return copied, fields


class Watcher(object):
    """Everything that can block, and what it found. No Tango in here."""

    def __init__(self, directory, name, host, port, period):
        self.directory, self.name = directory, name
        self.host, self.port = host, port
        self.period = period
        self.stop = threading.Event()
        self.misses = 0
        # Replaced whole, never modified, so a reader needs no lock.
        self.result = None
        self.checked = time.monotonic()     # or created, until the first one

    def start(self):
        # Daemon: a read stuck on a dead mount must not keep the server alive.
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stop.is_set():
            self.check()
            self.stop.wait(self.period)

    def check(self):
        last = self.result or {"on": False, "since": None}
        now = time.time()
        if host_answers(self.host, self.port):
            self.misses = 0
            on = True
        else:
            self.misses += 1
            on = last["on"] and self.misses < OFF_AFTER
        since = (last["since"] or now) if on else None
        copied, fields, error = None, {}, ""
        try:
            copied, fields = read_status(self.directory, self.name)
        except Exception as exc:
            error = "Cannot read %s: %s" % (self.directory, exc)
        self.result = {"on": on, "since": since, "copied": copied,
                       "fields": fields, "error": error}
        self.checked = time.monotonic()

    def stalled(self):
        """Seconds without a result, or 0 while that is within reason."""
        silent = time.monotonic() - self.checked
        return silent if silent > 3 * self.period + 30 else 0


def when(stamp):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))


def judge(result, stalled, max_age, now):
    """(state, status) from what the watcher last found."""
    if stalled:
        return (tango.DevState.FAULT, "No answer for %.0f s: the mount of the "
                "status directory is probably stuck" % stalled)
    if result is None:
        return tango.DevState.INIT, "First check in progress"
    if result["error"]:
        return tango.DevState.FAULT, result["error"]
    copied = result["copied"]
    if copied is not None and copied - now > CLOCK_SLACK:
        return (tango.DevState.FAULT, "The last copy is dated in the future "
                "(%s): this clock and hematite's disagree" % when(copied))
    if copied is None:
        last = "never copied"
    else:
        last = "last copy %s (%.1f h ago)" % (when(copied),
                                              max(0.0, now - copied) / 3600.0)
    if not result["on"]:
        return tango.DevState.OFF, "Computer off; " + last
    waiting = now - max(copied or 0.0, result["since"])
    if waiting > max_age * 3600.0:
        return (tango.DevState.ALARM, "NOT COPYING: computer on since %s or "
                "earlier; %s" % (when(result["since"]), last))
    return tango.DevState.ON, "Computer on; " + last
# PROTECTED REGION END #    //  CopyMonitor.additionnal_import

__all__ = ["CopyMonitor", "main"]


class CopyMonitor(Device):
    """
    Says when an instrument computer last copied its data to hematite.
    """
    # PROTECTED REGION ID(CopyMonitor.class_variable) ENABLED START #
    watcher = None

    def _found(self):
        """The last result if it can be trusted, else None."""
        result = self.watcher.result
        if result is None or result["error"] or self.watcher.stalled():
            return None
        return result

    @staticmethod
    def _invalid(value):
        return (value, time.time(), tango.AttrQuality.ATTR_INVALID)

    @staticmethod
    def _latin1(text):
        # Tango strings are latin-1. A file name with anything else in it
        # would raise instead of being shown.
        return text.encode("latin-1", "replace").decode("latin-1")
    # PROTECTED REGION END #    //  CopyMonitor.class_variable

    # -----------------
    # Device Properties
    # -----------------

    StatusDir = device_property(
        dtype='str', default_value=""
    )

    Computer = device_property(
        dtype='str', default_value=""
    )

    Host = device_property(
        dtype='str', default_value=""
    )

    Port = device_property(
        dtype='int', default_value=22
    )

    MaxAgeHours = device_property(
        dtype='double', default_value=3.0
    )

    CheckPeriod = device_property(
        dtype='double', default_value=60.0
    )

    # ----------
    # Attributes
    # ----------

    LastCopy = attribute(
        dtype='str',
        label="Last copy",
    )

    HoursSinceCopy = attribute(
        dtype='double',
        label="Time since last copy",
        unit="h",
        format="%.1f",
    )

    LastData = attribute(
        dtype='str',
        label="Newest data",
    )

    ComputerOn = attribute(
        dtype='bool',
        label="Computer on",
    )

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        # PROTECTED REGION ID(CopyMonitor.init_device) ENABLED START #
        name = self.Computer or self.get_name().split("/")[-1]
        self.watcher = Watcher(self.StatusDir, name,
                               self.Host or name + ".lab", self.Port,
                               max(1.0, self.CheckPeriod))
        if not self.StatusDir:
            self.set_state(tango.DevState.FAULT)
            self.set_status("The StatusDir property is not set")
            return
        self.set_state(tango.DevState.INIT)
        self.watcher.start()
        # PROTECTED REGION END #    //  CopyMonitor.init_device

    def always_executed_hook(self):
        # PROTECTED REGION ID(CopyMonitor.always_executed_hook) ENABLED START #
        # Runs before State too, which is all AlarmNotifier ever asks for.
        if not self.StatusDir:
            return
        state, status = judge(self.watcher.result, self.watcher.stalled(),
                              self.MaxAgeHours, time.time())
        self.set_state(state)
        self.set_status(self._latin1(status))
        # PROTECTED REGION END #    //  CopyMonitor.always_executed_hook

    def delete_device(self):
        # PROTECTED REGION ID(CopyMonitor.delete_device) ENABLED START #
        if self.watcher is not None:
            self.watcher.stop.set()
        # PROTECTED REGION END #    //  CopyMonitor.delete_device

    # ------------------
    # Attributes methods
    # ------------------

    def read_LastCopy(self):
        # PROTECTED REGION ID(CopyMonitor.LastCopy_read) ENABLED START #
        found = self._found()
        if found is None or found["copied"] is None:
            return self._invalid("")
        return when(found["copied"])
        # PROTECTED REGION END #    //  CopyMonitor.LastCopy_read

    def read_HoursSinceCopy(self):
        # PROTECTED REGION ID(CopyMonitor.HoursSinceCopy_read) ENABLED START #
        found = self._found()
        if found is None or found["copied"] is None:
            return self._invalid(0.0)
        return max(0.0, time.time() - found["copied"]) / 3600.0
        # PROTECTED REGION END #    //  CopyMonitor.HoursSinceCopy_read

    def read_LastData(self):
        # PROTECTED REGION ID(CopyMonitor.LastData_read) ENABLED START #
        found = self._found()
        text = found["fields"].get("ultimo_dato", "") if found else ""
        return self._latin1(text) if text else self._invalid("")
        # PROTECTED REGION END #    //  CopyMonitor.LastData_read

    def read_ComputerOn(self):
        # PROTECTED REGION ID(CopyMonitor.ComputerOn_read) ENABLED START #
        # Good even when hematite is not: the two checks are independent.
        if self.watcher.result is None or self.watcher.stalled():
            return self._invalid(False)
        return self.watcher.result["on"]
        # PROTECTED REGION END #    //  CopyMonitor.ComputerOn_read


    # --------
    # Commands
    # --------

# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # PROTECTED REGION ID(CopyMonitor.main) ENABLED START #
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((CopyMonitor,), args=args, **kwargs)
    # PROTECTED REGION END #    //  CopyMonitor.main

if __name__ == '__main__':
    main()
