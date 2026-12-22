# MFC

A minimal driver for **Bronkhorst** mass flow controllers, over RS-232 using
the Bronkhorst ASCII (FLOW-BUS / ProPar) protocol. On the sputtering rig, the
Ar and O₂ lines.

Manual on the wiki:
`MassFlowController_Bronkhorst_917027_manual_rs232_interface.pdf`.

Runs on **sputtering.lab**, server `MFC/1`, one device:
`sputtering/vacuum/mfc_Ar`. **38400** 8N1.

_`sputtering/vacuum/mfc_O2` was deleted from the database on 10-dic-2026: that
controller failed and the O₂ line is now a manual valve. The process went on
serving the deleted device until `MFC/1` was restarted on 17-dic-2026; it now
answers `QueryDevice` with `mfc_Ar` alone._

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

| Process | Parameter | `mfc_Ar` answers |
|---|---|---|
| 113 | 3 | `M12206882B` — serial number, unique to the unit |
| 113 | 2 | `F-201CV-100-RBD-33-V` — model |
| 113 | 6 | `USERTAG` — the factory default, i.e. nobody has set one |
| 113 | 5 | `V1.15b` — firmware |

Read from the real controller on 15-dic-2026 with
`tools/identity_probe.py --kind bronkhorst`. The usertag is still the
untouched default, so it identifies nothing; the serial number is the field
that does.

Set **`ExpectedSerial`** and a swapped cable FAULTs instead of dosing the
wrong line. Left empty, any Bronkhorst is accepted and the server only logs a
warning naming the serial number it found — the same arrangement, and the same
reasoning, as `MotorApertura`'s `ExpectedIdentity`.

Read the value:

```
python3 tools/identity_probe.py --kind bronkhorst /dev/serial/by-path/...
```

The port does not have to be free: nothing on this device is polled, so the
server only touches the line when a client reads `Measure` or `SetPoint`, and
the probe was run on 15-dic-2026 alongside the running server, which went on
reading 9.6 % afterwards as if nothing had happened.

The frame building and parsing are checked against the manual's printed
examples by `tools/identity_probe.py --self-test`, which needs no hardware.

## Interface

- Property `SerialPort` (**mandatory**), `ExpectedSerial` (default empty; set
  to `M12206882B` on `sputtering/vacuum/mfc_Ar` on 15-dic-2026).
- Attributes `SetPoint` (read-write, %) and `Measure` (read, %).
- Command `Blink` — flashes the controller's LEDs (`:06800100600139`), for
  identifying which physical unit is which.

## Notes

- Everything is in **percent of full scale**. The actual sccm depends on the
  controller's calibrated range, which this DS does not know or read — put the
  gas and range in the device alias or a note. The range is in the model
  string this DS now reads (`F-201CV-100-...`), and FLOW-BUS also publishes
  the capacity and the fluid name as parameters, so publishing real units
  instead of percent is possible — it is simply not done yet.
- Not hardened beyond the port open: `write_SetPoint` and `Blink` still have a
  leftover `print(response)`, and there is no reconnect thread.
- One `MFC` **server** process serves both devices; each needs its own
  `SerialPort`.

Install: in `pyproject.toml`; needs `pyserial`.
