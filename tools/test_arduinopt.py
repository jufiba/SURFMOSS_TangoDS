#!/usr/bin/env python3
"""Tests for ArduinoPt against a pretend board. No hardware, no database.

The pretend board behaves as the real one did on 31-dic-2026: opening the port
resets it and what it is sent while it starts is lost; and a port whose USB
adapter went away raises for ever, even after the adapter is back.

Usage:  python3 tools/test_arduinopt.py [--root PATH]
Exit:   0 all passed, 1 failures, 2 could not run.
"""

import os
import sys
import types

DEFAULT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = 0


def check(what, got, want):
    global FAILS
    if got != want:
        FAILS += 1
        print("  FAIL %-50s got %r want %r" % (what, got, want))
    else:
        print("  ok   %-50s %r" % (what, got))


class Clock:
    """time, as the server uses it, without waiting."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    time = monotonic

    def sleep(self, seconds):
        self.now += seconds

    def strftime(self, fmt):
        return "now"


class Board:
    def __init__(self, clock, answer=b"28.71\r\n", boot=2.0):
        self.clock, self.answer, self.boot = clock, answer, boot
        self.plugged, self.opened, self.asked = True, 0, 0
        self.lose = 0       # how many more questions go unanswered

    def open(self, *args, **kwargs):
        if not self.plugged:
            raise OSError(2, "No such file or directory")
        self.opened += 1
        return Port(self, kwargs.get("timeout"))


class Port:
    def __init__(self, board, timeout):
        self.board, self.timeout = board, timeout
        self.ready = board.clock.now + board.boot
        self.dead, self.pending = False, b""

    def alive(self):
        if not self.board.plugged:
            self.dead = True
        if self.dead:
            raise OSError(5, "Input/output error")

    def reset_input_buffer(self):
        self.alive()
        self.pending = b""

    def write(self, data):
        self.alive()
        self.board.asked += 1
        if self.board.clock.now < self.ready:
            return
        if self.board.lose:
            self.board.lose -= 1
            return
        self.pending = self.board.answer if data == b"*PT\n" else b""

    def readline(self):
        self.alive()
        line, self.pending = self.pending, b""
        if not line.endswith(b"\n"):
            self.board.clock.sleep(self.timeout)
        return line

    def close(self):
        self.dead = True


def build(module, board):
    class Fake(module.ArduinoPt):
        SerialPort = "/dev/pretend"

        def __init__(self):
            pass

        def set_state(self, state):
            self.state_now = str(state)

        def set_status(self, status):
            self.status_now = status

        def error_stream(self, *args):
            pass

        debug_stream = error_stream

    module.time = board.clock
    module.serial = types.SimpleNamespace(Serial=board.open)
    module.Device = types.SimpleNamespace(init_device=lambda dev: None)
    dev = Fake()
    dev.init_device()
    return dev


def invalid(module, reading):
    return (isinstance(reading, tuple)
            and reading[2] == module.AttrQuality.ATTR_INVALID)


def main(argv):
    root = DEFAULT_ROOT
    if "--root" in argv:
        root = argv[argv.index("--root") + 1]
    sys.modules.setdefault("serial", types.ModuleType("serial"))
    sys.path.insert(0, os.path.join(root, "ArduinoPt"))
    try:
        import importlib
        module = importlib.import_module("ArduinoPt.ArduinoPt")
    except ImportError as exc:
        print("cannot import the server (%s); needs PyTango" % exc)
        return 2

    print("\na board that restarts when the port is opened")
    board = Board(Clock())
    dev = build(module, board)
    check("state after starting", dev.state_now, "ON")
    check("questions needed", board.asked, 1)
    check("temperature", dev.read_Temperature(), 28.71)

    print("\na board slower to start, or that misses a question")
    board = Board(Clock(), boot=6.0)
    check("slow", build(module, board).state_now, "ON")
    board = Board(Clock())
    board.lose = 2
    check("two questions lost", build(module, board).state_now, "ON")

    print("\na silent board: FAULT, INVALID, and back to ON by itself")
    board = Board(Clock())
    board.lose = 99
    dev = build(module, board)
    check("state", dev.state_now, "FAULT")
    check("tries", board.asked, 3)
    check("reading is INVALID", invalid(module, dev.read_Temperature()), True)
    board.lose = 0
    check("a good reading", dev.read_Temperature(), 28.71)
    check("state recovers", dev.state_now, "ON")

    print("\nanswers that are not a temperature")
    for answer in (b"Fault\r\n", b"garbage\r\n", b"\r\n", b"nan\r\n", b"2",
                   b"\xff\xfe\r\n"):
        board.answer = answer
        reading = dev.read_Temperature()
        check("%r INVALID" % answer, invalid(module, reading), True)
        check("%r state" % answer, dev.state_now, "FAULT")
    board.answer = b"Fault\r\n"
    dev.read_Temperature()
    check("Fault says it is the resistor", "Pt resistor" in dev.status_now, True)

    print("\nthe USB adapter goes away and comes back")
    board = Board(Clock())
    dev = build(module, board)
    board.plugged = False
    check("gone: INVALID", invalid(module, dev.read_Temperature()), True)
    check("gone: state", dev.state_now, "FAULT")
    check("still gone: INVALID", invalid(module, dev.read_Temperature()), True)
    board.plugged = True
    before = board.clock.now
    check("just back: INVALID", invalid(module, dev.read_Temperature()), True)
    check("just back: the client is not held", board.clock.now, before)
    board.clock.sleep(3.1)
    check("3 s later: reads", dev.read_Temperature(), 28.71)
    check("3 s later: state", dev.state_now, "ON")
    check("port opened twice in all", board.opened, 2)

    print("\nno port at start, then it appears")
    board = Board(Clock())
    board.plugged = False
    dev = build(module, board)
    check("state", dev.state_now, "FAULT")
    dev.delete_device()
    board.plugged = True
    dev.read_Temperature()
    board.clock.sleep(3.1)
    check("reads", dev.read_Temperature(), 28.71)
    dev.delete_device()
    check("closed", dev.ser, None)

    print("\n%s" % ("FAILURES: %d" % FAILS if FAILS else "all checks passed"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
