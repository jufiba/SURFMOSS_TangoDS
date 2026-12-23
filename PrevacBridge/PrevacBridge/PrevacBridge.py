# -*- coding: utf-8 -*-
#
# This file is part of the PrevacBridge project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

""" PrevacBridge

Read-only mirror, in the laboratory's Tango, of the Prevac XPS on the LH10
chamber. The Prevac system keeps its own Tango database on xps.lab:20000,
which its Spectrium software depends on and which is not ours to touch.

STRICTLY READ-ONLY. There is an X-ray source and an electron gun at the other
end. The only calls this file makes on a Prevac device are set_timeout_millis()
and read_attributes(), with names from the fixed lists below. No command, no
write, no event subscription, and no attribute carrying an image or a spectrum
(about 650k elements each). tools/test_prevacbridge.py checks that by parsing
this file, so it fails if someone adds one.

Clients never wait for xps.lab: each source has its own thread, every
attribute returns what that thread last stored, and the age of the reading is
judged when the client asks. A thread stuck in a call therefore cannot leave
an old value looking current.

What is published, and when it is believed:

  source unreachable        -> values INVALID, State UNKNOWN. Normal: the PC
                               and the instruments are often off
  reading older than
  StaleTime                 -> the same
  source State listed in
  UntrustedStates           -> values INVALID. With the hardware off the
                               Prevac servers go on answering ATTR_VALID
                               zeros, and a zero water flow is an alarm
  operate not 0 or 1        -> values INVALID. It reads 2 with the hardware
                               off, and also with it on and the cooling box
                               missing. Prevac does not document it
  source State FAULT        -> values INVALID, State FAULT
  operate = 0 / 1           -> State STANDBY / ON
  ON, with an attribute
  outside its min/max alarm -> State ALARM. Tango does that by itself, and only
                               from ON, so nothing alarms in STANDBY
  source goes to ALARM
  while operating           -> State ALARM, whatever operate says from then on,
                               until the source leaves ALARM. Without having
                               been operating it is only said in Status
"""

# PyTango imports
import tango
from tango.server import run
from tango.server import Device
from tango.server import attribute
from tango.server import device_property
from tango import AttrQuality, DevState
# Additional import
import collections
import os
import sys
import threading
import time

__all__ = ["PrevacXR40B", "PrevacES40", "PrevacEA15", "main"]


Snapshot = collections.namedtuple(
    "Snapshot", "mono wall state status values problems tripped")

EMPTY = {int: 0, float: 0.0, bool: False, str: ""}


