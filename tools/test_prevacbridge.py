#!/usr/bin/env python3
"""Tests for PrevacBridge against a simulated Prevac. Never contacts xps.lab.

Two halves:

  the source   PrevacBridge.py is parsed, and the only method that reaches a
               Prevac device must be read_attributes(). No image or spectrum
               may be on the list of what it asks for
  the servers  the real bridge, in its own process, reading two simulated
               Prevac servers that can be switched off, blocked, put in any
               State and given any value. They write down every command and
               every write they receive; at the end that must be nothing

Everything is started from -file= databases on localhost.

Usage:  python3 tools/test_prevacbridge.py [--root PATH]
Exit:   0 all passed, 1 failures, 2 could not run.
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import time

DEFAULT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import tango
except ImportError:
    print("PyTango is not importable here; run this on a Pi or on wolframite")
    sys.exit(2)

PORTS = {"bridge": 10131, "main": 10132, "hv": 10133}
HV = ("EA15/rudi_hv/8", "EA15/rudi_hv/9")
FORBIDDEN = ("camera", "spectrum", "rawimage", "detectorimage",
             "rawmultiimage", "rawscanimage", "slicedcorrection")
FAST = {"PollPeriod": "0.3", "ProxyTimeout": "500", "StaleTime": "2",
        "RetryMin": "0.5", "RetryMax": "3"}
FAILS = 0


def check(what, got, want=True):
    global FAILS
    ok = got == want
    FAILS += 0 if ok else 1
    print("  %s %s%s" % ("ok  " if ok else "FAIL", what,
                         "" if ok else ": got %r, wanted %r" % (got, want)))


# --- the simulated Prevac, run as `test_prevacbridge.py --simulate ...` -----

def simulate(which, dbfile, control, log, repo):
    from tango import AttrWriteType, DevState
    from tango.server import Device, attribute, command, run
    sys.path.insert(0, os.path.join(repo, "PrevacBridge"))
    from PrevacBridge import PrevacBridge as bridge

    def note(text):
        with open(log, "a") as handle:
            handle.write(text + "\n")

    def told(dev):
        with open(control) as handle:
            return json.load(handle).get(dev.get_name().lower(), {})

    class SimBase(Device):
        def dev_state(self):
            now = told(self)
            if now.get("block"):
                note("request %.3f %s" % (time.time(), self.get_name()))
                time.sleep(now["block"])
            return DevState.names[now.get("state", "ON")]

        def dev_status(self):
            return told(self).get("status", "simulated")

        @command
        def RemoteRelease(self):
            note("COMMAND %s" % self.get_name())

    def simclass(name, wanted):
        def pair(attr, kind):
            def read(self):
                return kind(told(self).get(attr, kind()))

            def write(self, value):
                note("WRITE %s/%s" % (self.get_name(), attr))
            return attribute(dtype=kind, access=AttrWriteType.READ_WRITE,
                             fget=read, fset=write)
        return type(SimBase)(name, (SimBase,),
                             dict((a, pair(a, k)) for a, k in wanted.items()))

    classes, lines = [], []
    n = 0
    for klass in (bridge.PrevacXR40B, bridge.PrevacES40, bridge.PrevacEA15):
        for key, device in klass.SOURCES.items():
            if (device in HV) != (which == "hv"):
                continue
            n += 1
            name = "Sim%d" % n
            classes.append(simclass(name, klass.WANTED.get(key, {})))
            lines.append('sim%s/t/DEVICE/%s: "%s"\n' % (which, name, device))
    with open(dbfile, "w") as handle:
        handle.writelines(lines)
    sys.argv = ["sim" + which, "t", "-file=" + dbfile,
                "-ORBendPoint", "giop:tcp::%d" % PORTS[which]]
    run(classes)


BRIDGE = """
import sys
sys.path.insert(0, %(path)r)
import tango
from PrevacBridge import PrevacBridge as bridge
def open_source(database, device, timeout_ms):
    port, server = (%(hv)d, "analyzer_manager/1") if "rudi_hv" in device \\
        else (%(main)d, "server of " + device)
    p = tango.DeviceProxy("tango://localhost:%%d/%%s#dbase=no" %% (port, device))
    p.set_timeout_millis(timeout_ms)
    return p, server
