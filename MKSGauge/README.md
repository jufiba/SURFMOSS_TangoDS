# MKSGauge

Pressure from an **MKS PDR900 series** display/controller with a **972B**
dual Pirani / cold-cathode transducer, over RS-232. A very thin reader — it
asks for one number.

Manuals on the wiki: `Gauge_MKS-PDR900-vacuum-gauge-controller-manual.pdf`,
`Gauge_MKS_972B_Dual_Pirani_ColdCathode.pdf`.

Runs on **sputtering.lab**, server `MKSGauge/1`, device
`sputtering/vacuum/gauge`. `Speed = 115200`.

## The protocol

MKS ASCII, `;FF`-terminated:

```
@254PR4?;FF          ->   @253ACK<8-char float>;FF
```

`254` is the broadcast address, the transducer answers as `253`. `PR4` is the
combined pressure reading; `read_Pressure` returns `float(reply[7:15])`.

## Who is on the port

`init_device` used to open the port and say ON without asking what was on the
other end: anything that enumerated as a serial port was accepted, and the
first wrong pressure reading was the first sign.

It now asks, with the manual's own status queries, and FAULTs on silence, on a
NAK, or on a model that is not `ExpectedModel`:

| Query | This transducer answers | |
|---|---|---|
| `MF?` | `MKS` | manufacturer |
| `MD?` | `972` | model — checked against `ExpectedModel` |
| `SN?` | `1020131642` | serial number, unique to the unit |
| `DT?` | `DUALMAG` | device type: Pirani + cold cathode |
| `FV?` | `1.22` | firmware |
| `U?` | `MBAR` | pressure unit — see below |

Read from the real transducer on 15-dic-2026, with the server running,
through its own `sendCommand` (every query above is a read; none of them can
set anything), and confirmed afterwards with
`tools/identity_probe.py --kind mks972b`.

### The model is `972`, not `972B`

The transducer's label says 972B, the manual is called 972B, and the manual's
own example reply to `MD?` prints `972B`. The transducer answers **`972`**.
`ExpectedModel` therefore defaults to `972`: the value from the manual would
have faulted the only transducer in the lab on every start, which is the same
trap `AYT` set on the CENTER ONE and the reason neither default was trusted
without asking the hardware.

`ask()` parses the address out of the reply rather than comparing it against
the 254 the query was broadcast to, so it keeps working if the transducer is
ever readdressed.

Set **`ExpectedSerial`** and a swapped cable FAULTs instead of reading the
wrong chamber. Left empty, any 972B is accepted and the server only logs a
warning naming the serial number it found — as `MotorApertura`'s
`ExpectedIdentity` does.

Read the value:

```
python3 tools/identity_probe.py --kind mks972b /dev/serial/by-path/...
```

The port does not have to be free: nothing on this device is polled, so the
server only touches the line when a client reads `Pressure`, and the probe was
run on 15-dic-2026 alongside the running server without disturbing it.

The parsing is checked by `tools/identity_probe.py --self-test`, which needs no
hardware, against the manual's printed replies **and** against the frames
captured from this transducer — including the `972` the manual does not print.

## Interface

- Properties `SerialPort` (**mandatory**), `Speed` (**mandatory** — 115200
  here; the 972B ships at 9600, so check what it is set to),
  `ExpectedModel` (default `972`), `ExpectedSerial` (set to `1020131642` on
  `sputtering/vacuum/gauge` on 15-dic-2026).
- Attribute `Pressure` (mbar).
- Command `sendCommand(str)` — appends `;FF`, returns the raw reply.

## Notes

- `init_device` is hardened (a missing port faults instead of crashing the
  server). `read_Pressure` returns **INVALID** on a non-ACK, empty or
  unparseable reply, rather than a plausible number — `0.0` on a pressure
  gauge reads as perfect vacuum.
- No reconnect thread.
- Pressure is published as mbar and the reply carries no unit. The
  transducer's setting is readable — `U?` answers **`MBAR`** here, read on
  15-dic-2026 — but `init_device` does **not** check it yet, unlike
  `CenterOneGauge`, which refuses to start on anything but mbar. Torr read as
  mbar is 1.33× wrong, Pascal 100× wrong in the dangerous direction.

Install: in `pyproject.toml`; needs `pyserial`.