class Gate(object):
    """One per Prevac *server*: at most one request in flight, shared backoff.

    Their servers serialise on the instrument's bus. A request that timed out
    here is still being worked on there, so sending the next one to a sibling
    device would only queue behind it.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.closed_until = 0.0


_gates = {}
_gates_lock = threading.Lock()


def gate_for(server):
    with _gates_lock:
        return _gates.setdefault(server, Gate())


def open_source(database, device, timeout_ms):
    """Return (proxy, name of the Prevac server behind it).

    Separate so that the tests can put a simulated Prevac here.
    """
    host, _, port = database.partition(":")
    server = tango.Database(host, int(port)).get_device_info(device).ds_full_name
    proxy = tango.DeviceProxy("tango://%s/%s" % (database, device))
    proxy.set_timeout_millis(timeout_ms)
    return proxy, server


def is_timeout(exc):
    if not isinstance(exc, tango.DevFailed):
        return False
    return any(err.reason == "API_DeviceTimedOut" or "CallTimedout" in err.desc
               for err in exc.args)


def explain(exc):
    """The error in one line, saying which step failed.

    The first entry of a Tango error is the lowest-level one. For a server
    that is not running that is a CORBA code, or "The connection request was
    delayed", because opening the proxy has just tried. Neither says what to do.
    """
    if isinstance(exc, tango.DevFailed) and exc.args:
        reasons = [err.reason for err in exc.args]
        if "API_CantConnectToDatabase" in reasons:
            return "the Prevac database does not answer (is that PC on?)"
        if "API_CantConnectToDevice" in reasons:
            return ("the Prevac database answers but this device's server does "
                    "not (are the servers on that PC started?)")
        return " ".join(exc.args[0].desc.split())
    return "%s" % (exc,)


class Source(threading.Thread):
    """Reads one Prevac device into self.snap, for ever.

    snap is replaced whole, never modified, so a client needs no lock and
    cannot see half of one reading and half of the next.
    """

    def __init__(self, ds, device, wanted, retry_min, retry_max):
        threading.Thread.__init__(self, name="PrevacBridge-%s" % device)
        self.daemon = True
        self.ds = ds
        self.device = device
        self.wanted = wanted                 # {attribute: python type}
        self.retry_min = retry_min
        self.retry_max = retry_max
        self.stop_event = threading.Event()
        self.snap = None                     # last successful reading
        self.error = None                    # why the last attempt failed
        self.operating = False               # see trip()
        self.calm_since = None
        self.attempts = 0
        self.count = 0
        self.proxy = None
        self.gate = None

    def run(self):
        delay = self.retry_min
        wait = 0.0
        while not self.stop_event.wait(wait):
            try:
                done = self.read_once()
            except Exception as exc:
                self.failed(exc)
                wait = delay
                delay = min(delay * 2, self.retry_max)
                continue
            if done:
                delay = self.retry_min
            wait = self.ds.PollPeriod

    def read_once(self):
        """One batched read. False if the server is still backing off."""
        if self.proxy is None:
            proxy, server = open_source(
                self.ds.SourceDatabase.strip(), self.device,
                self.ds.ProxyTimeout)
            self.gate = gate_for(server)
            self.proxy = proxy
            self.ds.info_stream("%s is served by %s" % (self.device, server))
        names = ["State", "Status"] + list(self.wanted)
        with self.gate.lock:
            if (time.monotonic() < self.gate.closed_until
                    or self.stop_event.is_set()):
                return False
            try:
                replies = self.proxy.read_attributes(names)
            except Exception as exc:
                if is_timeout(exc):
                    self.gate.closed_until = time.monotonic() + self.retry_min
                raise
        self.store(replies)
        return True

    def store(self, replies):
        if replies[0].has_failed:
            raise RuntimeError("its State cannot be read")
        state = str(replies[0].value).upper()
        status = "" if replies[1].has_failed else str(replies[1].value)
        values, problems = {}, []
        for reply, (name, kind) in zip(replies[2:], self.wanted.items()):
            if reply.has_failed:
                problems.append("%s: read error" % name)
            elif reply.quality == AttrQuality.ATTR_INVALID or reply.value is None:
                continue
            else:
                try:
                    values[name] = kind(reply.value)
                except (TypeError, ValueError):
                    problems.append("%s: %r is not %s"
                                    % (name, reply.value, kind.__name__))
        now = time.monotonic()
        tripped = self.trip(now, state, values.get("operate"))
        self.ds.discard(values)
        self.snap = Snapshot(now, time.time(), state, " ".join(status.split()),
                             values, problems, tripped)
        self.count += 1
        self.attempts += 1
        if self.error is not None:
            self.ds.info_stream("%s answers again" % self.device)
        self.error = None

    def trip(self, now, state, operate):
        """True if the source is in ALARM and was operating when it went there.

        What operate reads after an interlock trips is not known, so it is not
        asked: only whether it was 1 before. State and operate may not change
        in the same reading, hence StaleTime of margin before a source that
        stopped operating without an alarm counts as switched off normally.
        """
        if operate == 1:
            self.operating, self.calm_since = True, None
        if state == "ALARM":
            return self.operating
        if operate != 1 and self.operating:
            if self.calm_since is None:
                self.calm_since = now
            elif now - self.calm_since > self.ds.StaleTime:
                self.operating = False
        return False

    def failed(self, exc):
        self.proxy = None                    # look the device up again
        text = explain(exc)
        # Only the transition is logged: this PC is off most nights.
        if self.error is None:
            self.ds.warn_stream("%s not readable: %s" % (self.device, text))
        self.error = text
        self.attempts += 1

    # --- what the clients see: memory only, never the network ---------------

    def fresh(self):
        """The last reading if it still describes the present, else None."""
        snap = self.snap
        if snap is None or self.error is not None:
            return None
        if time.monotonic() - snap.mono > self.ds.StaleTime:
            return None
        return snap

    def distrust(self, snap):
        """Why a reading that did arrive is not to be believed, or None."""
        if snap.state == "FAULT" or snap.state in self.ds.untrusted:
            return "source State is %s" % snap.state
        if "operate" in self.wanted and snap.values.get("operate") not in (0, 1):
            return ("operate = %s, which is neither 0 nor 1"
                    % snap.values.get("operate"))
        return None

    def trusted(self):
        snap = self.fresh()
        return None if snap is None or self.distrust(snap) else snap

    def why_not(self):
        snap = self.snap
        if self.error is not None:
            return "%s not readable: %s" % (self.device, self.error)
        if snap is None:
            return "%s: waiting for the first reading" % self.device
        return "%s: no reading for %.0f s" % (
            self.device, time.monotonic() - snap.mono)


def invalid(kind):
    return (EMPTY[kind], time.time(), AttrQuality.ATTR_INVALID)


_declared = []


def declared():
    """{source: {attribute: type}} of the mirrors declared since last asked.

    Called right after each class, so what is requested from Prevac is exactly
    what the class publishes, without a second list to keep in step.
    """
    wanted = {}
    for key, name, kind in _declared:
        wanted.setdefault(key, {})[name] = kind
    del _declared[:]
    return wanted


def mirror(key, name, kind):
    """Reader of one mirrored value. `key` says which of the device's sources."""
    _declared.append((key, name, kind))

    def read(self):
        source = self.sources.get(key)
        snap = source.trusted() if source else None
        if snap is None or name not in snap.values:
            return invalid(kind)
        return (snap.values[name], snap.wall, AttrQuality.ATTR_VALID)
    return read


