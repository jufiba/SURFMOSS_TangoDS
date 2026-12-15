#!/usr/bin/env python3
"""Ask an MKS 972B, a Bronkhorst mass flow controller or a Leybold CENTER
ONE who it is.

The MKS and the Bronkhorst can both name themselves, and both carry a serial
number that is unique to the unit -- which is the only thing that tells two
identical ones apart once they are wired into a rack. `MKSGauge` and `MFC`
now refuse a port whose instrument cannot identify itself, and will refuse
one whose serial number is not the `ExpectedSerial` property, if that
property is set.

The CENTER ONE is the exception and the reason this says what it reads
rather than just printing a serial number: its mnemonic set contains no
per-unit serial number at all, as the whole mnemonic list of the sibling
TPG 261 / TPG 262 shows. The best it can do is the firmware part number
(PNR) and the gauge head (TID), which identify a model, not a unit; five
plausible serial-number mnemonics (SNR, SER, SNO, IDN, AYT) were tried
against the real gauge on 12-dic-2026 and all five came back NAK.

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
write a setpoint or move a valve. For the CENTER ONE it sends only
parameterless mnemonics, which in that protocol report rather than set; it
never appends a parameter, so it cannot change the unit, a setpoint or the
baud rate, and it stays away from ERR (reading the error word clears it) and
from RES, SAV, CAL and the test mnemonics altogether.

Usage:  python3 tools/identity_probe.py --kind mks972b    [--root PATH] PORT
        python3 tools/identity_probe.py --kind bronkhorst [--root PATH] PORT
        python3 tools/identity_probe.py --kind centerone  [--root PATH] PORT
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
    """Import MFC, MKSGauge and CenterOneGauge, stubbing pyserial if absent.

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
    for sub in ("MFC/MFC", "MKSGauge/MKSGauge", "CenterOneGauge/CenterOneGauge"):
        path = os.path.join(root, sub)
        if path not in sys.path:
            sys.path.insert(0, path)
    import MFC as mfc
    import MKSGauge as mks
    import CenterOneGauge as c1
    return mfc, mks, c1, stubbed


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


class Handshake(object):
    """A port that answers a two-step exchange: a control byte, then data.

    The CENTER ONE acknowledges a mnemonic first and hands over the data
    only when it is asked again with ENQ, so one canned reply is not enough
    to exercise `ask`. Replies are served in order and run out, which also
    covers the case of an acknowledgement with nothing behind it.
    """

    def __init__(self, *replies):
        self.replies = list(replies)
        self.written = b""

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.written += data

    def read_until(self, terminator):
        return self.replies.pop(0) if self.replies else b""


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
    # Captured from the transducer on sputtering on 15-dic-2026, through the
    # running server's own sendCommand. Note MD?: the real unit answers `972`,
    # while the manual's printed example and the label on the transducer both
    # say `972B`. The manual is right about the framing and wrong about the
    # one field a gate would have compared, which is why these are here.
    ("MD?", b"@253ACK972;FF", "972"),
    ("SN?", b"@253ACK1020131642;FF", "1020131642"),
    ("FV?", b"@253ACK1.22;FF", "1.22"),
    ("U?", b"@253ACKMBAR;FF", "MBAR"),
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

# These are not from a manual: no CENTER ONE manual exists in the repository.
# Every frame below was captured from leem/vacuum/gaugeEvap on pi-uleem on
# 12-dic-2026, with the device server stopped. The framing they show --
# mnemonic + CR, then ACK/NAK, then ENQ for the data -- is the framing the
# TPG 261 / TPG 262 Communication Protocol (BG 805 198 BE) prints for the
# Inficon-designed sibling, which is the document the unit codes come from.
CENTERONE_CASES = [
    # mnemonic, ACK frame, data frame, expected payload
    ("PNR", b"\x06\r\n", b"BG509763-D\r\n", "BG509763-D"),
    ("TID", b"\x06\r\n", b"ITR\r\n", "ITR"),
    ("UNI", b"\x06\r\n", b"0\r\n", "0"),
    ("PR1", b"\x06\r\n", b"0, 2.2000E+00\r\n", "0, 2.2000E+00"),
]
CENTERONE_BAD = [
    # A real NAK, captured: the gauge rejects AYT, SEN, PRX, SNR, SER, SNO
    # and IDN. Guessing an identification mnemonic from the protocol family
    # would have put AYT in init_device, and this gauge does not answer it.
    ("a refused mnemonic", (b"\x15\r\n",)),
    ("a silent controller", (b"",)),
    ("noise instead of ACK", (b"?\r\n", b"0\r\n")),
    ("ACK with no data behind it", (b"\x06\r\n", b"")),
]
# The mnemonic goes out terminated by a bare CR, and the data is fetched
# with ENQ: both bytes matter, so the self-test checks what was written.
CENTERONE_REQUEST = b"PNR\r\x05"


