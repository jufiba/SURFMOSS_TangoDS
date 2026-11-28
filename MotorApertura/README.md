# MotorApertura

Drives the **LEEM aperture** — a stepper on an Arduino with a **DRV8825**
step/dir driver, over USB serial. Home-made hardware: this file,
`MotorApertura.py` and `firmware/MotorApertura/MotorApertura.ino` are the
specification, and they have to be kept in step with each other.

The aperture has **four working positions**.

## The board, and its pins

The sketch builds for either board; it picks the pins and sizes the EEPROM
ring from the chip it is compiled for.

| | Mega 2560 | Nano (ATmega328P) |
|---|---|---|
| DIR | 31 | **4** |
| STEP | 33 | **5** |
| EEPROM | 4096 B → 512 slots | 1024 B → 128 slots |
| USB chip | ATmega16U2, `2341:0042` | CH340, `1a86:7523` |
| FQBN | `arduino:avr:mega` | `arduino:avr:nano:cpu=atmega328` |

Why those pins on the Nano, which only reaches D13: D0 and D1 are the USB
serial, D13 carries the on-board LED and is toggled by the bootloader, and
A6/A7 are analogue inputs only and cannot drive anything. **D2 and D3 are
left free on purpose** — they are the only pins on this chip with an
external interrupt, which is where a limit switch belongs if one is ever
fitted. D6 is the obvious spare if the DRV8825's ENABLE is ever wired, to
drop the holding current while the aperture sits still.

Getting a pin wrong is silent: `digitalWrite()` on a pin that does not exist
compiles and then does nothing, and the motor simply never moves.

⚠️ Opening the serial port resets the board, and with this server that
happens on **every connection**. For the second or so that the bootloader
runs, the pins are high-impedance and the STEP line floats. A **10 kΩ
pull-down from STEP to GND** keeps it from picking up noise and stepping on
its own.

Intended for `pi-laser`, device `leem/motion/apertura`. Not registered in the
Tango database yet.

## The serial protocol

ASCII, `\n`-terminated, 8N1 at 9600. One line of reply per command.

| Sent | Reply | |
|---|---|---|
| `I` | `MotorApertura 1` | identity and protocol version |
| `?` | `POS <n>` | where the board thinks it is |
| `+<n>` | `OK <moved> <position>` | move `n` steps forward |
| `-<n>` | `OK <moved> <position>` | move back; `moved` is negative |
| `Z` | `OK 0 0` | call this spot zero |
| `H` | `ERR nohome` | reserved for a limit switch that is not fitted |
| anything else | `ERR formato` | |

**The reply to a move comes out when the move has finished**, not when it
starts. That is the whole point of the protocol: it is what lets this server
know a move is done, and tell a finished move from one that never happened.

**The unit is steps.** The previous sketch multiplied the number by 200, so
its `+5` meant five turns; here `+5` is five steps. At the driver's current
full-step setting a turn is 200 steps, which is `StepsPerRevolution` — kept
only so the number is written down if the DRV8825's microstep jumpers are
ever changed.

## Where the state lives, and why

| | Where | Why |
|---|---|---|
| The **position** | the Arduino, in EEPROM | Opening the serial port resets the board, so a counter in RAM would be lost on every connection. The board is the single source of truth; this server asks and never guesses. |
| The **four presets** | `PresetPositions`, a device property | A position that has drifted is then a number typed into Jive, not a reflash — and reflashing means unplugging the board from the Pi, or putting an AVR toolchain into the shared NFS root the whole fleet boots from. The Tango database is backed up; one board's EEPROM is not. |

### The EEPROM will not wear out

AVR EEPROM is rated **100,000 write cycles per cell**, which at one write per
move and 100 moves a day is about four years — a real risk, not a
theoretical one. So the records rotate through a ring of slots, each holding
a sequence number and the position, and the live record is whichever has the
highest sequence:

```
Mega 2560   100,000 cycles x 512 slots = 51,200,000 moves
Nano        100,000 cycles x 128 slots = 12,800,000 moves
```

Centuries at the same rate, on either board. **The slot count is computed
from the chip** (`E2END`), not written down: a fixed 512 would have run four
times off the end of a Nano's 1 KB and corrupted the position in silence. A
`static_assert` fails the build if the ring ever stops filling the EEPROM
exactly.

Two more things that keep it that way, and that must not be undone:

- the position is written **once per move, never per step** — a write inside
  the stepping loop would destroy the EEPROM in days;
- `EEPROM.put` is update-based, so bytes that do not change are not written.

## Interface

| Property | |
|---|---|
| `SerialPort` | the port. **See the warning below**: only the Mega has a by-id path worth trusting |
| `Baudrate` | 9600 |
| `MaxStepsPerMove` | 20000. A single move longer than this is refused — there is no limit switch, so a mistyped `MoveSteps(200000)` would drive the aperture into its end stop for eight minutes |
| `StepsPerRevolution` | 200, informational only |
| `PresetPositions` | the working positions, in steps, in order |

| Attribute | |
|---|---|
| `Position` | steps, read-only, from the board. **INVALID** when it is not known |

