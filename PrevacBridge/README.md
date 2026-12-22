# PrevacBridge

Read-only mirror, in the laboratory's Tango, of the **Prevac XPS** on the LH10
chamber: X-ray source, electron gun and analyser. The Prevac system keeps its
own Tango database on `xps.lab:20000`, which its Spectrium software depends on.

**Not registered yet, and not yet run against the real xps.lab** (22-dic-2026).
It has only been tested against a simulated Prevac. See
[Checks on the first start](#checks-on-the-first-start).

Server `PrevacBridge/1`, to run on **pi-xps**: the firewall on xps.lab lets
nobody else in, so every other client goes through this one.

| Device | Class | Reads |
|---|---|---|
| `lhs10/prevac/xr40b` | `PrevacXR40B` | `synthesium/xrays/xr40b` |
| `lhs10/prevac/es40` | `PrevacES40` | `synthesium/electronsources/es40` |
| `lhs10/prevac/ea15` | `PrevacEA15` | `EA15/instrument/analyzercontrol`, `EA15/detector/detector`, `EA15/camera/camera_sensor`, `EA15/rudi_hv/8` (MCP), `EA15/rudi_hv/9` (phosphor) |

## It only reads

There is an X-ray source and an electron gun at the other end. The only calls
made on a Prevac device are `set_timeout_millis()` and `read_attributes()`,
with names from a fixed list. No attribute here is writable and there are no
commands beyond `Init`, `State` and `Status`, which act on the bridge alone.
Images and spectra (about 650k elements each) are never requested.
`tools/test_prevacbridge.py` checks all of this. **Do not add to it.**

## State

| State | Means |
|---|---|
| `UNKNOWN` | source off, unreachable or not to be believed. **Normal**: that PC is often off |
| `STANDBY` | answering, `operate = 0` |
| `ON` | answering, `operate = 1`. On `ea15`, `analyzercontrol` answers |
| `ALARM` | `ON`, with an attribute past its limits. Never from `STANDBY` |
| `FAULT` | the source is in FAULT, or a property here is wrong |

What Prevac itself says is in `sourceState` and `sourceStatus` (on `ea15`,
`control_state`, `mcp_state` and so on; `OFFLINE` when it cannot be read).

`ea15` being `ON` says nothing about the electronics: `analyzercontrol` answers
`ON` with them switched off. That is `electronics_online`.

## When a value is believed

With the hardware off the Prevac servers keep answering, with quality VALID
and zeros. A water flow of zero is an alarm, so values are published INVALID
when the source

- cannot be read, or its last reading is older than `StaleTime`;
- is in `FAULT` or in one of `UntrustedStates`;
- reports an `operate` other than 0 or 1 (with the hardware off it reads 2).

`lastRead`, `lastReadAge` and `UpdateCount` describe the readings themselves,
so they stay valid through all of that.

## How it reads

One thread per source, every `PollPeriod`. Clients get the last stored value
and never wait for the network. A failed source is retried after `RetryMin`,
doubling up to `RetryMax`; only the changes are logged.

The HV cards hang when the electronics are off, and their server with them.
Requests are therefore limited to one at a time **per Prevac server**, looked up
in the Prevac database, and a timeout closes that server for a while: `RetryMax`
if an HV card timed out. The log names the server behind each source.

If `analyzercontrol` turns out to share a server with the HV cards, it will
share that wait too, and `ea15` will spend most of the time in `UNKNOWN` with the
electronics off.

## Properties

| Property | Default | |
|---|---|---|
| `SourceDatabase` | `xps.lab:20000` | |
| `PollPeriod` | 2 s | |
| `ProxyTimeout` | 1500 ms | |
| `StaleTime` | 10 s | must be above `PollPeriod` |
| `RetryMin`, `RetryMax` | 5 s, 60 s | |
| `UntrustedStates` | `UNKNOWN,FAULT` | `OFF` is not included; see the checks below |

## Alarms

**Cooling water.** The specification is 3.5 l/min; it runs at about 2.5, which is
accepted as its normal value (Juan, 22-dic-2026). The threshold is the attribute
property `min_alarm` of `coolingWaterFlow`, 2.0 to begin with, not anything in
the code.

AlarmNotifier reads States, not attribute limits, so the rule watches the device:

```
name=lhs10Xray dev=lhs10/prevac/xr40b alarm=ALARM,FAULT ok=ON,STANDBY,UNKNOWN ctx=lhs10/prevac/xr40b,lhs10/prevac/xr40b/coolingWaterFlow msg=LH10 X-ray source
```

`UNKNOWN` must be in `ok`. AlarmNotifier ignores a State it finds in neither
list, so without it an alarm followed by switching the PC off would go on
sending reminders. `onunknown` is a different thing: it is about the *bridge* not
answering, and that is worth a mail.

This is a warning, not a protection. What protects the anode is the source's
own interlock.

The chamber pressure is `lhs10/vacuum/gaugePCH`; Prevac has no vacuum gauge, and
`coolingWaterPres` is water.

## Installing

A new server needs the package reinstalled, not only a `git pull`: the
executable does not exist until then. In the shared root on wolframite:

```bash
pip install -e --no-deps --break-system-packages .
```

Then register it, with the Starter not launching it (`mode=0, level=0`), and
start it by hand on pi-xps, `/usr/local/bin/PrevacBridge 1 -v2`, until it has
run for a while.

## Checks on the first start

Assumptions taken from the description of the system, not from the system:

1. **`deviceStatus`, `remote` and `region_lensmode` are integers.** One that is
   not is left INVALID and named in `Status` as "unreadable".
2. **`region_passenergy` counts from 0**, so index 0 is 1 eV. Compare
   `region_passenergy_eV` with what Spectrium shows.
3. **What State the XR40B and ES40 give when on but not operating.** If Prevac
   reports `OFF` for hardware that is really off, add it to `UntrustedStates`.
4. **Which server each source belongs to**, from the log, for the reason above.

## Tests

`python3 tools/test_prevacbridge.py` starts the real server against two
simulated Prevac servers, on localhost and with no database.
