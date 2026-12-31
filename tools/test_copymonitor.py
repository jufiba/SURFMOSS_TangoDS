#!/usr/bin/env python3
"""Regression tests for CopyMonitor: what counts as a copy that stopped.

The cases that matter are the ones that could go quietly wrong:

  an unmounted share must not read as "never copied", nor a computer that is
  merely switched off as an alarm;

  one lost connection must not count as "off", because that restarts the
  MaxAgeHours count and a lossy network would silence the alarm for good;

  a read stuck on a dead mount must surface as FAULT, not as the last good
  state shown for ever.

No network, no database and no live device: the status directory is a
temporary one and the connection test is replaced.

Usage:  python3 tools/test_copymonitor.py [--root PATH]
Exit:   0 all passed, 1 failures, 2 could not run.
"""

import os
import sys
import tempfile
import time

DEFAULT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAILS = 0


def check(what, got, want):
    global FAILS
    if got != want:
        FAILS += 1
        print("  FAIL %-48s got %r want %r" % (what, got, want))
    else:
        print("  ok   %-48s %r" % (what, got))


def main(argv):
    args = argv[1:]
    repo = DEFAULT_ROOT
    if "--root" in args:
        i = args.index("--root")
        repo = args[i + 1]
        del args[i:i + 2]

    sys.path.insert(0, os.path.join(repo, "CopyMonitor"))
    try:
        import tango
        import CopyMonitor
        # The package exports the class under the name of its own submodule.
        module = sys.modules["CopyMonitor.CopyMonitor"]
    except ImportError as exc:
        print("cannot run: %s" % exc)
        return 2

    S = tango.DevState
    answering = [True]
    module.host_answers = lambda host, port: answering[0]

    tmp = tempfile.TemporaryDirectory()
    status = os.path.join(tmp.name, "vsm")

    def copied(hours_ago, text="copiados=0\nultimo_dato=2026-12-31 14:22 a.dat\n"):
        with open(status, "w", encoding="utf-8") as stream:
            stream.write(text)
        stamp = time.time() - hours_ago * 3600.0
        os.utime(status, (stamp, stamp))

    def watcher(directory=tmp.name):
        return module.Watcher(directory, "vsm", "vsm.lab", 22, 60.0)

    def state(w, later=0.0):
        return module.judge(w.result, w.stalled(), 3.0,
                            time.time() + later * 3600.0)[0]

    print("\nbefore the first check")
    w = watcher()
    check("INIT", state(w), S.INIT)

    print("\na computer that has never copied")
    w.check()
    check("just seen on: gets its time", state(w), S.ON)
    check("still nothing 3.1 h later", state(w, 3.1), S.ALARM)

    print("\na computer that copies")
    copied(0.5)
    w.check()
    check("copied half an hour ago", state(w), S.ON)
    check("copied 3.1 h ago, on all along", state(w, 3.1), S.ALARM)

    print("\nswitched off, and on again after a week")
    copied(24 * 7)
    answering[0] = False
    w = watcher()
    w.check()
    check("off is not an alarm", state(w), S.OFF)
    check("not even much later", state(w, 100), S.OFF)
    answering[0] = True
    w.check()
    check("on again: gets its time", state(w), S.ON)
    check("and no longer than that", state(w, 3.1), S.ALARM)

    print("\na lossy network does not restart the count")
    w.result = dict(w.result, since=time.time() - 4 * 3600.0)
    answering[0] = False
    w.check()
    w.check()
    check("two misses: still on, still ALARM", state(w), S.ALARM)
    answering[0] = True
    w.check()
    check("answers again: count kept", state(w), S.ALARM)
    answering[0] = False
    for _ in range(module.OFF_AFTER):
        w.check()
    check("%d misses in a row: off" % module.OFF_AFTER, state(w), S.OFF)
    answering[0] = True

    print("\nhematite cannot be read")
    w = watcher(os.path.join(tmp.name, "not-mounted", ".copias"))
    w.check()
    check("missing directory is FAULT, not never copied", state(w), S.FAULT)
    w = watcher()
    w.check()
    w.checked -= 3 * 60 + 31
    check("a stuck read is FAULT", state(w), S.FAULT)

    print("\nclocks")
    copied(-0.05)
    w.check()
    check("3 minutes ahead is tolerated", state(w), S.ON)
    copied(-5)
    w.check()
    check("5 hours ahead is FAULT", state(w), S.FAULT)

    print("\nwhat the status file may contain")
    copied(0, "copiados=1\nultimo_dato=2027-01-04 10:00 Ana/x=2 ñ.dat\n")
    check("= inside the name", module.read_status(tmp.name, "vsm")[1],
          {"copiados": "1", "ultimo_dato": "2027-01-04 10:00 Ana/x=2 ñ.dat"})
    copied(0, "")
    check("empty", module.read_status(tmp.name, "vsm")[1], {})
    check("name outside latin-1",
          module.CopyMonitor._latin1("5 µm ñ → β.dat"), "5 µm ñ ? ?.dat")

    print("\n%s" % ("FAILURES: %d" % FAILS if FAILS else "all checks passed"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
