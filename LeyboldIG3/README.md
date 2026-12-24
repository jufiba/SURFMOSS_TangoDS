# LeyboldIG3

Pressure from a **Leybold / Inficon IG3** Bayard-Alpert ion-gauge controller,
over its RS-232 interface. Manual on the wiki:
`Gauge_Inficon_Leybold_IG3.pdf`.

Registered as **`lhs10/vacuum/gaugePCH`** (server `LeyboldIG3/1`) on pi-xps,
on `/dev/serial/by-path/platform-3f980000.usb-usb-0:1.3:1.0-port0`.
`by-path` and not `by-id`: the adapter is a PL2303, which carries no serial
number of its own, so its `by-id` name is the model and nothing more — a
second Prolific on that Pi would make the two indistinguishable.

_Renamed from `xps/vacuum/LeyboldPCH` on 17-dic-2026: the gauge belongs to the
LHS10, and the old name said which box the electronics are (a Leybold) rather
than which system it measures. There are three other `…PCH` devices in the
database — `leem/vacuum/gaugePCH`, `leem/vacuum/turboPCH` and
`xps/vacuum/turboPCH` — which is exactly the confusion the new name is meant
to end. Older notes and screenshots will still say `LeyboldPCH`._

Registered with `mode=0, level=0`, so the Starter does not launch it. Start it
by hand (`/usr/local/bin/LeyboldIG3 1 -v2`) until it has run for a while; the
other two vacuum servers on that Pi sit at level 3.

### The second one: `lhs10/vacuum/gaugeMCH`

The main chamber of the LHS10 has its own IG3, registered on 23-dic-2026 as
**`lhs10/vacuum/gaugeMCH`** (server `LeyboldIG3/2`), also on pi-xps, on
`/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A5069RR4-if00-port0`. `by-id` is
right here: this adapter is an FTDI with a serial number of its own, unlike the
Prolific above. The Pi's other FTDI (`A10LDBNE`) is the turbo's RS485.

**The two were swapped at first**, and Juan put them right on the evening of
23-dic-2026. The ports in the database did not change; the gauges did. `H` tells
them apart: `gaugePCH` answers `IG3 11` (V11) and `gaugeMCH` answers `IG3 14`
(V14). So the V14 unit verified on 10-dic-2026, below, is the main chamber's,
and what `gaugePCH` published while V14 was on its port came from that unit.

## The cable: straight through, NOT a null modem

**The IG3 does not want a null-modem cable.** Table 6.1 of the manual:

| Gauge pin | Controller function | Direction | At the computer |
|---|---|---|---|
| 2 | XMIT DATA | from the gauge | RECV DATA (pin 2) |
| 3 | RECV DATA | to the gauge | XMIT DATA (pin 3) |
| 6 | DTR | from the gauge | DSR (pin 6) |
| 5 | SIG GND | | SIG GND (pin 5) |
| 9 | SHIELD | | SHIELD |

The gauge transmits on its pin 2, which is where a PC receives, so the cable
runs pin for pin. A null modem in the path crosses it back and the link goes
silent in both directions.

**Pin 6 is a free diagnostic.** The manual: DTR "may be used to determine if
the gauge has been turned on and is ready to communicate … active high (+12 V)
when ready and ground when not ready". It lands on the adapter's DSR, so
`pyserial`'s `ser.dsr` answers "is the gauge powered and ready?" without
sending a byte. That is worth reaching for first: on 10-dic-2026 a dead link
showed `DSR=True` throughout, which said the gauge was alive and pins 5 and 6
were intact, and pointed straight at pins 2/3 of the cable. It was the cable;
a different one fixed it with no other change.

## The gauge's own switches

Behind the CPU module, next to the RS-232 connector, an 8-way DIP switch
(Table 4.1). These matter as much as the port property:

| Switch | Sets | Positions |
|---|---|---|
| 1, 2 | Baud rate | Off,Off = **9600** (factory) · Off,On = 2400 · On,On = 300 |
| 3 | RS232 comm format | Off = **Inficon** (factory) · On = Semi SECS II |
| 4, 5 | Units | Off,Off = Torr · Off,On = Pascal · **On,Off = millibar** |
| 6 | Keyboard program lock | Off = unlocked |
| 7 | Display format | Off = scientific |

Switch 3 is the one that silences this server: it speaks the **Inficon**
format below, and a gauge switched to Semi SECS II ignores every frame without
answering. The manual's note is easy to miss — **the switches are only read at
power-on**, so what is set on the panel is not necessarily what the gauge is
using.

**`Pressure` is labelled mbar, but the gauge decides the unit.** `S00` returns
a bare number; switches 4 and 5 choose what it means. Set to Torr, this server
would publish Torr values under an `mbar` label and nothing in the protocol
would say so. Switches 4/5 = Off/On is part of this device's configuration,
not a detail of the instrument.

## The protocol

Binary framed. A command is

```
STX(0x02)  len  <body ASCII>  checksum(sum(body) mod 256)
```

A reply is `<STX><len><len data bytes><1 checksum byte>`; the first data byte
is **0x06 = ACK** or **0x15 = NAK**, the rest is the payload. `response()`
checks length, checksum and frame type and raises `IG3Error` on any of them —
one exception because to the caller they all mean "no reading".

| Body | Purpose |
|---|---|
| `H` | identify; the payload starts `IG3` |
| `S00` | read the pressure |
| `S14` | emission on (`1`) / off (`0`) |
| `R09` | start emission |
| `R10` | stop emission |

### Verified against the real gauge, 10-dic-2026

This server had been written but never run against the instrument. It has now
answered, on pi-xps:

```
H    -> 02 07 06 49 47 33 20 31 34 4e                ACK 'IG3 14'
S00  -> 02 0a 06 33 2e 34 31 30 45 2d 30 35 d3       ACK '3.410E-05'
S14  -> 02 02 06 31 37                               ACK '1'
```

The framing in `cmd()` and `response()` is correct as written: the identity
check (`payload[0:3] == "IG3"`), the ACK byte, and the checksum all hold — the
seven data bytes of the `H` reply sum to 334, and 334 mod 256 = 78 = `0x4e`,
the byte received. `IG3 14` is the controller's software version V14.

## Interface

- Properties `SerialPort` (`/dev/ttyUSB0`), `Speed` (9600).
- Attribute `Pressure` (mbar — see the units warning above). When emission is
  off, or on any framing failure, it reads **INVALID** — never `0.0`, which on
  a pressure gauge means perfect vacuum and is the most dangerous value to
  hand an interlock (same reasoning as `SEAWaterflowmeter`,
  `TempSensorDS18B20`).
- Commands `Start`, `Stop`, `SendCommand(str)` — all EXPERT. `SendCommand`
  lets its `DevFailed` through rather than hiding the reason in a string.

## Notes

`init_device` is hardened: everything that can fail becomes `FAULT` with the
reason, so a gauge that is off or unplugged at start-up leaves a device that
says why instead of taking the server down. No reconnect thread, though — a
gauge that comes back needs an Init.

Install: in `pyproject.toml`; needs `pyserial`.
