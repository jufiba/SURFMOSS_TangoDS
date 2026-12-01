# MotorApertura

Drives a **LEEM aperture** — a stepper on an Arduino with a **DRV8825**
step/dir driver and two **Omron EE-SX770** slot sensors as limit switches,
over USB serial. Home-made hardware: this file, `MotorApertura.py` and
`firmware/MotorApertura/MotorApertura.ino` are the specification, and they
have to be kept in step with each other.

There are **two apertures**, contrast and illumination, with **one board
each**. See [Two apertures, two boards](#two-apertures-two-boards) for why,
and for the trap that comes with it.

Each aperture has **four working positions**: out of the beam, and three
holes of decreasing size.

## Sign, and why it is worth saying twice

**A positive step count drives the aperture IN. A negative one drives it
OUT**, towards the zero flag.

This is **reversed from protocol version 1**, where it was the other way
round. A version 1 board driven by this server would move the wrong way on
every command, so the server checks the version in the identity line and
FAULTs rather than finding out the hard way.

## The board, and its pins

The sketch builds for either board; it picks the pins and sizes the EEPROM
ring from the chip it is compiled for.

| | Nano (ATmega328P) | Mega 2560 |
|---|---|---|
| DIR | **4** | 31 |
| STEP | **5** | 33 |
| ENABLE | **6** | 35 |
| Zero flag (home) | **2** | 2 |
| End flag | **3** | 3 |
| EEPROM | 1024 B → 128 slots | 4096 B → 512 slots |
| USB chip | CH340, `1a86:7523` | ATmega16U2, `2341:0042` |
| FQBN | `arduino:avr:nano:cpu=atmega328` | `arduino:avr:mega` |

Why those pins on the Nano, which only reaches D13: D0 and D1 are the USB
serial, D13 carries the on-board LED and is toggled by the bootloader, and
A6/A7 are analogue inputs only and cannot drive anything. **D2 and D3 take
the limit switches** because they are the only pins on this chip with an
external interrupt — not used as interrupts today, since polling between
steps is plenty at 2.4 ms a step, but that is where a hard stop would have
to go.

Getting a pin wrong is silent: `digitalWrite()` on a pin that does not exist
compiles and then does nothing, and the motor simply never moves.

⚠️ Opening the serial port resets the board, and with this server that
happens on **every connection**. For the second or so that the bootloader
runs, the pins are high-impedance and the STEP line floats. A **10 kΩ
pull-down from STEP to GND** keeps it from picking up noise and stepping on
its own.

Intended for `pi-laser`, device `leem/motion/apertura-contraste`. Not
registered in the Tango database yet.

## ENABLE, and whether to wire it

The DRV8825's `ENABLE` is **active LOW and has an internal pull-down**, so a
pin left floating means *enabled*. Without the wire the motor therefore
holds current **permanently**, and `E0`/`E1` have no effect on the hardware
whatever the sketch thinks.

**It is worth wiring.** The argument is heat: a stepper holding at the
current these drivers are usually set to is a continuous heat source bolted
to the aperture mechanism, conducted straight into the one thing whose
alignment matters. Being able to de-energise it between moves removes that.
Secondary: the aperture can be turned by hand without fighting the motor,
and the current draw drops.

It costs one jumper and **changes nothing by default** — the sketch drives
the pin to `DRIVER_ON` in `setup()`, which is exactly what a floating pin
already did — so wiring it does not commit you to using it.

⚠️ **Whether the aperture can be released at all depends on the mechanism
holding its position without current.** A leadscrew holds itself; a belt or
a pinion does not, and the aperture will drop. Try it by hand before
trusting `SetHold(False)`. If it does not hold, wire the pin anyway and
simply never release it.

### What releasing costs, and why a move is then refused

Stepping a disabled driver sends the pulses out to nothing: **the motor does
not turn while the counter advances**, and the position ends up at a number
the aperture never reached. Protocol version 2 did exactly that. Version 3
**refuses** a move or a home while released, with `ERR nohold`, at both ends
— the board, and the server before it even sends.

Refusing rather than silently re-energising is deliberate. Restoring the
current jumps the rotor to the nearest full step, and worse, it would vouch
for a count that may have stopped being true at any moment while the shaft
was free. Only `SetHold(True)` followed by `Home()` — or `Zero()`, which is
someone *declaring* a reference — puts that right, and all three are things
a person has to mean.

`Zero()` is allowed while released, unlike a move: it is the command whose
whole meaning is "wherever it ended up, call it zero".

`Status` keeps saying so after the motor is re-held, until the next `Home()`
or `Zero()`. Re-energising stops the aperture moving from then on; it does
not re-establish where it is.

## The limit switches

Two **Omron EE-SX770** slot sensors: a 5 mm through-beam fork with the
amplifier built in, so the output is already digital.

| Wire | |
|---|---|
| **Brown** | Vcc, 5 to 24 VDC — the Arduino's 5 V is in range |
| **Blue** | GND |
| **Black** | OUT, **NPN open collector**, 100 mA max |

Open collector means it does not source a voltage, only pulls to ground, so
it needs a pull-up; the sketch uses the AVR's internal one. With a couple of
metres of cable beside a switching motor driver, **add an external 4k7–10 kΩ
to 5 V and 100 nF from the pin to GND** at the board.

The EE-SX770 is **Dark-ON**: the output transistor conducts when something
**blocks** the slot. So with the pull-up, `LOW` means at the flag.

⚠️ **The red indicator LED is the opposite way round from the output.** On
this model it lights with *incident* light, i.e. with the slot **clear**.
At the bench you will see the LED go **off** exactly when it detects. Do not
read that as a dead sensor.

Buying a replacement: `EE-SX870` is the same part but **Light-ON**, the
inverted logic; `EE-SX770A` is Dark-ON like this one but with the LED the
other way; the `P` and `R` suffixes are **PNP** and will not work with
`INPUT_PULLUP`.

Repeatability is **0.025 mm**, and the flag need only be opaque and 2 × 0.8
mm. That is far better than the mechanism's backlash, which is what makes
homing worth doing.

**An unwired pin reads HIGH, i.e. "not at the switch"**, so the sketch is
safe to run before the sensors are fitted — moves work normally and `H`
searches, finds nothing and answers `ERR nohome` after about 97 s.

## The serial protocol

ASCII, `\n`-terminated, 8N1 at 9600. One line of reply per command.

| Sent | Reply | |
|---|---|---|
| `I` | `MotorApertura 3 <name>` | identity, version, which aperture |
| `?` | `POS <position> <home> <end> <hold>` | where the board thinks it is |
| `+<n>` | `OK`/`STOP <moved> <position> <home> <end>` | move `n` steps **in** |
| `-<n>` | `OK`/`STOP <moved> <position> <home> <end>` | move `n` steps **out** |
| `H` | `OK <moved> 0 <home> <end>` or `ERR nohome` | home on the zero flag |
| `Z` | `OK 0 0 <home> <end>` | call this spot zero |
| `E1` / `E0` | `OK 0 <position> <home> <end>` | hold the motor / release it |
| `+`, `-`, `H` while released | `ERR nohold` | see [ENABLE](#enable-and-whether-to-wire-it) |
| anything else | `ERR formato` | |

Every command that acts answers the **same five fields**, so the server has
one parser. `STOP` instead of `OK` means a limit switch ended the move
early, and `<moved>` is how far it actually got. `?` carries a sixth field
of its own, the hold state, which the move replies do not need: it cannot
change during a move.

### Protocol versions

The server checks the version in the identity line and FAULTs on a mismatch,
because every change so far has been one that goes wrong quietly.

| | |
|---|---|
| **3** | A move or a home while the motor is released is **refused**. Version 2 counted the steps anyway. `?` gained the hold field. |
| **2** | **The sign of the direction was reversed**: positive now drives the aperture **in**. A version 1 board moves the wrong way on every command. |
| **1** | The original. `Motor.ino`, kept under `firmware/`, is older still and took *revolutions*. |

**The reply to a move comes out when the move has finished**, not when it
starts. That is the whole point of the protocol: it is what lets this server
know a move is done, and tell a finished move from one that never happened.

**The unit is steps.** At the driver's current full-step setting a turn is
200 steps, which is `StepsPerRevolution` — kept only so the number is
written down if the DRV8825's microstep jumpers are ever changed.

## Backlash, and why everything arrives from the same side

The mechanism has slack, so where it ends up depends on which way it was
travelling when it got there. Measured in the lab: the four positions
wandered every time the direction of travel changed.

So **every positioning move arrives moving outwards**:

- **Homing** approaches the zero flag outwards, twice — fast, retreat, then
  slowly — so the gear train is loaded the same way every time and zero is
  repeatable.
- **`GoToPreset`** compares where it is with where it is going. A move that
  already runs outwards goes straight there. One that runs **inwards
  overshoots by `BacklashSteps` and comes back**, so it too arrives
  outwards.

Set `BacklashSteps` to a little more than the measured slack. **0 disables
it**, which is the behaviour before this was written.

Both legs run as **one job under one `MOVING` state**, so a client watching
`State` never sees it flick to `ON` in between. If a limit switch stops the
first leg, the second is abandoned: it was worked out for a journey that did
not happen.

`SavePreset` does **not** settle by itself — that would move the aperture
just after you got it visually right. Use `Settle()`: drive there by eye,
`Settle()`, check it is still right, then `SavePreset`.

## Where the state lives, and why

| | Where | Why |
|---|---|---|
| The **position** | the Arduino, in EEPROM | Opening the serial port resets the board, so a counter in RAM would be lost on every connection. The board is the single source of truth; this server asks and never guesses. |
| The **four presets** | `PresetPositions`, a device property | A position that has drifted is then a number typed into Jive, not a reflash — and reflashing means unplugging the board from the Pi, or putting an AVR toolchain into the shared NFS root the whole fleet boots from. The Tango database is backed up; one board's EEPROM is not. |
| **Which aperture** | the sketch, in a `#define` | It has to survive being plugged into a different socket, which is exactly what a property cannot do. |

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

Three more things that keep it that way, and that must not be undone:

- the position is written **once per move, never per step** — a write inside
  the stepping loop would destroy the EEPROM in days;
- homing makes several internal moves and writes **once at the end**, not
  once per leg;
- `EEPROM.put` is update-based, so bytes that do not change are not written.

## Two apertures, two boards

One board per aperture, not one board driving both. Three reasons:

- **The stepping loop blocks.** While it steps, the board does nothing else
  — not the other motor, not the serial port. Two motors on one board means
  either they can never move at once, or the pulse has to be rebuilt around
  timers, which also costs the "reply when the move is finished" guarantee
  that the rest of this design rests on.
- **Tango's unit is a device.** Two boards are two devices with no code
  changes at all. One board forces either an axis argument on every command
  or two devices sharing a port, which does not work cleanly.
- **Isolation.** One dead board costs both apertures, and reflashing one
  means stopping the other. Worse, opening the port resets the board: a
  reconnection on one aperture would stop a move running on the other and
  leave its EEPROM position stale.

Pin count is *not* the reason — a Nano has plenty for both.

### ⚠️ The trap: two CH340 boards are indistinguishable

A genuine Arduino reports a unique USB serial number, so its by-id path pins
that exact board. **A CH340 clone does not.** Every one of them reports
`ID_SERIAL=1a86_USB_Serial`, so the by-id path is generic:

```
/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0
```

Two of them collide. Use the **by-path** name, which identifies the physical
socket:

```
/dev/serial/by-path/pci-0000:08:00.3-usb-0:3:1.0-port0
```

That is stable as long as the board stays in that socket — and a swapped
cable would otherwise drive the wrong aperture in silence. So **each board
carries its aperture's name in its identity line**, set by one `#define` at
the top of the sketch, and **`ExpectedIdentity` must be set on both
devices**: a mismatch is a FAULT at start-up instead of the wrong aperture
moving.

If you buy another board, prefer one whose USB chip has a real serial
number — FTDI, CP2102, or a genuine Arduino. Then by-id identifies the board
again and this whole problem goes away.

## Interface

| Property | |
|---|---|
| `SerialPort` | the port. **See the trap above**: by-path for a CH340, by-id only for a board with a real serial number |
| `ExpectedIdentity` | which aperture, e.g. `contraste`. **Set it on both devices**; empty accepts any MotorApertura board |
| `Baudrate` | 9600 |
| `MaxStepsPerMove` | 20000. The limit switches are the real protection; this catches a mistyped `MoveSteps(200000)` first |
| `StepsPerRevolution` | 200, informational only |
| `BacklashSteps` | slack in steps; a move running inwards overshoots by this and comes back. 0 disables |
| `HomeTimeout` | 180 s. Must cover the sketch's whole search |
| `PresetPositions` | the working positions, in steps, in order |
| `PresetNames` | what each one is; preset 1 is the zero flag |

| Attribute | |
|---|---|
| `Position` | steps, read-only, from the board. **INVALID** when it is not known |
| `AtHome` | the zero flag, as of the last reply |
| `AtEnd` | the far flag, as of the last reply |

| Command | |
|---|---|
| `MoveSteps(n)` | signed: **positive in, negative out** |
| `GoToPreset(n)` | preset `n`, counting from 1, arriving outwards |
| `Home()` | find the zero flag and call it 0 |
| `Settle()` | take the slack up; use before `SavePreset` |
| `SavePreset(n)` | save the position now as preset `n` |
| `SetHold(bool)` | hold the motor, or release it to turn by hand. **Moves are refused while released**, and the position needs a `Home()` afterwards |
| `Zero()` | call this spot zero, without looking for the flag |

States: `ON` idle, `MOVING` while the board is stepping, `FAULT` when the
port or the board cannot be talked to.

## Things worth knowing

- **A limit switch stopping a move is not a fault.** The state stays `ON`
  and `Status` says what happened; the board reports how far it actually
  got, and that is believed.
- **A board that answers `ERR` keeps its position.** It understood and
  declined, so every step it took is still counted — unlike silence, after
  which the position is anyone's guess. A failed `Home()` leaves the
  aperture wherever the search ended, still counted, state `ON`.
- **There is no encoder.** The position is what the board has counted since
  it was last homed or zeroed. Anything that moves the mechanism without
  going through here — a hand on the shaft, a serial terminal — puts it out
  of step with reality, and only `Home()` or `Zero()` fixes it.
- **`SetHold(False)` is visible in `Status` until it is undone**, not just
  in the reply to the command. A released motor is exactly the state in
  which the position quietly stops meaning anything. And the warning does
  not vanish when the motor is re-held: it changes to say the count needs a
  reference, until `Home()` or `Zero()` gives it one.
- **A move while the motor is released is refused**, here and by the board,
  and so is `SavePreset` — the number would be where the aperture was
  before it was let go, written into the database where it outlives the
  session that made it. See
  [ENABLE](#enable-and-whether-to-wire-it).
- **The board is asked for the hold state, not told it.** `?` reports it, so
  a serial terminal that typed `E0` during commissioning does not leave this
  server working from a stale copy.
- **A move does not block the Tango call.** At 2.4 ms a step even a modest
  move takes seconds, and a client call that blocked that long would hit the
  default 3 s Tango timeout and be reported as a failure while the aperture
  moved perfectly well. The commands hand the work to a thread and return;
  the state is `MOVING` until the board answers.
- **A second move while one is running is refused.** The board would queue it
  in its 64-byte serial buffer and run it afterwards, which is not what
  asking twice usually means.
- **A move that goes unanswered marks the position unknown**, and `Position`
  reads INVALID until `Home()` or `Zero()`. The move may or may not have
  happened; a number that is quietly wrong would be read as a measurement.
- `SavePreset` **writes a device property**, which nothing else in this
  repository does. The alternative was a memorized attribute holding JSON,
  as `AnalogInterlock` uses for `BypassState`; the property won because it
  shows up in Jive where someone would look for it. It updates the in-memory
  copy too, since a property otherwise only takes effect at `Init`.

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

### Building and flashing

⚠️ **Always pass `--build-path` and `--input-dir`.** `arduino-cli` caches the
build by sketch path, *not* by board, so compiling for the Mega and then
uploading for the Nano silently flashes **the Mega binary onto the Nano**.
It uploads cleanly, verifies, and the board then answers nothing at all. The
byte count in the verbose output is the tell: 6330 for the Nano, 7014 for
the Mega (`contraste`; the `iluminacion` build is 6332, two bytes of name
longer).

```bash
BP=/tmp/build-nano && rm -rf "$BP"
arduino-cli compile -b arduino:avr:nano:cpu=atmega328 --build-path "$BP" \
    MotorApertura/firmware/MotorApertura
arduino-cli upload -v -b arduino:avr:nano:cpu=atmega328 -p /dev/ttyUSB0 \
    --input-dir "$BP" MotorApertura/firmware/MotorApertura
```

The port is `ttyUSB`, not `ttyACM`, because the kernel driver for a CH340 is
`ch341` rather than the CDC-ACM one. Nothing auto-detects a clone: it
announces itself as a generic serial adapter, not as an Arduino, so
`arduino-cli board list` and the IDE both show the port as `Unknown` and the
board has to be named by hand. If the upload fails with
`stk500_recv(): programmer is not responding`, the board has the older
bootloader — use `cpu=atmega328old`.

For the Mega, the same with `-b arduino:avr:mega` and `-p /dev/ttyACM0`.

⚠️ **Stop the device server first** if it is running: it holds the port open
and the upload will fail. And remember that opening the port at all resets
the board.

To keep a copy of what is on the board before overwriting it:

```bash
avrdude -c arduino -p atmega328p -P /dev/ttyUSB0 -b 115200 -D \
    -U flash:r:before.hex:i
```

### Which aperture a board answers as

The name is a compile-time `#define` with `contraste` as its default, and
the other board is flashed by **passing the name on the command line**, not
by editing the sketch:

```bash
BP=/tmp/build-ilum && rm -rf "$BP"
arduino-cli compile -b arduino:avr:nano:cpu=atmega328 --build-path "$BP" \
    --build-property 'compiler.cpp.extra_flags=-DAPERTURE_NAME="iluminacion"' \
    MotorApertura/firmware/MotorApertura
arduino-cli upload -v -b arduino:avr:nano:cpu=atmega328 -p /dev/ttyUSB0 \
    --input-dir "$BP" MotorApertura/firmware/MotorApertura
```

Editing the `#define` and meaning to put it back is how the file ends up
saying `contraste` while the board in the rack answers `iluminacion` — and
this is the one value where the repository disagreeing with the hardware
defeats the check that exists to catch a swapped cable.

Check it landed before you unplug the board, either in the binary:

```bash
strings "$BP"/MotorApertura.ino.elf | grep -E 'contraste|iluminacion'
```

or by asking the board `I` once it is flashed. Then set that device's
`ExpectedIdentity` to match.

**Nano or Uno makes no difference to the firmware**: both are ATmega328P,
with the same pins free and the same 1 KB of EEPROM. Only the upload differs
— an Uno is `-b arduino:avr:uno`, and a board with the older bootloader
needs `cpu=atmega328old` at 57600.

## Testing

```bash
python3 tools/test_motorapertura.py
```

Runs against a stub serial port that answers the protocol, so no board is
contacted and nothing moves. It covers the parts that matter: that a move is
believed at the position the **board** reports rather than the one this end
expected, that a limit switch cutting a move short is reported and abandons
the rest of a multi-leg move, that an unanswered move leaves the position
INVALID while a refused one does not, that a second move and an over-long
one are refused, that backlash compensation arrives from the same side every
time, that the wrong board is not driven, and that every exchange carries a
deadline.

## Install

In `pyproject.toml`. Needs `pyserial`.
