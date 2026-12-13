# MFC

A minimal driver for **Bronkhorst** mass flow controllers, over RS-232 using
the Bronkhorst ASCII (FLOW-BUS / ProPar) protocol. On the sputtering rig, the
Ar and O₂ lines.

Manual on the wiki:
`MassFlowController_Bronkhorst_917027_manual_rs232_interface.pdf`.

Runs on **sputtering.lab**, server `MFC/1`, one device:
`sputtering/vacuum/mfc_Ar`. **38400** 8N1.

_`sputtering/vacuum/mfc_O2` was deleted from the database on 10-dic-2026: that
controller failed and the O₂ line is now a manual valve. The server process
keeps the device until `MFC/1` is restarted, which also restarts `mfc_Ar`._

## The protocol

Bronkhorst ASCII, `:`-framed, hex payload, `\r\n`-terminated. Node address
`80` (hex). The two parameters used:

| Parameter | |
|---|---|
| `0x0121` | setpoint |
| `0x0120` | measured flow |

Both are 16-bit, `0–32000` mapping to `0–100 %` of the controller's full
scale, so the DS divides / multiplies by **320** to get a percentage:

```
read setpoint :   :06800401210121\r\n   ->  reply, int(reply[11:15],16) / 320
write setpoint:   :0680010121<hhhh>\r\n  where hhhh = int(320 * percent)
read measure  :   :06800401210120\r\n
```

## Who is on the port

`init_device` used to open the port and say ON without asking what was on the
other end. A mass flow controller that is not the one meant still accepts a
setpoint, so the first sign of a swapped cable was the wrong gas flowing.

It now reads the **serial number** — FLOW-BUS process 113, parameter 3, a
string — and FAULTs if nothing on the port answers as a Bronkhorst at all.
`ask_string()` builds the manual's own request frame; for node `0x80` and the
serial number that is literally `:0780047163716300`, the bytes printed in the
manual.

| Process | Parameter | |
|---|---|---|
| 113 | 3 | serial number (unique to the unit) |
| 113 | 2 | model, e.g. `F-201CV-5K0-AAD-33-V` |
| 113 | 6 | usertag |
| 113 | 5 | firmware version |

Set **`ExpectedSerial`** and a swapped cable FAULTs instead of dosing the
wrong line. Left empty, any Bronkhorst is accepted and the server only logs a
warning naming the serial number it found — the same arrangement, and the same
reasoning, as `MotorApertura`'s `ExpectedIdentity`.

Read the value with the server stopped:

```
python3 tools/identity_probe.py --kind bronkhorst /dev/serial/by-path/...
```

The frame building and parsing are checked against the manual's printed
examples by `tools/identity_probe.py --self-test`, which needs no hardware.
**Not yet run against the real controller** — sputtering was off on
10-dic-2026.

## Interface

- Property `SerialPort` (**mandatory**), `ExpectedSerial` (default empty).
- Attributes `SetPoint` (read-write, %) and `Measure` (read, %).
- Command `Blink` — flashes the controller's LEDs (`:06800100600139`), for
  identifying which physical unit is which.

## Notes

- Everything is in **percent of full scale**. The actual sccm depends on the
  controller's calibrated range, which this DS does not know or read — put the
  gas and range in the device alias or a note.
- Not hardened beyond the port open: `write_SetPoint` and `Blink` still have a
  leftover `print(response)`, and there is no reconnect thread.
- One `MFC` **server** process serves both devices; each needs its own
  `SerialPort`.

Install: in `pyproject.toml`; needs `pyserial`.
