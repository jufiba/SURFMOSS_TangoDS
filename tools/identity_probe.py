#!/usr/bin/env python3
"""Ask an MKS 972B or a Bronkhorst mass flow controller who it is.

Both instruments can name themselves, and both carry a serial number that is
unique to the unit -- which is the only thing that tells two identical ones
apart once they are wired into a rack. `MKSGauge` and `MFC` now refuse a port
whose instrument cannot identify itself, and will refuse one whose serial
number is not the `ExpectedSerial` property, if that property is set.

This reads the values to set it to. It is the step between "the server accepts
any instrument on this port" and "the server accepts this instrument", and it
has to be run once per unit, on the machine the instrument is wired to, with
the device server stopped so the port is free.

It imports the parsers out of the device servers themselves rather than
restating the framing, so what is proved here is the code that will run in
production, not a second copy of it that can drift.

Read-only. For the MKS it sends only the MF?/MD?/SN?/DT?/FV? status queries,
which read nameplate fields; it sends no command with a `!`, so it cannot
change an address, a baud rate, a setpoint or a relay. For the Bronkhorst it
sends only FLOW-BUS command 04, "request parameter", against process 113,
which holds the nameplate strings; it sends no command 01 or 02, so it cannot
write a setpoint or move a valve.

Usage:  python3 tools/identity_probe.py --kind mks972b    [--root PATH] PORT
        python3 tools/identity_probe.py --kind bronkhorst [--root PATH] PORT
        python3 tools/identity_probe.py --self-test [--root PATH]

Exit:   0 the instrument identified itself (or the self-test passed)
        1 it did not answer, or answered something unusable
        2 the probe could not run at all
"""

import argparse
import os
import sys
import types


def load_servers(root):
    """Import MFC and MKSGauge, stubbing pyserial if it is not installed.

    The parsers do not touch pyserial; only the real probe path does. Stubbing
    it lets --self-test run anywhere, including a machine with no serial port
    and no pyserial, which is where this file is usually edited.
    """
    try:
        import serial  # noqa: F401
        stubbed = False
    except ImportError:
        fake = types.ModuleType("serial")

        class SerialException(Exception):
            pass

        fake.SerialException = SerialException
        fake.Serial = object
        fake.EIGHTBITS = 8
        fake.PARITY_NONE = "N"
        sys.modules["serial"] = fake
        stubbed = True
    for sub in ("MFC/MFC", "MKSGauge/MKSGauge"):
        path = os.path.join(root, sub)
        if path not in sys.path:
            sys.path.insert(0, path)
    import MFC as mfc
    import MKSGauge as mks
    return mfc, mks, stubbed


class Holder(object):
    """The `self` the parsers expect: something with a `.ser`."""

    def __init__(self, ser):
        self.ser = ser


class Replay(object):
    """A port that returns one canned reply, for the self-test."""

    def __init__(self, reply):
        self.reply = reply
        self.written = b""

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.written = data

    def readline(self):
        return self.reply

    def read_until(self, terminator):
        return self.reply


# Every frame below is copied from the instrument's own manual, so the
# self-test checks the parsers against the vendor's printed examples rather
# than against what this file happens to believe.
MKS_CASES = [
    # query, reply, expected payload        (Gauge_MKS_972B..., "Status Query Commands")
    ("MF?", b"@253ACKMKS;FF", "MKS"),
    ("MD?", b"@253ACK972B;FF", "972B"),
    ("DT?", b"@253ACKDUALMAG;FF", "DUALMAG"),
    ("SN?", b"@253ACK0925123456;FF", "0925123456"),
    ("FV?", b"@253ACK1.12;FF", "1.12"),
]
MKS_BAD = [
    ("a silent transducer", b""),
    ("a refused query", b"@253NAK160;FF"),
    ("noise on the line", b"xyz"),
]
BRONKHORST_CASES = [
    # process, param, reply, expected       (MassFlowController_Bronkhorst_917027...)
    (113, 3, b":1080027163004D31353231303633344100\r\n", "M15210634A"),
    (113, 6, b":0D80027166005553455254414700\r\n", "USERTAG"),
    (113, 2,
     b":1A0302716200462D32303143562D354B302D4141442D33332D5600\r\n",
     "F-201CV-5K0-AAD-33-V"),
]
BRONKHORST_BAD = [
    ("a silent instrument", b""),
    ("a refusal (status frame)", b":0480000007\r\n"),
    ("a reply that is not hex", b":zz\r\n"),
    ("a truncated frame", b":0180\r\n"),
]
# The manual prints this request for the serial number of node 0x80. If the
# builder ever stops producing it byte for byte, the framing has drifted.
BRONKHORST_REQUEST = b":0780047163716300\r\n"