def self_test(root):
    mfc, mks, c1, stubbed = load_servers(root)
    bad = 0
    print("Parsers against the manuals' printed frames, and, where there is "
          "no manual,\nagainst frames captured from the real instrument")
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
    print("CENTER ONE -- the request frame")
    holder = Holder(Handshake(*CENTERONE_CASES[0][1:3]))
    c1.CenterOneGauge.ask(holder, "PNR")
    ok = holder.ser.written == CENTERONE_REQUEST
    bad += 0 if ok else 1
    print("  wrote    %r" % holder.ser.written)
    print("  expected %r   %s" % (CENTERONE_REQUEST, "ok" if ok else
                                  "DIFFERENT"))

    print("CENTER ONE -- frames captured from the real gauge")
    for mnemonic, control, data, want in CENTERONE_CASES:
        holder = Holder(Handshake(control, data))
        try:
            got = c1.CenterOneGauge.ask(holder, mnemonic)
        except Exception as exc:                                  # noqa: BLE001
            got, ok = "raised %s" % exc, False
        else:
            ok = got == want
        bad += 0 if ok else 1
        print("  %-4s -> %-20r %s" % (mnemonic, got, "ok" if ok else
                                      "WRONG, wanted %r" % want))

    print("CENTER ONE -- answers that must not pass")
    for name, replies in CENTERONE_BAD:
        holder = Holder(Handshake(*replies))
        try:
            got = c1.CenterOneGauge.ask(holder, "PNR")
        except c1.CenterOneError as exc:
            print("  %-27s CenterOneError: %s" % (name, str(exc)[:40]))
        else:
            bad += 1
            print("  %-27s ACCEPTED %r  <-- must have raised" % (name, got))

    print()
    print("FAILURES: %d" % bad if bad else "All parser checks passed.")
    return 1 if bad else 0


def probe_centerone(root, port, baud):
    import serial
    _, _, c1, _ = load_servers(root)
    try:
        ser = serial.Serial(port, baudrate=baud, bytesize=8, parity="N",
                            stopbits=1, timeout=1)
    except Exception as exc:                                      # noqa: BLE001
        print("Can't open %s: %s" % (port, exc))
        return 2
    holder = Holder(ser)
    # ERR is left out on purpose: the error word is cleared when it is read,
    # so a probe that asked for it would quietly consume the one piece of
    # evidence someone looking at the front panel is about to need.
    fields = [("PNR", "program number"), ("TID", "gauge head"),
              ("UNI", "pressure unit"), ("BAU", "baud rate code"),
              ("PR1", "pressure (control)")]
    values = {}
    for mnemonic, label in fields:
        try:
            values[mnemonic] = c1.CenterOneGauge.ask(holder, mnemonic)
            extra = ""
            if mnemonic == "UNI":
                extra = "  (%s)" % c1.UNIT_CODES.get(values[mnemonic],
                                                     "unknown code")
            print("  %-18s %s%s" % (label + ":", values[mnemonic], extra))
        except c1.CenterOneError as exc:
            print("  %-18s -- %s" % (label + ":", exc))
    ser.close()
    if "PNR" not in values:
        print("\nNothing identified itself as a CENTER ONE on %s." % port)
        return 1
    print("\nSet on the Tango device:")
    print("  ExpectedTransmitter = %s" % values.get("TID", "ITR"))
    print("  ExpectedProgram     = %s" % values["PNR"])
    if values.get("UNI") not in (None, "0"):
        print("\nThe gauge is NOT set to mbar, and Pressure is published as "
              "mbar: the device server will refuse to start until it is.")
    return 0


def probe_mks(root, port, baud):
    import serial
    mfc, mks, c1, _ = load_servers(root)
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
    print("  ExpectedModel  = %s" % values.get("MD?", "972"))
    print("  ExpectedSerial = %s" % values["SN?"])
    return 0


def probe_bronkhorst(root, port, baud):
    import serial
    mfc, mks, c1, _ = load_servers(root)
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
    parser.add_argument("--kind",
                        choices=("mks972b", "bronkhorst", "centerone"),
                        help="which instrument is on the port")
    parser.add_argument("--baud", type=int,
                        help="default: 115200 for the MKS, 38400 for the "
                             "Bronkhorst, 9600 for the CENTER ONE, matching "
                             "the registered devices")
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
    if args.kind == "centerone":
        return probe_centerone(args.root, args.port, args.baud or 9600)
    return probe_bronkhorst(args.root, args.port, args.baud or 38400)


if __name__ == "__main__":
    sys.exit(main())