def about(key, what):
    """Reader of one value about the link itself; valid while offline too."""
    def read(self):
        source = self.sources.get(key)
        if source is None:
            return invalid({"count": int, "age": float}.get(what, str))
        snap = source.snap
        if what == "count":
            return source.count
        if what in ("state", "status"):
            snap = source.fresh()
            if snap is None:
                return "OFFLINE" if what == "state" else source.why_not()
            return snap.state if what == "state" else snap.status
        if snap is None:
            return invalid(float if what == "age" else str)
        if what == "age":
            return time.monotonic() - snap.mono
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(snap.wall))
    return read


class PrevacMirror(Device):
    """What the three devices share. Not registered by itself."""

    SOURCES = {}                             # {key: Prevac device name}
    WANTED = {}                              # {key: {attribute: type}}
    MAIN = "main"                            # the source that sets the State

    # -----------------
    # Device Properties
    # -----------------

    SourceDatabase = device_property(
        dtype='str', default_value="xps.lab:20000",
        doc="host:port of the Prevac Tango database. Only ever read.")

    PollPeriod = device_property(
        dtype='double', default_value=2.0,
        doc="Seconds between readings of each source.")

    ProxyTimeout = device_property(
        dtype='int', default_value=1500,
        doc="Client timeout towards the Prevac devices, in milliseconds.")

    StaleTime = device_property(
        dtype='double', default_value=10.0,
        doc="Seconds after which an unrefreshed reading becomes INVALID.")

    RetryMin = device_property(
        dtype='double', default_value=5.0,
        doc="Seconds before the first retry of a source that failed. "
            "Doubles on each failure up to RetryMax.")

    RetryMax = device_property(
        dtype='double', default_value=60.0,
        doc="Longest wait between retries, in seconds. The detector HV cards "
            "always wait this long.")

    UntrustedStates = device_property(
        dtype='str', default_value="UNKNOWN,FAULT",
        doc="Source States in which its values are published as INVALID. "
            "FAULT is always one of them.")

    # ---------------
    # General methods
    # ---------------

    def init_device(self):
        Device.init_device(self)
        self.sources = {}
        self.untrusted = set()
        self.misconfigured = None
        try:
            self.configure()
        except Exception as exc:
            self.misconfigured = "Configuration failed: %s" % exc
            self.sources = {}
        self.judge()
        for source in self.sources.values():
            source.start()

    def configure(self):
        """Everything that can be wrong is found here, with no network."""
        host, sep, port = self.SourceDatabase.strip().partition(":")
        if not host or not sep or not port.isdigit():
            raise ValueError("SourceDatabase must be host:port, not %r"
                             % self.SourceDatabase)
        for name in ("PollPeriod", "ProxyTimeout", "StaleTime", "RetryMin"):
            if not getattr(self, name) > 0:
                raise ValueError("%s must be above 0" % name)
        if self.StaleTime <= self.PollPeriod:
            raise ValueError("StaleTime (%g) must be above PollPeriod (%g)"
                             % (self.StaleTime, self.PollPeriod))
        if self.RetryMax < self.RetryMin:
            raise ValueError("RetryMax (%g) must not be below RetryMin (%g)"
                             % (self.RetryMax, self.RetryMin))
        self.untrusted = set(s.strip().upper()
                             for s in self.UntrustedStates.split(",")
                             if s.strip())
        unknown = self.untrusted - set(DevState.names)
        if unknown:
            raise ValueError("UntrustedStates names no such state: %s"
                             % ", ".join(sorted(unknown)))

        for key, device in self.SOURCES.items():
            self.sources[key] = Source(self, device, self.WANTED.get(key, {}),
                                       self.retry_min(key), self.RetryMax)

    def retry_min(self, key):
        return self.RetryMin

    def always_executed_hook(self):
        self.judge()

    def past_limits(self, snap):
        """Text naming each value past its alarm or warning limits.

        Tango raises the ALARM itself; this is only so that Status says why
        when it is asked for alone, as AlarmNotifier does for its mail. Tango
        adds that text only if the State was evaluated just before.

        Do not get it by calling dev_state() from dev_status(). That was tried
        and it hangs the device: a client reading Status together with an
        attribute that has limits already holds that attribute, and evaluating
        the State waits for it for ever.
        """
        found = []
        attrs = self.get_device_attr()
        for name, value in snap.values.items():
            if type(value) is not float:
                continue
            props = attrs.get_attr_by_name(name).get_properties()
            for limit in ("min_alarm", "max_alarm", "min_warning",
                          "max_warning"):
                try:
                    bound = float(getattr(props, limit))
                except (TypeError, ValueError):
                    continue                 # "Not specified"
                if (value <= bound if limit.startswith("min")
                        else value >= bound):
                    found.append("%s = %g, %s is %g"
                                 % (name, value, limit, bound))
        return "; ".join(found)

    def discard(self, values):
        """Remove from a reading what the source itself says is not measured.

        Called from the reading thread: it must touch nothing but `values`.
        """

    def judge(self):
        """Derive State and Status now, so neither can outlive its reading."""
        if self.misconfigured:
            self.set_state(DevState.FAULT)
            self.set_status(self.misconfigured)
            return
        source = self.sources[self.MAIN]
        snap = source.fresh()
        if snap is None:
            self.set_state(DevState.UNKNOWN)
            self.set_status("Source offline. %s" % source.why_not())
            return
        reason = source.distrust(snap)
        if snap.state == "FAULT":
            errors = snap.values.get("errors")
            self.set_state(DevState.FAULT)
            self.set_status("%s is in FAULT: %s%s" % (
                source.device, snap.status,
                " | errors: %s" % errors if errors else ""))
            return
        if reason:
            if snap.tripped:
                self.set_state(DevState.ALARM)
                text = "Went into ALARM while operating. Values"
            else:
                self.set_state(DevState.UNKNOWN)
                text = "Values"
            self.set_status("%s not trusted, %s. %s is in %s: %s"
                            % (text, reason, source.device, snap.state,
                               snap.status))
            return
        state, text = self.working_state(snap)
        if snap.tripped:
            state = DevState.ALARM
            text = "Went into ALARM while operating. " + text
        if snap.problems:
            text += " | unreadable: " + "; ".join(snap.problems)
        if state in (DevState.ON, DevState.ALARM):
            limits = self.past_limits(snap)
            if limits:
                text = "Out of limits: %s | %s" % (limits, text)
        self.set_state(state)
        self.set_status(text)

    def working_state(self, snap):
        if snap.values["operate"] == 1:
            return DevState.ON, "Operating. Source is in %s: %s" % (
                snap.state, snap.status)
        return DevState.STANDBY, "Standby. Source is in %s: %s" % (
            snap.state, snap.status)

    def delete_device(self):
        for source in self.sources.values():
            source.stop_event.set()
        # A thread inside a call ends by itself when the call does. Waiting
        # for it here would hold the device for every client.
        deadline = time.monotonic() + 1.0
        for source in self.sources.values():
            if source.is_alive():
                source.join(timeout=max(0.0, deadline - time.monotonic()))


