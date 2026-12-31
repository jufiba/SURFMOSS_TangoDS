# CopyMonitor

Says when each instrument computer last copied its data to hematite, and goes
to `ALARM` when one that is switched on has stopped doing so. One device per
computer.

**It copies nothing.** Each computer copies its own data on a schedule, with
no Tango involved, so the data keep flowing with the database down and nothing
has to be installed on the Windows machines. This server only looks at the
result, and looks for its *absence*: whatever stopped the copies, the sign is
the same.

The reason it exists: `vsm` was found on 31-Dec-2026 cut off from hematite,
apparently since a password change on 30-Oct, and nothing had said so.

## The status file

After a copy that went well, and only then, the computer writes
`.copias/<computer>` in the data area of hematite:

```
copiados=1
ultimo_dato=2026-12-31 14:22 2026/Tests/prueba-copia.txt
```

**The time of the copy is the modification time of that file**, set by
hematite, so an instrument with its clock wrong does not matter. The clock of
the machine running this server does; more than 10 minutes behind hematite is
reported as `FAULT`.

A Windows script has to leave the same file, in UTF-8, and nothing else.

## States

| State | Meaning |
|---|---|
| `ON` | computer on, last copy recent |
| `OFF` | computer switched off. Not an alarm |
| `ALARM` | computer on and no copy for `MaxAgeHours` |
| `FAULT` | the status files cannot be read: hematite, the mount, or this end |
| `INIT` | first check in progress |

`MaxAgeHours` counts from the last copy or from when the computer was seen to
come on, whichever is later. Restarting this server restarts the second, so an
alarm can take up to `MaxAgeHours` to come back after a restart.

"On" means that a TCP connection to `Port` gets a reply. Three failures in a
row are needed to call it off, because that restarts the count.

## Attributes

| Attribute | |
|---|---|
| `LastCopy` | date and time of the last copy |
| `HoursSinceCopy` | the same, as an age |
| `LastData` | date and name of the newest file on the computer |
| `ComputerOn` | whether it answers |

The first three are INVALID while hematite cannot be read, or if there is
nothing to show.

## Properties

| Property | Default | |
|---|---|---|
| `StatusDir` | — | the `.copias` directory, as mounted here |
| `Computer` | last member of the device name | name of the status file |
| `Host` | `<Computer>.lab` | address tried to see if it is on |
| `Port` | 22 | |
| `MaxAgeHours` | 3.0 | |
| `CheckPeriod` | 60 | seconds |

## Where it runs

On wolframite, with `superficies_ro` mounted read-only as `surfmoss_lectura`
(`surfmoss_superficies` until IT resets the password of the former).
An ssh key would have meant write and delete rights over the data for
something that only looks.

Do not create `.copias` inside the mount point: with the share unmounted, its
absence is what tells `FAULT` from "never copied".

Server `CopyMonitor/lab`, devices `lab/copias/<computer>`, under the Starter at
level 1. In service for `vsm` since 31-Dec-2026. Its rule in `AlarmNotifier`:

```
name=copiasVsm enabled=yes dev=lab/copias/vsm alarm=ALARM,FAULT ok=ON persist=60 ctx=lab/copias/vsm msg=El ordenador del VSM no copia sus datos a hematite, o no se puede comprobar
```

`OFF` is in neither set on purpose: a computer switched off while its copies
were failing still has data that never left it. Only the `vsm` rule has `FAULT`
in `alarm=`; with it in every rule, losing hematite would send a mail per
instrument. `persist=60` is ten minutes, so that a restart of hematite passes
unremarked.

## Tests

```bash
python3 tools/test_copymonitor.py
```
