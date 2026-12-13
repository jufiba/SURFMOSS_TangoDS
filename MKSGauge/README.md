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

| Query | Reply | |
|---|---|---|
| `MF?` | `MKS` | manufacturer |
| `MD?` | `972B` | model — checked against `ExpectedModel` |
| `SN?` | e.g. `0925123456` | serial number, unique to the unit |
| `DT?` | `DUALMAG` | device type |
| `FV?` | `1.12` | firmware |

`ask()` parses the address out of the reply rather than comparing it against
the 254 the query was broadcast to, so it keeps working if the transducer is
ever readdressed.

Set **`ExpectedSerial`** and a swapped cable FAULTs instead of reading the
wrong chamber. Left empty, any 972B is accepted and the server only logs a
warning naming the serial number it found — as `MotorApertura`'s
`ExpectedIdentity` does.

Read the value with the server stopped:

```
python3 tools/identity_probe.py --kind mks972b /dev/serial/by-path/...
```

The parsing is checked against the manual's printed replies by
`tools/identity_probe.py --self-test`, which needs no hardware. **Not yet run
against the real transducer** — sputtering was off on 10-dic-2026.

## Interface

- Properties `SerialPort` (**mandatory**), `Speed` (**mandatory** — 115200
  here; the 972B ships at 9600, so check what it is set to),
  `ExpectedModel` (default `972B`), `ExpectedSerial` (default empty).
- Attribute `Pressure` (mbar).
- Command `sendCommand(str)` — appends `;FF`, returns the raw reply.

## Notes

- `init_device` is hardened (a missing port faults instead of crashing the
  server). `read_Pressure` returns **INVALID** on a non-ACK, empty or
  unparseable reply, rather than a plausible number — `0.0` on a pressure
  gauge reads as perfect vacuum.
- No reconnect thread.
- Pressure unit assumed mbar: the 972B can be set to Torr or Pa and the reply
  carries no unit. Confirm the transducer's unit setting matches.

Install: in `pyproject.toml`; needs `pyserial`.