class PrevacXR40B(PrevacMirror):
    """XR40B X-ray source controller, dual anode, 15 kV / 50 mA."""

    SOURCES = {"main": "synthesium/xrays/xr40b"}

    # Prevac's own text, in `errors`, when the cooling box is off or unplugged.
    # The three water values then read 0.0 with quality VALID.
    BOX_LOST = "no communication with coolingbox"
    WATER = ("coolingWaterFlow", "coolingWaterTemp", "coolingWaterPres")

    def box_lost(self, values):
        return self.BOX_LOST in values.get("errors", "").lower()

    def discard(self, values):
        if self.box_lost(values):
            for name in self.WATER:
                values.pop(name, None)

    def working_state(self, snap):
        state, text = PrevacMirror.working_state(self, snap)
        if self.box_lost(snap.values):
            text = "Cooling box not answering, water unknown. " + text
            if state == DevState.ON:
                state = DevState.ALARM       # nobody is watching the water
        return state, text

    # ----------
    # Attributes
    # ----------

    sourceState = attribute(
        dtype='str', label="Source State", fget=about("main", "state"),
        doc="State reported by the Prevac device; OFFLINE if it cannot be read.")
    sourceStatus = attribute(
        dtype='str', label="Source Status", fget=about("main", "status"),
        doc="Status reported by the Prevac device, or why it cannot be read.")
    lastRead = attribute(
        dtype='str', label="Last read", fget=about("main", "last"),
        doc="Local time of the last successful reading.")
    lastReadAge = attribute(
        dtype='double', label="Last read age", unit="s", format="%6.1f",
        fget=about("main", "age"),
        doc="Seconds since the last successful reading.")
    UpdateCount = attribute(
        dtype='int', label="UpdateCount", format="%d",
        fget=about("main", "count"),
        doc="Successful readings since the server started.")

    operate = attribute(
        dtype='int', label="Operate", format="%d",
        fget=mirror("main", "operate", int),
        doc="0 = Standby, 1 = Operate. Prevac also gives 2, undocumented; "
            "INVALID here.")
    interlock = attribute(
        dtype='int', label="Interlock", format="%d",
        fget=mirror("main", "interlock", int),
        doc="0 = No interlock, 1 = Interlock.")
    remote = attribute(
        dtype='int', label="Remote", format="%d",
        fget=mirror("main", "remote", int))
    warnings = attribute(
        dtype='str', label="Warnings", fget=mirror("main", "warnings", str))
    errors = attribute(
        dtype='str', label="Errors", fget=mirror("main", "errors", str))
    emissionVoltage = attribute(
        dtype='double', label="Emission voltage", unit="V", format="%8.1f",
        fget=mirror("main", "emissionVoltage", float),
        doc="The setpoint, not a measurement, in spite of Prevac's name.")
    emissionCurrent = attribute(
        dtype='double', label="Emission current", unit="mA", format="%6.2f",
        fget=mirror("main", "emissionCurrent", float),
        doc="The setpoint, not a measurement, in spite of Prevac's name.")
    cathodeCurrent = attribute(
        dtype='double', label="Cathode current", unit="A", format="%6.2f",
        fget=mirror("main", "cathodeCurrent", float))
    leakageCurrent = attribute(
        dtype='double', label="Leakage current", unit="mA", format="%6.3f",
        fget=mirror("main", "leakageCurrent", float))
    powerOnAnode = attribute(
        dtype='double', label="Power on anode", unit="W", format="%6.1f",
        fget=mirror("main", "powerOnAnode", float))
    coolingWaterFlow = attribute(
        dtype='double', label="Cooling water flow", unit="l/min",
        format="%5.2f", fget=mirror("main", "coolingWaterFlow", float),
        doc="Its alarm threshold is the attribute property min_alarm.")
    coolingWaterTemp = attribute(
        dtype='double', label="Cooling water temperature", unit="°C",
        format="%5.1f", fget=mirror("main", "coolingWaterTemp", float))
    coolingWaterPres = attribute(
        dtype='double', label="Cooling water pressure", unit="bar",
        format="%5.2f", fget=mirror("main", "coolingWaterPres", float),
        doc="Water, not vacuum: the chamber gauge is lhs10/vacuum/gaugePCH.")
    emissionVoltageSetpoint = attribute(
        dtype='double', label="Emission voltage setpoint", unit="V",
        format="%8.1f", fget=mirror("main", "emissionVoltageSetpoint", float))
    emissionCurrentSetpoint = attribute(
        dtype='double', label="Emission current setpoint", unit="mA",
        format="%6.2f", fget=mirror("main", "emissionCurrentSetpoint", float))
    anodeSelect = attribute(
        dtype='int', label="Anode", format="%d",
        fget=mirror("main", "anodeSelect", int), doc="0 = First, 1 = Second.")
    firstAnodeName = attribute(
        dtype='str', label="First anode",
        fget=mirror("main", "firstAnodeName", str))
    secondAnodeName = attribute(
        dtype='str', label="Second anode",
        fget=mirror("main", "secondAnodeName", str))