def self_test(root):
    mfc, mks, stubbed = load_servers(root)
    bad = 0
    print("Parsers against the manuals' own printed frames")
    if stubbed:
        print("  (pyserial is not installed here; stubbed, the parsers do not use it)")
    print()

    print("MKS 972B -- good replies")
    for query, reply, want in MKS_CASES:
        holder = Holder(Replay(reply))
        try:
            got = mks.MKSGauge.ask(holder, query)
        except Exception as exc:                                  # noqa: BLE001
            got, ok = "raised %s" % exc, False
        else:
            ok = got == want
        bad += 0 if ok else 1
        print("  %-5s -> %-22r %s" % (query, got, "ok" if ok else
                                      "WRONG, wanted %r" % want))

    print("MKS 972B -- replies that must not pass")
    for name, reply in MKS_BAD:
        holder = Holder(Replay(reply))
        try:
            got = mks.MKSGauge.ask(holder, "MD?")
        except mks.MKSError as exc:
            print("  %-24s MKSError: %s" % (name, str(exc)[:46]))
        else:
            bad += 1
            print("  %-24s ACCEPTED %r  <-- must have raised" % (name, got))

    print()
    print("Bronkhorst -- the request frame")
    holder = Holder(Replay(BRONKHORST_CASES[0][2]))
    mfc.MFC.ask_string(holder, 113, 3)
    ok = holder.ser.written == BRONKHORST_REQUEST
    bad += 0 if ok else 1
    print("  built  %r" % holder.ser.written)
    print("  manual %r   %s" % (BRONKHORST_REQUEST, "ok" if ok else "DIFFERENT"))

    print("Bronkhorst -- good replies")
    for process, param, reply, want in BRONKHORST_CASES:
        holder = Holder(Replay(reply))
        try:
            got = mfc.MFC.ask_string(holder, process, param)
        except Exception as exc:                                  # noqa: BLE001
            got, ok = "raised %s" % exc, False
        else:
            ok = got == want
        bad += 0 if ok else 1
        print("  %d/%-2d -> %-24r %s" % (process, param, got, "ok" if ok else
                                         "WRONG, wanted %r" % want))

    print("Bronkhorst -- replies that must not pass")
    for name, reply in BRONKHORST_BAD:
        holder = Holder(Replay(reply))
        try:
            got = mfc.MFC.ask_string(holder, 113, 3)
        except mfc.MFCError as exc:
            print("  %-26s MFCError: %s" % (name, str(exc)[:44]))
        else:
            bad += 1
            print("  %-26s ACCEPTED %r  <-- must have raised" % (name, got))

    print()
    print("FAILURES: %d" % bad if bad else "All parser checks passed.")
    return 1 if bad else 0


def probe_mks(root, port, baud):
    import serial
    mfc, mks, _ = load_servers(root)
    try:
        ser = serial.Serial(port, baudrate=baud, bytesize=8, parity="N",
                            stopbits=1, timeout=0.5)
    except Exception as exc:                                      # noqa: BLE001
        print("Can't open %s: %s" % (port, exc))
        return 2
    holder = Holder(ser)
    fields = [("MF?", "manufacturer"), ("MD?", "model"),
              ("DT?", "device type"), ("SN?", "serial number"),
              ("FV?", "firmware")]
    values = {}
    for query, label in fields:
        try:
            values[query] = mks.MKSGauge.ask(holder, query)
            print("  %-14s %s" % (label + ":", values[query]))
        except mks.MKSError as exc:
            print("  %-14s -- %s" % (label + ":", exc))
    ser.close()
    if "SN?" not in values:
        print("\nNothing identified itself on %s." % port)
        return 1
    print("\nSet on the Tango device:")
    print("  ExpectedModel  = %s" % values.get("MD?", "972B"))
    print("  ExpectedSerial = %s" % values["SN?"])
    return 0


def probe_bronkhorst(root, port, baud):
    import serial
    mfc, mks, _ = load_servers(root)
    try:
        ser = serial.Serial(port, baudrate=baud, bytesize=8, parity="N",
                            stopbits=1, timeout=1)
    except Exception as exc:                                      # noqa: BLE001
        print("Can't open %s: %s" % (port, exc))
        return 2
    holder = Holder(ser)
    fields = [(mfc.PARAM_SERIAL, "serial number"),
              (mfc.PARAM_MODEL, "model"),
              (mfc.PARAM_USERTAG, "usertag"),
              (5, "firmware")]
    values = {}
    for param, label in fields:
        try:
            values[param] = mfc.MFC.ask_string(holder, mfc.PROC_IDENT, param)
            print("  %-14s %s" % (label + ":", values[param]))
        except mfc.MFCError as exc:
            print("  %-14s -- %s" % (label + ":", exc))
    ser.close()
    if mfc.PARAM_SERIAL not in values:
        print("\nNothing identified itself as a Bronkhorst on %s." % port)
        return 1
    print("\nSet on the Tango device:")
    print("  ExpectedSerial = %s" % values[mfc.PARAM_SERIAL])
    return 0


def main(argv=None):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("port", nargs="?",
                        help="serial port, ideally a /dev/serial/by-path name")
    parser.add_argument("--kind", choices=("mks972b", "bronkhorst"),
                        help="which instrument is on the port")
    parser.add_argument("--baud", type=int,
                        help="default: 115200 for the MKS, 38400 for the "
                             "Bronkhorst, matching the registered devices")
    parser.add_argument("--root", default=here,
                        help="repository root (default: this file's)")
    parser.add_argument("--self-test", action="store_true",
                        help="check the parsers against the manuals' frames "
                             "and exit; touches no hardware")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test(args.root)
    if not args.port or not args.kind:
        parser.error("a port and --kind are needed (or --self-test)")
    print("Probing %s on %s" % (args.kind, args.port))
    if args.kind == "mks972b":
        return probe_mks(args.root, args.port, args.baud or 115200)
    return probe_bronkhorst(args.root, args.port, args.baud or 38400)


if __name__ == "__main__":
    sys.exit(main())
