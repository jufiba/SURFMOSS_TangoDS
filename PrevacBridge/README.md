# PrevacBridge

Read-only mirror, in the laboratory's Tango, of the **Prevac XPS** on the LH10
chamber: X-ray source, electron gun and analyser. The Prevac system keeps its
own Tango database on `xps.lab:20000`, which its Spectrium software depends on.

Registered on 22-dic-2026 and reading the real system since 23-dic-2026, with
the electronics on but unplugged from the instruments. **Not yet seen with the
X-ray source operating.** See [What is known so far](#what-is-known-so-far).
The Starter on pi-xps launches it, at level 3 (since 23-dic-2026).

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
| `ALARM` | something went wrong **while operating**: an attribute past its limits, the source gone into ALARM, or its cooling box lost |
| `FAULT` | the source is in FAULT, or a property here is wrong |

A source in ALARM that was not operating is not an alarm here, only a line in
`Status`: with the cooling box off or the cables unplugged that is where it
sits. What counts is that `operate` was 1 before. What it reads afterwards does
not, because nobody knows what Prevac puts there when an interlock trips. The
`ALARM` lasts until the source leaves its own; `Init` also forgets it.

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
- reports an `operate` other than 0 or 1. It reads 2 with the hardware off, and
  also with it on and the cooling box missing.

The three `coolingWater*` values are also INVALID when `errors` has "No
communication with CoolingBox module": they read zero then.

`emissionVoltage` and `emissionCurrent` are **setpoints**, in spite of their names
(Juan, 23-dic-2026): 15 kV and 10 mA with nothing connected.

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

## Properties

| Property | Default | |
|---|---|---|
| `SourceDatabase` | `xps.lab:20000` | |
| `PollPeriod` | 2 s | |
| `ProxyTimeout` | 1500 ms | |
| `StaleTime` | 10 s | must be above `PollPeriod` |
| `RetryMin`, `RetryMax` | 5 s, 60 s | |
| `UntrustedStates` | `UNKNOWN,FAULT` | `OFF` is not included; see "What is known so far" |

## Alarms

**Do not enable the rule below until the source has been watched operating.**

The Prevac servers are started by hand on their PC. If nobody does, the X-rays
can be on with the bridge in `UNKNOWN`, and **the water is not being watched**
and nothing says so. Starting them belongs to switching the source on.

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

The Starter on pi-xps launches it, at level 3. To see its log, stop it in Astor and
run `/usr/local/bin/PrevacBridge 1 -v2` by hand. It connects by itself whenever
the Prevac servers appear, within `RetryMax`.

## What is known so far

Seen on 23-dic-2026:

- `deviceStatus`, `remote` and `region_lensmode` are integers, as assumed.
- With the cooling box off, `xr40b` is in ALARM with `operate = 2`. With the gun
  unplugged, `es40` is in FAULT, "Cathode failure.", with `operate = 0`.

From Prevac's compiled code, read on that PC by the Claude session there
(23-dic-2026), not seen happening:

- `operate` is the controller's first status register through the table
  `[2, 0, 1]`: 0 is Standby, 1 Operate, and 2 a raw state 0 that Prevac does not
  name. What it reads after an interlock trips is not known.
- `region_passenergy` counts from 0, so index 6 is 100 eV.
- `EA15/instrument/analyzercontrol` is in the server `analyzercontrol/analyzercontrol`
  and the HV cards in `analyzer_manager/hardware`. They do not share a wait, so
  blocked cards do not take `ea15` to `UNKNOWN`. But on 22-dic-2026
  `analyzercontrol` did not start while `analyzer_manager` was hanging.

Still to check:

1. **The source operating**: `operate = 1`, its State, and the water flow. If
   Prevac stays in ALARM during normal work, for a cover for instance, so will
   the bridge, and the rule in `trip()` has to be narrower.
2. **`emissionVoltage` and `emissionCurrent` while operating.** Prevac reads them
   from different registers than the `*Setpoint` pair, so they may be setpoints
   only while it is not operating. Compare both pairs.
3. **The pass energy in each lens mode used.** Prevac rebuilds the list of
   energies per lens mode; if the index refers to that shorter list,
   `region_passenergy_eV` is wrong there. Compare with Spectrium.

## Tests

`python3 tools/test_prevacbridge.py` starts the real server against two
simulated Prevac servers, on localhost and with no database.