PrevacXR40B.WANTED = declared()


class PrevacES40(PrevacMirror):
    """ES40 electron gun power supply."""

    SOURCES = {"main": "synthesium/electronsources/es40"}

    # ----------
    # Attributes
    # ----------

    sourceState = attribute(
        dtype='str', label="Source State", fget=about("main", "state"),
        doc="State reported by the Prevac device; OFFLINE if it cannot be read.")
    sourceStatus = attribute(
        dtype='str', label="Source Status", fget=about("main", "status"),
        doc="Status reported by the Prevac device, or why it cannot be read.")
    lastRead = attribute(
        dtype='str', label="Last read", fget=about("main", "last"),
        doc="Local time of the last successful reading.")
    lastReadAge = attribute(
        dtype='double', label="Last read age", unit="s", format="%6.1f",
        fget=about("main", "age"),
        doc="Seconds since the last successful reading.")
    UpdateCount = attribute(
        dtype='int', label="UpdateCount", format="%d",
        fget=about("main", "count"),
        doc="Successful readings since the server started.")

    operate = attribute(
        dtype='int', label="Operate", format="%d",
        fget=mirror("main", "operate", int), doc="0 = Off, 1 = On.")
    interlock = attribute(
        dtype='bool', label="Interlock",
        fget=mirror("main", "interlock", bool))
    deviceStatus = attribute(
        dtype='int', label="Device status", format="%d",
        fget=mirror("main", "deviceStatus", int))
    remote = attribute(
        dtype='int', label="Remote", format="%d",
        fget=mirror("main", "remote", int))
    warnings = attribute(
        dtype='str', label="Warnings", fget=mirror("main", "warnings", str))
    errors = attribute(
        dtype='str', label="Errors", fget=mirror("main", "errors", str))
    actualEnergyVoltage = attribute(
        dtype='double', label="Energy voltage", unit="V", format="%8.1f",
        fget=mirror("main", "actualEnergyVoltage", float))
    energyVoltageSetpoint = attribute(
        dtype='double', label="Energy voltage setpoint", unit="V",
        format="%8.1f", fget=mirror("main", "energyVoltageSetpoint", float))
    actualEmissionCurrent = attribute(
        dtype='double', label="Emission current", unit="uA", format="%8.2f",
        fget=mirror("main", "actualEmissionCurrent", float))
    emissionCurrentSetpoint = attribute(
        dtype='double', label="Emission current setpoint", unit="uA",
        format="%8.2f", fget=mirror("main", "emissionCurrentSetpoint", float))
    actualFocusVoltage = attribute(
        dtype='double', label="Focus voltage", unit="%", format="%6.2f",
        fget=mirror("main", "actualFocusVoltage", float))
    focusVoltageSetpoint = attribute(
        dtype='double', label="Focus voltage setpoint", unit="%",
        format="%6.2f", fget=mirror("main", "focusVoltageSetpoint", float))
    actualWehneltVoltage = attribute(
        dtype='double', label="Wehnelt voltage", unit="V", format="%6.1f",
        fget=mirror("main", "actualWehneltVoltage", float))
    wehneltVoltageSetpoint = attribute(
        dtype='double', label="Wehnelt voltage setpoint", unit="V",
        format="%6.1f", fget=mirror("main", "wehneltVoltageSetpoint", float))
    totalCathodeWorkTime = attribute(
        dtype='double', label="Cathode work time", unit="s", format="%10.0f",
        fget=mirror("main", "totalCathodeWorkTime", float))
    scanPositionX = attribute(
        dtype='double', label="Scan position X", unit="mm", format="%6.2f",
        fget=mirror("main", "scanPositionX", float))
    scanPositionY = attribute(
        dtype='double', label="Scan position Y", unit="mm", format="%6.2f",
        fget=mirror("main", "scanPositionY", float))
    scanAreaX = attribute(
        dtype='double', label="Scan area X", unit="mm", format="%6.2f",
        fget=mirror("main", "scanAreaX", float))
    scanAreaY = attribute(
        dtype='double', label="Scan area Y", unit="mm", format="%6.2f",
        fget=mirror("main", "scanAreaY", float))


