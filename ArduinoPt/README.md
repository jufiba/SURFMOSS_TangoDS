# ArduinoPt

Reads one **Pt100 / Pt1000 RTD** through an Arduino with a resistance-to-digital
module. On the sputtering rig it is the sample-plate temperature. Home-made
hardware, no vendor manual.

Runs on **sputtering** (`sputtering.labo`), server `ArduinoPt/1`, device
`sputtering/measurement/temperature`.

## The serial protocol

ASCII, `\n`-terminated, 8N1 at 9600. One command:

| Sent | Reply | Meaning |
|---|---|---|
| `*PT\n` | a float | temperature, °C |
| | `Fault` | the module is up but no RTD is connected |
| | *(empty line)* | no board answering |

**Two delays matter** (measured 31-dic-2026). Opening the port resets the
Arduino, and a question sent while it restarts is lost: wait 3 s. After that it
answers once per turn of its loop, which takes up to 2.6 s, so a one-second
timeout, as in `ArduinoMotor`, would never see a reply.

## Interface

- Property `SerialPort` (default `/dev/ttyS0`).
- Attribute `Temperature` (double, °C). Without a reading it is **INVALID** and
  the device goes `FAULT` with the reason: no reply, no RTD (`Fault`), a line
  that is not a number, or the port gone. The next good reading sets it `ON`.

If the USB adapter goes away, each read tries to open the port again; once it
is back, the device recovers by itself about 3 s later. State only changes when
somebody reads `Temperature`.

`init_device` waits for the board and asks up to three times, so a start takes
3 to 6 s, and about 15 s if nothing answers. An `Init` from Jive can therefore
report a client timeout and still finish well.

## Registration

Server `ArduinoPt/1`, device `sputtering/measurement/temperature`, host
sputtering. `SerialPort` = the Arduino's `by-path` name.

## Install

In `pyproject.toml`; needs `pyserial`. No reconnect thread: the retry is done
by the reads. Tests, without hardware: `tools/test_arduinopt.py`.