| Command | |
|---|---|
| `MoveSteps(n)` | signed: positive forward, negative back |
| `GoToPreset(n)` | preset `n`, counting from 1. Works out the distance from where it is |
| `SavePreset(n)` | save the position now as preset `n` — drive the aperture there by eye, then name the spot |
| `Zero()` | call this spot zero |

States: `ON` idle, `MOVING` while the board is stepping, `FAULT` when the
port or the board cannot be talked to.

## Things worth knowing

- **There is no limit switch and no encoder.** The position is what the board
  has counted since it was last zeroed. Anything that moves the mechanism
  without going through here — a hand on the shaft, a serial terminal — puts
  it out of step with reality, and only `Zero()` at a known place fixes it.
  `H` is answered with `ERR nohome` rather than ignored, so the day a switch
  is fitted only that branch of the sketch needs filling in.
- **A move does not block the Tango call.** At 2.4 ms a step even a modest
  move takes seconds, and a client call that blocked that long would hit the
  default 3 s Tango timeout and be reported as a failure while the aperture
  moved perfectly well. `MoveSteps` hands the work to a thread and returns;
  the state is `MOVING` until the board answers.
- **A second move while one is running is refused.** The board would queue it
  in its 64-byte serial buffer and run it afterwards, which is not what
  asking twice usually means.
- **A move that goes unanswered marks the position unknown**, and `Position`
  reads INVALID until `Zero()`. The move may or may not have happened; a
  number that is quietly wrong would be read as a measurement.
- **The board is asked to identify itself at start-up** and a board that
  answers anything but `MotorApertura` is `FAULT`, not driven. There is more
  than one Arduino on this lab's USB trees, and `ArduinoMotor` learned the
  same lesson.
- `SavePreset` **writes a device property**, which nothing else in this
  repository does. The alternative was a memorized attribute holding JSON,
  as `AnalogInterlock` uses for `BypassState`; the property won because it
  shows up in Jive where someone would look for it. It updates the in-memory
  copy too, since a property otherwise only takes effect at `Init`.

### ⚠️ A CH340 board has no serial number

The Mega identifies itself uniquely, so its by-id path pins that exact board:

```
/dev/serial/by-id/usb-Arduino__www.arduino.cc__0042_75833313633351D02011-if00
```

A CH340 clone does not. It reports `ID_SERIAL=1a86_USB_Serial` — the same
for every CH340 ever made — so its by-id path is generic:

```
/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0
```

Plug a second CH340 device into the same machine and the two collide. On a
Nano, use the **by-path** name instead, which identifies the physical USB
socket rather than the board:

```
/dev/serial/by-path/pci-0000:08:00.3-usb-0:3:1.0-port0
```

It is stable as long as the board stays in the same socket, and moving it to
another one is then a visible change rather than a silent swap. The
identity check at start-up is the backstop either way: a board that does not
answer `MotorApertura` is not driven.

## The firmware

Two sketches live under `firmware/`:

- `MotorApertura/MotorApertura.ino` — the one described above.
- `Motor/Motor.ino` — **the original, kept verbatim** as it was found on the
  board in November 2026, before any of this. It took revolutions rather than
  steps, answered before moving and said nothing afterwards, kept no
  position, and had a `delay(1000)` after every move. Kept because the
  repository tracked no `.ino` at all until now, even though `ArduinoMotor`'s
  and `AGPolaritySwitch`'s READMEs both call "the Arduino sketch" part of
  their specification.

Building and flashing, with the board plugged into a machine that has
`arduino-cli` and the `arduino:avr` core:

```bash
# Mega 2560
arduino-cli compile -b arduino:avr:mega MotorApertura/firmware/MotorApertura
arduino-cli upload  -b arduino:avr:mega -p /dev/ttyACM0 MotorApertura/firmware/MotorApertura

# Nano with a CH340. The port is ttyUSB, not ttyACM, because the kernel
# driver is ch341 rather than the CDC-ACM one.
arduino-cli compile -b arduino:avr:nano:cpu=atmega328 MotorApertura/firmware/MotorApertura
arduino-cli upload  -b arduino:avr:nano:cpu=atmega328 -p /dev/ttyUSB0 MotorApertura/firmware/MotorApertura
```

Nothing auto-detects a clone: a CH340 announces itself as a generic serial
adapter, not as an Arduino, so `arduino-cli board list` and the IDE both
show the port as `Unknown` and the board has to be named by hand. If the
upload fails with `stk500_recv(): programmer is not responding`, the board
has the older bootloader — use `cpu=atmega328old`.

⚠️ **Stop the device server first** if it is running: it holds the port open
and the upload will fail. And remember that opening the port at all resets
the board.

To keep a copy of what is on the board before overwriting it:

```bash
avrdude -c wiring -p atmega2560 -P /dev/ttyACM0 -b 115200 -D -U flash:r:before.hex:i
```

## Testing

```bash
python3 tools/test_motorapertura.py
```

Runs against a stub serial port that answers the protocol, so no board is
contacted and nothing moves. It covers the parts that matter: that a move is
believed at the position the **board** reports rather than the one this end
expected, that an unanswered move leaves the position INVALID, that a second
move and an over-long one are refused, that `GoToPreset` works out the right
distance, and that every exchange carries a deadline.

## Install

In `pyproject.toml`. Needs `pyserial`.
