# CenterOneGauge

Pressure from a **Leybold CENTER ONE** single-channel measurement and control
unit, over RS-232. A thin reader: it asks for one number.

Runs on **pi-uleem.lab**, server `CenterOneGauge/1`, one device
`leem/vacuum/gaugeEvap`, on
`/dev/serial/by-path/platform-3f980000.usb-usb-0:1.1.3:1.0-port0` at
**9600** 8N1. `Pressure` is polled every 2 s.

## There is no manual for this gauge

Not in the wiki, not in `Manuales_surfmoss`, which is what the code has said
all along. The nearest document is the **TPG 261 / TPG 262 Communication
Protocol, BG 805 198 BE (0109)** — the Inficon-designed sibling of this
controller, sold by Pfeiffer. Its mnemonic set matches this gauge command
for command, and every code table quoted below is from it. Where this gauge
differs from that document it is said so explicitly.

Everything about this gauge in this file was either taken from that document
or **captured from the real unit on 12-dic-2026**, with the device server
stopped.

## The protocol

A two-step handshake. The mnemonic is acknowledged first; the data is handed
over only when asked again with ENQ:

```
PR1<CR>        ->   <ACK><CR><LF>          ACK = 0x06, NAK = 0x15
<ENQ>          ->   0, 2.2000E+00<CR><LF>  ENQ = 0x05
```

The first field of a pressure reply is the measurement status, and `0` is the
only value that means the number after it is a reading. `read_Pressure`
returns INVALID on anything else, and reports the code verbatim.

A mnemonic sent **with no parameter reports; the same mnemonic with a
parameter sets**. That is the whole safety story of this protocol: nothing in
this device server or in `tools/identity_probe.py` ever appends a parameter,
so neither can change a unit, a setpoint, a baud rate or a relay.

## Who is on the port

`init_device` used to open the port and say ON without asking what was on the
other end: anything that enumerated as a serial port was accepted, and the
first wrong pressure reading was the first sign.

It now asks three things, and FAULTs on silence, on a NAK, or on an answer it
does not expect:

| Mnemonic | This unit answers | Checked against |
|---|---|---|
| `PNR` | `BG509763-D` | `ExpectedProgram`, if set |
| `TID` | `ITR` | `ExpectedTransmitter` (default `ITR`) |
| `UNI` | `0` → mbar | **mbar, always** — see below |

`TID` is the gauge head. `ITR` is a Leybold Ionivac transmitter; the sibling
document lists `TPR`, `IKR9`, `IKR11`, `PKR`, `PBR`, `IMR`, `CMR`, `noSEn`
(no sensor) and `noid` for the same field, so a head swapped for another
kind, or unplugged, shows up here as a different string.

`PNR` is the firmware part number with its modification index — Leybold's
`BG 509763`, revision `D`.

### This gauge has no serial number

Not a missing feature of this device server: the protocol has none. The
sibling document's complete mnemonic list — 40 of them, from `ADC` to `WDT` —
contains nothing that returns a per-unit identifier. Five plausible guesses
were tried against the real gauge and **all five came back NAK**:

```
SNR  SER  SNO  IDN  AYT      ->  <NAK><CR><LF>
```

`AYT` ("are you there") deserves a note of its own: it is the standard
identification command of this protocol family, it is in the sibling
document's command list, and **this gauge rejects it**. Writing it into
`init_device` from the family convention, without asking the hardware, would
have faulted the device on every start.

So `ExpectedProgram` tells a CENTER ONE from another instrument, not one
CENTER ONE from another. If a second one is ever installed, the ports are the
only thing that tells them apart, and `tools/check_config.py` watching for
two devices claiming one port is the only guard there is. Left empty, any
program number is accepted and the server logs the one it found, as
`MotorApertura`'s `ExpectedIdentity` does.

### The unit is checked, not assumed

`Pressure` is published as mbar and the gauge sends a bare number: the unit
is a front-panel setting, invisible in the protocol. `UNI` reports it, and
the codes are `0` mbar/bar, `1` Torr, `2` Pascal.

This unit answers `0`, so the mbar label is now **verified rather than
assumed** — which is more than can be said for `LeyboldIG3`, where the unit
comes from DIP switches and nothing can read them.

A gauge set to anything but mbar is **refused, not converted**. Torr read as
mbar is a factor of 1.33 wrong in the harmless direction; Pascal is a factor
of 100 wrong in the dangerous one. Converting silently would make every
reading depend on a front-panel setting nobody can see from Tango; faulting
says what is wrong and where the knob is.

### Read the values with the server stopped

```
python3 tools/identity_probe.py --kind centerone /dev/serial/by-path/...
```

The port is exclusive, so the server has to be stopped first — through the
Starter, `DevStop("CenterOneGauge/1")`, so it is not relaunched underneath
the probe, and `DevStart` afterwards. The parsing is checked against the
captured frames by `tools/identity_probe.py --self-test`, which needs no
hardware.

### What this gauge accepts, and what it does not

Captured, so it does not have to be rediscovered:

```
accept:  PR1  TID  UNI  PNR  ERR  FSR  BAU  LOC  SPS  SP1  TAD
reject:  AYT  SEN  PRX  SNR  SER  SNO  IDN  TMP  DCB
```

`FSR` answers `17`, which is not in the sibling document's table (`0`–`9` for
linear gauges) — the tables differ here, and `FSR` is meaningless for a
logarithmic gauge anyway, whose range is recognised automatically. It is not
used. `BAU` answers `0`, which is 9600 and agrees with the port, but the
check is circular: at the wrong baud rate nothing would have answered at all.

**`ERR` is deliberately not read.** The sibling document is explicit: *"The
ERROR word is cancelled when read out."* A device server that polled it would
quietly consume the one piece of evidence that someone standing in front of
the gauge is about to need. `Reset` is the only command here that clears an
error, and it does so because that is what it is for.

## Interface

- Properties `SerialPort`, `ExpectedTransmitter` (default `ITR`),
  `ExpectedProgram` (default empty).
- Attribute `Pressure` (mbar, **verified** — see above).
- Commands `Reset` (clears an active error and returns to measurement mode),
  `sendCommand(str)` — raw, sends exactly what it is given, so this is the
  one way into this device server that *can* append a parameter and set
  something. Expert use only.

## Notes

- `init_device` is hardened: a missing port faults instead of crashing the
  server. Every path of `read_Pressure` sets the state and the status, in
  both directions, and returns **INVALID** rather than `0.0` when there is no
  reading — on a pressure gauge `0.0` reads as perfect vacuum, which is the
  most dangerous value this attribute can hand to an interlock.
- `read_Pressure` does not go through `ask()` on purpose: it has to set state
  and status on every path and return INVALID rather than raise.
- No reconnect thread.

Install: in `pyproject.toml`; needs `pyserial`.