bridge.open_source = open_source
sys.argv = ["PrevacBridge", "t", "-file=%(db)s",
            "-ORBendPoint", "giop:tcp::%(port)d"]
bridge.main()
"""

DEVICES = (("PrevacXR40B", "lhs10/prevac/xr40b"),
           ("PrevacES40", "lhs10/prevac/es40"),
           ("PrevacEA15", "lhs10/prevac/ea15"))


class Bench(object):
    def __init__(self, repo):
        self.repo = repo
        self.dir = tempfile.mkdtemp(prefix="prevacbridge-")
        self.control = os.path.join(self.dir, "control.json")
        self.log = os.path.join(self.dir, "log")
        open(self.log, "w").close()
        self.now = {}
        self.tell()
        self.procs = {}

    def tell(self, device=None, **what):
        if device:
            self.now.setdefault(device.lower(), {}).update(what)
        with open(self.control + ".new", "w") as handle:
            json.dump(self.now, handle)
        os.rename(self.control + ".new", self.control)

    def start(self, name, args):
        err = open(os.path.join(self.dir, name + ".err"), "a")
        self.procs[name] = subprocess.Popen(
            [sys.executable] + args, stdout=err, stderr=err)

    def simulator(self, which):
        self.start(which, [os.path.abspath(__file__), "--simulate", which,
                           os.path.join(self.dir, which + ".db"),
                           self.control, self.log, self.repo])

    def bridge(self, **props):
        db = os.path.join(self.dir, "bridge.db")
        with open(db, "w") as handle:
            for klass, name in DEVICES:
                handle.write('PrevacBridge/t/DEVICE/%s: "%s"\n' % (klass, name))
            for klass, name in DEVICES:
                for key, value in dict(FAST, **props).items():
                    handle.write('%s->%s: "%s"\n' % (name, key, value))
            handle.write(
                'lhs10/prevac/xr40b/coolingWaterFlow->min_alarm: "2.0"\n')
        self.start("bridge", ["-c", BRIDGE % {
            "path": os.path.join(self.repo, "PrevacBridge"), "db": db,
            "hv": PORTS["hv"], "main": PORTS["main"],
            "port": PORTS["bridge"]}])
        out = []
        for _, name in DEVICES:
            url = "tango://localhost:%d/%s#dbase=no" % (PORTS["bridge"], name)
            for _ in range(60):
                try:
                    dev = tango.DeviceProxy(url)
                    dev.ping()
                    break
                except Exception:
                    time.sleep(0.25)
            else:
                with open(os.path.join(self.dir, "bridge.err")) as handle:
                    raise RuntimeError("the bridge never answered:\n"
                                       + handle.read()[-2000:])
            out.append(dev)
        return out

    def stop(self, name):
        proc = self.procs.pop(name, None)
        if proc:
            proc.kill()
            proc.wait()


def until(test, limit=10.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.1)
    return False


def quality(dev, attr):
    return str(dev.read_attribute(attr).quality)


def the_source(repo, bridge):
    print("\nthe source only ever reads")
    path = os.path.join(repo, "PrevacBridge", "PrevacBridge", "PrevacBridge.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            owner = node.value
            if ((isinstance(owner, ast.Name) and owner.id == "proxy")
                    or (isinstance(owner, ast.Attribute)
                        and owner.attr == "proxy")):
                used.add(node.attr)
    check("methods used on a proxy", sorted(used),
          ["read_attributes", "set_timeout_millis"])
    words = set(n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute))
    words |= set(n.id for n in ast.walk(tree) if isinstance(n, ast.Name))
    check("no writing, commanding or subscribing anywhere",
          sorted(w for w in words if w.startswith(
              ("write", "command", "subscribe", "put_", "AttrWriteType"))), [])
    asked = [a for k in (bridge.PrevacXR40B, bridge.PrevacES40,
                         bridge.PrevacEA15)
             for w in k.WANTED.values() for a in w]
    check("nothing asked for is an image or a spectrum",
          [a for a in asked if a.lower().startswith(FORBIDDEN)], [])
    check("every class has its list",
          [sum(map(len, k.WANTED.values())) for k in
           (bridge.PrevacXR40B, bridge.PrevacES40, bridge.PrevacEA15)],
          [18, 19, 7])


def the_messages(bridge):
    print("\nwhat a failure is called")

    def failure(*reasons):
        errors = []
        for reason in reasons:
            error = tango.DevError()
            error.reason, error.desc, error.origin = reason, "low level", ""
            errors.append(error)
        return bridge.explain(tango.DevFailed(*errors))
    check("database", "database does not answer" in failure(
        "API_CorbaException", "API_CantConnectToDatabase"))
    check("server not started", "server does not" in failure(
        "API_CantConnectToDevice", "API_AttributeFailed"))
    check("anything else is left as it comes",
          failure("API_DeviceNotExported"), "low level")


def the_servers(bench):
    DS = tango.DevState
    xray, gun, ana = "synthesium/xrays/xr40b", \
        "synthesium/electronsources/es40", "EA15/instrument/analyzercontrol"

    print("\nstarted with the Prevac PC off")
    x, e, a = bench.bridge()
    check("answers, UNKNOWN", until(lambda: "Source offline" in x.status()
                                    and x.state() == DS.UNKNOWN))
    check("flow INVALID", quality(x, "coolingWaterFlow"), "ATTR_INVALID")
    check("sourceState says so", x.sourceState, "OFFLINE")
    check("never read: lastRead INVALID", quality(x, "lastRead"), "ATTR_INVALID")
    check("electronics reported off", until(lambda: a.electronics_online is False))

    print("\nPC on, hardware off: UNKNOWN with ATTR_VALID zeros")
    bench.tell(xray, state="UNKNOWN", status="No conncetion with device.",
               operate=2, interlock=1)
    bench.simulator("main")
    bench.simulator("hv")
    check("it is read by itself, without an Init",
          until(lambda: x.sourceState == "UNKNOWN", 15))
    check("bridge State", x.state(), DS.UNKNOWN)
    check("zero flow is not published as valid",
          quality(x, "coolingWaterFlow"), "ATTR_INVALID")
    check("nor operate", quality(x, "operate"), "ATTR_INVALID")
    check("the reading itself is dated", quality(x, "lastRead"), "ATTR_VALID")

    print("\noperate outside its labels, even with a State that looks fine")
    bench.tell(xray, state="ON")
    check("sourceState ON", until(lambda: x.sourceState == "ON"))
    check("still not trusted", (x.state(), quality(x, "coolingWaterFlow")),
          (DS.UNKNOWN, "ATTR_INVALID"))

    print("\nstandby with no water: no alarm")
    bench.tell(xray, operate=0, coolingWaterFlow=0.0, firstAnodeName="Al")
    check("STANDBY", until(lambda: x.state() == DS.STANDBY))
    check("flow readable", (x.coolingWaterFlow, x.firstAnodeName), (0.0, "Al"))

    print("\noperating")
    bench.tell(xray, operate=1, coolingWaterFlow=2.5, emissionVoltage=12000.0)
    check("ON", until(lambda: x.state() == DS.ON))
    check("values", (x.coolingWaterFlow, x.emissionVoltage), (2.5, 12000.0))
    bench.tell(xray, coolingWaterFlow=1.5)
    check("flow below min_alarm gives ALARM",
          until(lambda: x.state() == DS.ALARM))
    check("Status alone names it, with its limit",
          "coolingWaterFlow = 1.5, min_alarm is 2" in x.status())
    # Asking for Status and the limited attribute in one request once hung the
    # device; see past_limits().
    try:
        x.read_attributes(["Status", "coolingWaterFlow", "State"])
        x.read_attributes(["coolingWaterFlow", "Status"])
        check("Status and flow in one request do not hang it", True)
    except tango.DevFailed as exc:
        check("Status and flow in one request do not hang it", str(exc))
    check("attribute quality", quality(x, "coolingWaterFlow"), "ATTR_ALARM")
    bench.tell(xray, coolingWaterFlow=2.5)
    check("and it recovers by itself", until(lambda: x.state() == DS.ON))
    bench.tell(xray, state="FAULT", status="arc", errors="E12")
    check("source FAULT gives FAULT", until(lambda: x.state() == DS.FAULT))
    check("with its errors in the status", "E12" in x.status())
    bench.tell(xray, state="ON")

    check("ON again", until(lambda: x.state() == DS.ON))

    # StaleTime is 2 s here
    print("\nthe source goes into ALARM")
    for after in (2, 0):
        bench.tell(xray, state="ALARM", status="No Water interlock.",
                   operate=after)
        check("operating, then operate = %d: ALARM" % after,
              until(lambda: x.sourceState == "ALARM")
              and x.state() == DS.ALARM)
        check("Status says why", "while operating" in x.status()
              and "No Water interlock" in x.status())
        time.sleep(3)
        check("held while it lasts", x.state(), DS.ALARM)
        bench.tell(xray, state="ON", operate=1)
        check("cleared when the source recovers",
              until(lambda: x.state() == DS.ON))
    bench.tell(xray, operate=2)
    check("operate changes first", until(lambda: x.state() == DS.UNKNOWN))
    bench.tell(xray, state="ALARM")
    check("and the ALARM just after still counts",
          until(lambda: x.state() == DS.ALARM))
    bench.tell(xray, state="ON", operate=0)
    check("switched off normally", until(lambda: x.state() == DS.STANDBY))
    time.sleep(3)
    for after, state in ((0, DS.STANDBY), (2, DS.UNKNOWN)):
        bench.tell(xray, state="ALARM", operate=after)
        until(lambda: x.sourceState == "ALARM" and x.state() == state)
        time.sleep(1)
        check("not operating, operate = %d: no alarm" % after,
              x.state(), state)
        check("but Status says it", "ALARM: No Water interlock" in x.status())

    print("\nthe cooling box is lost")
    lost = "No communication with CoolingBox module."
    bench.tell(xray, state="ON", operate=0, errors=lost, coolingWaterFlow=0.0)
    check("standby: no alarm", until(lambda: "water unknown" in x.status())
          and x.state() == DS.STANDBY)
    check("its zeros are not published", quality(x, "coolingWaterFlow"),
          "ATTR_INVALID")
    check("the rest is", quality(x, "emissionVoltage"), "ATTR_VALID")
    bench.tell(xray, operate=1)
    check("operating: ALARM", until(lambda: x.state() == DS.ALARM))
    x.read_attributes(["Status", "coolingWaterFlow", "State"])
    check("and it stays, read after read",
          [x.state() for _ in range(5)], [DS.ALARM] * 5)
    bench.tell(xray, errors="", coolingWaterFlow=2.5)
    check("box back: ON", until(lambda: x.state() == DS.ON))

    print("\nelectron gun")
    bench.tell(gun, operate=1, interlock=True, actualEnergyVoltage=3000.0)
    check("ON", until(lambda: e.state() == DS.ON))
    check("values", (e.interlock, e.actualEnergyVoltage), (True, 3000.0))

    print("\nanalyser")
    bench.tell(ana, region_passenergy=5)
    bench.tell(HV[0], voltage=1450.0)
    bench.tell(HV[1], voltage=3600.0)
    check("pass energy looked up",
          until(lambda: a.region_passenergy_eV == 50.0))
    check("both cards", until(lambda: a.mcp_voltage == 1450.0
                              and a.phosphor_voltage == 3600.0, 15))
    check("electronics online", a.electronics_online, True)
    bench.tell(ana, region_passenergy=9)
    check("an index off the list is INVALID", until(
        lambda: quality(a, "region_passenergy_eV") == "ATTR_INVALID"))

    print("\nthe HV cards block: nobody else notices")
    for card in HV:
        bench.tell(card, block=2.0)
    check("electronics offline", until(lambda: a.electronics_online is False))
    # The second card is not asked while the first keeps the server busy, so
    # it goes INVALID by age, not by a timeout of its own.
    check("both voltages INVALID", until(
        lambda: quality(a, "mcp_voltage") == "ATTR_INVALID"
        and quality(a, "phosphor_voltage") == "ATTR_INVALID", 4))
    check("analyser still ON", a.state(), DS.ON)
    before, t0, worst = x.UpdateCount, time.monotonic(), 0.0
    names = list(x.get_attribute_list())
    others = list(a.get_attribute_list())
    while time.monotonic() - t0 < 7.0:
        t = time.monotonic()
        x.read_attributes(names)
        a.read_attributes(others)
        worst = max(worst, time.monotonic() - t)
        time.sleep(0.05)
    rate = (x.UpdateCount - before) / (time.monotonic() - t0)
    check("the X-ray source is still read at its rate (%.1f/s)" % rate,
          rate > 2.0)
    check("slowest full read by a client, %.0f ms" % (worst * 1e3), worst < 0.3)
    with open(bench.log) as handle:
        times = [float(line.split()[1]) for line in handle
                 if line.startswith("request")]
    gaps = [b - a_ for a_, b in zip(times, times[1:])]
    check("both cards together asked once per backoff (gaps %s)"
          % ", ".join("%.1f" % g for g in gaps),
          bool(gaps) and min(gaps) > 2.4)
    for card in HV:
        bench.tell(card, block=0)
    check("and they come back", until(lambda: a.electronics_online, 15))

    print("\na source that hangs without failing goes stale")
    # Frozen, not dead: the connection stays open and nothing answers.
    os.kill(bench.procs["main"].pid, 19)
    check("UNKNOWN", until(lambda: x.state() == DS.UNKNOWN, 5))
    check("old values not offered as current",
          quality(x, "coolingWaterFlow"), "ATTR_INVALID")
    check("lastRead is kept", quality(x, "lastRead"), "ATTR_VALID")
    os.kill(bench.procs["main"].pid, 18)
    check("and comes back", until(lambda: x.state() == DS.ON, 15))

    print("\nPrevac switched off, then on again")
    bench.stop("main")
    check("UNKNOWN", until(lambda: x.state() == DS.UNKNOWN))
    bench.simulator("main")
    check("back without help", until(lambda: x.state() == DS.ON, 20))

    print("\nInit")
    t = time.monotonic()
    x.Init()
    check("quick", time.monotonic() - t < 1.5)
    check("and reading again", until(lambda: x.state() == DS.ON))

    print("\nwhat the bridge offers")
    for dev, (_, name) in zip((x, e, a), DEVICES):
        check("%s: nothing writable" % name,
              [i.name for i in dev.attribute_list_query()
               if i.writable != tango.AttrWriteType.READ], [])
        check("%s: only the commands every device has" % name,
              sorted(c.cmd_name for c in dev.command_list_query()),
              ["Init", "State", "Status"])

    print("\nwhat reached the simulated Prevac")
    with open(bench.log) as handle:
        check("no command and no write",
              [line for line in handle if not line.startswith("request")], [])

    print("\nbad configuration")
    bench.stop("bridge")
    x, e, a = bench.bridge(SourceDatabase="xps.lab")
    check("FAULT, still answering", x.state(), DS.FAULT)
    check("says which property", "SourceDatabase" in x.status())
    check("attributes INVALID, no exception",
          (quality(x, "coolingWaterFlow"), quality(a, "electronics_online"),
           quality(a, "region_passenergy_eV")), ("ATTR_INVALID",) * 3)


def main(argv):
    if argv[1:2] == ["--simulate"]:
        simulate(*argv[2:])
        return 0
    repo = DEFAULT_ROOT
    if "--root" in argv:
        repo = argv[argv.index("--root") + 1]
    sys.path.insert(0, os.path.join(repo, "PrevacBridge"))
    from PrevacBridge import PrevacBridge as bridge
    the_source(repo, bridge)
    the_messages(bridge)
    bench = Bench(repo)
    try:
        the_servers(bench)
    finally:
        for name in list(bench.procs):
            bench.stop(name)
    print("\n%s" % ("FAILURES: %d" % FAILS if FAILS else "all checks passed"))
    if FAILS:
        print("logs in %s" % bench.dir)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