PrevacES40.WANTED = declared()


class PrevacEA15(PrevacMirror):
    """EA15 hemispherical analyser: control, detector, camera and HV cards.

    analyzercontrol answers ON with the electronics switched off, so State
    says only that it answers. The electronics are electronics_online.
    """

    SOURCES = collections.OrderedDict((
        ("control", "EA15/instrument/analyzercontrol"),
        ("detector", "EA15/detector/detector"),
        ("camera", "EA15/camera/camera_sensor"),
        ("mcp", "EA15/rudi_hv/8"),
        ("phosphor", "EA15/rudi_hv/9"),
    ))
    MAIN = "control"
    PASS_ENERGIES = (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0)

    def retry_min(self, key):
        # With the electronics off these hang until the timeout, and their
        # server with them. Ask rarely.
        return self.RetryMax if key in ("mcp", "phosphor") else self.RetryMin

    def working_state(self, snap):
        return DevState.ON, ("analyzercontrol answers; detector electronics "
                             "%s" % {True: "online", False: "OFFLINE",
                                     None: "not read yet"}[self.electronics()])

    def electronics(self):
        """True, False, or None while neither card has been tried."""
        cards = [self.sources[k] for k in ("mcp", "phosphor")]
        if any(card.attempts and card.trusted() is None for card in cards):
            return False
        return True if all(card.attempts for card in cards) else None

    def read_electronics(self):
        online = self.electronics() if self.sources else None
        return invalid(bool) if online is None else online

    def read_pass_energy(self):
        value = self.sources["control"].trusted() if self.sources else None
        index = value.values.get("region_passenergy") if value else None
        if index is None or not 0 <= index < len(self.PASS_ENERGIES):
            return invalid(float)
        return (self.PASS_ENERGIES[index], value.wall, AttrQuality.ATTR_VALID)

    # ----------
    # Attributes
    # ----------

    electronics_online = attribute(
        dtype='bool', label="Electronics online", fget=read_electronics,
        doc="False when either HV card does not answer or is not trusted.")

    region_progress = attribute(
        dtype='double', label="Region progress", unit="%", format="%5.1f",
        fget=mirror("control", "region_progress", float))
    region_remaining_time = attribute(
        dtype='double', label="Region remaining time", unit="s",
        format="%8.0f", fget=mirror("control", "region_remaining_time", float))
    region_passenergy = attribute(
        dtype='int', label="Pass energy index", format="%d",
        fget=mirror("control", "region_passenergy", int),
        doc="Index into 1;2;5;10;20;50;100;200 eV.")
    region_passenergy_eV = attribute(
        dtype='double', label="Pass energy", unit="eV", format="%5.0f",
        fget=read_pass_energy,
        doc="region_passenergy looked up in the list, counting from 0.")
    region_lensmode = attribute(
        dtype='int', label="Lens mode", format="%d",
        fget=mirror("control", "region_lensmode", int))
    region_current_energy = attribute(
        dtype='double', label="Current energy", unit="eV", format="%8.2f",
        fget=mirror("control", "region_current_energy", float))
    mcp_voltage = attribute(
        dtype='double', label="MCP voltage", unit="V", format="%7.1f",
        fget=mirror("mcp", "voltage", float), doc="Nominal 1450 V.")
    phosphor_voltage = attribute(
        dtype='double', label="Phosphor voltage", unit="V", format="%7.1f",
        fget=mirror("phosphor", "voltage", float), doc="Nominal 3600 V.")

    control_state = attribute(
        dtype='str', label="Control State", fget=about("control", "state"))
    control_status = attribute(
        dtype='str', label="Control Status", fget=about("control", "status"))
    control_lastRead = attribute(
        dtype='str', label="Control last read", fget=about("control", "last"))
    control_lastReadAge = attribute(
        dtype='double', label="Control last read age", unit="s",
        format="%6.1f", fget=about("control", "age"))
    control_UpdateCount = attribute(
        dtype='int', label="Control UpdateCount", format="%d",
        fget=about("control", "count"))

    detector_state = attribute(
        dtype='str', label="Detector State", fget=about("detector", "state"))
    detector_status = attribute(
        dtype='str', label="Detector Status", fget=about("detector", "status"))
    detector_lastRead = attribute(
        dtype='str', label="Detector last read", fget=about("detector", "last"))
    detector_lastReadAge = attribute(
        dtype='double', label="Detector last read age", unit="s",
        format="%6.1f", fget=about("detector", "age"))
    detector_UpdateCount = attribute(
        dtype='int', label="Detector UpdateCount", format="%d",
        fget=about("detector", "count"))

    camera_state = attribute(
        dtype='str', label="Camera State", fget=about("camera", "state"))
    camera_status = attribute(
        dtype='str', label="Camera Status", fget=about("camera", "status"))
    camera_lastRead = attribute(
        dtype='str', label="Camera last read", fget=about("camera", "last"))
    camera_lastReadAge = attribute(
        dtype='double', label="Camera last read age", unit="s",
        format="%6.1f", fget=about("camera", "age"))
    camera_UpdateCount = attribute(
        dtype='int', label="Camera UpdateCount", format="%d",
        fget=about("camera", "count"))

    mcp_state = attribute(
        dtype='str', label="MCP HV State", fget=about("mcp", "state"))
    mcp_status = attribute(
        dtype='str', label="MCP HV Status", fget=about("mcp", "status"))
    mcp_lastRead = attribute(
        dtype='str', label="MCP HV last read", fget=about("mcp", "last"))
    mcp_lastReadAge = attribute(
        dtype='double', label="MCP HV last read age", unit="s",
        format="%6.1f", fget=about("mcp", "age"))
    mcp_UpdateCount = attribute(
        dtype='int', label="MCP HV UpdateCount", format="%d",
        fget=about("mcp", "count"))

    phosphor_state = attribute(
        dtype='str', label="Phosphor HV State", fget=about("phosphor", "state"))
    phosphor_status = attribute(
        dtype='str', label="Phosphor HV Status", fget=about("phosphor", "status"))
    phosphor_lastRead = attribute(
        dtype='str', label="Phosphor HV last read", fget=about("phosphor", "last"))
    phosphor_lastReadAge = attribute(
        dtype='double', label="Phosphor HV last read age", unit="s",
        format="%6.1f", fget=about("phosphor", "age"))
    phosphor_UpdateCount = attribute(
        dtype='int', label="Phosphor HV UpdateCount", format="%d",
        fget=about("phosphor", "count"))

PrevacEA15.WANTED = declared()


# ----------
# Run server
# ----------


def main(args=None, **kwargs):
    # pip install -e leaves an absolute path in argv[0], and PyTango 10 uses
    # argv[0] as the server name, which the database registers as the bare name.
    sys.argv[0] = os.path.basename(sys.argv[0])
    return run((PrevacXR40B, PrevacES40, PrevacEA15), args=args, **kwargs)


if __name__ == '__main__':
    main()
