// MotorApertura -- stepper driving a LEEM aperture, on an Arduino with a
// DRV8825 step/dir driver and two Omron EE-SX770 slot sensors as limit
// switches.
//
// Talks to the MotorApertura Tango device server. This sketch and
// ../README.md are the specification of the protocol; keep all three in
// step.
//
// Protocol: ASCII, '\n'-terminated, 8N1 at 9600. One line of reply per
// command, and for a move that line comes out when the move has FINISHED --
// which is what lets the device server know it is done.
//
//   I       -> MotorApertura 2 <name>    identity, version, which aperture
//   ?       -> POS <position> <home> <end>
//   +<n>    -> OK|STOP <moved> <position> <home> <end>    move n steps in
//   -<n>    -> OK|STOP <moved> <position> <home> <end>    move n steps out
//   H       -> OK <moved> 0 <home> <end>   home on the zero flag
//           -> ERR nohome                  flag not found within range
//   Z       -> OK 0 0 <home> <end>         call this spot zero
//   E1/E0   -> OK 0 <position> <home> <end>   driver hold on/off
//   other   -> ERR formato
//
// Every command that acts answers with the same five fields, so the device
// server has one parser. STOP instead of OK means a limit switch ended the
// move early: <moved> is then how far it actually got, which is why the
// board's position is always believed over the one the caller expected.
//
// BEWARE, two things changed in protocol version 2:
//
//   1. THE SIGN OF THE DIRECTION IS REVERSED. In version 1 a negative count
//      drove the aperture in and a positive one drove it out. Now positive
//      drives it IN, towards the end flag, and negative drives it OUT,
//      towards the zero flag. Anything that remembers version 1 step counts
//      will move the wrong way.
//   2. The unit is STEPS, not revolutions -- that was already true in
//      version 1, but Motor.ino (kept beside this one) multiplied by 200,
//      so its "+5" meant five turns.
//
// Opening the serial port resets the board, so the position cannot live in
// RAM: it is kept in EEPROM, and the identity line is printed on boot.

// ------------------------------------------------------- which aperture --
// There are two of these, contrast and illumination, on two identical CH340
// boards. Identical boards report an identical USB serial number, so the
// port name cannot tell them apart and a swapped cable would otherwise
// drive the wrong aperture silently. The name goes in the identity line and
// the device server refuses a board whose name is not the one it expects.
//
// DO NOT EDIT THIS TO FLASH THE OTHER BOARD. Pass the name on the command
// line instead, so that what is in the repository never disagrees with
// what is on a board:
//
//   arduino-cli compile ... \
//     --build-property 'compiler.cpp.extra_flags=-DAPERTURE_NAME="iluminacion"'
//
// Editing it here and meaning to put it back is how the file ends up
// saying "contraste" while the board in the rack answers "iluminacion".
#ifndef APERTURE_NAME
#define APERTURE_NAME "contraste"
#endif
#define FW_VERSION    2

// --------------------------------------------------------------- pins --
// Getting a pin wrong is silent: digitalWrite() on a pin that does not
// exist compiles and then does nothing, so the motor simply never moves.
#if defined(__AVR_ATmega2560__)
// Arduino Mega 2560. 2 and 3 are external-interrupt pins here too.
#define dirPin     31
#define stepPin    33
#define enablePin  35
#define homePin     2
#define endPin      3
#else
// Any ATmega328P board -- Nano or Uno, which take the same pins here --
// going only up to D13. D0 and D1 are the USB serial, D13 carries the
// on-board LED and is toggled by the bootloader, and on a Nano A6/A7 are
// analogue inputs only and cannot drive anything.
// D2 and D3 take the limit switches because they are the only pins on this
// chip with an external interrupt -- not used as interrupts today, since
// polling the pin between steps is plenty at 2.4 ms a step, but that is
// where a hard stop would have to go.
#define dirPin      4
#define stepPin     5
#define enablePin   6
#define homePin     2
#define endPin      3
#endif

// Which level on DIR drives the aperture IN. Reversed from version 1 of
// this protocol, which is the whole of change (1) in the header above.
#define DIR_IN   HIGH
#define DIR_OUT  LOW

// The DRV8825's ENABLE is active LOW, and has an internal pull-down, so a
// pin left floating means "enabled". Driving it explicitly keeps that the
// default -- the motor holds the aperture where it is between moves, as it
// always has -- while making it possible to let go, which is what you want
// when the mechanism is being worked on by hand.
#define DRIVER_ON   LOW
#define DRIVER_OFF  HIGH

// Omron EE-SX770: NPN open collector, and Dark-ON, so the output transistor
// conducts when the slot is BLOCKED. With the internal pull-up that makes a
// blocked slot read LOW. An unwired pin reads HIGH, i.e. "not at the
// switch", so the sketch is safe to run before the sensors are fitted.
#define SWITCH_BLOCKED LOW

// Full step on this driver today. Informational only -- nothing here
// divides by it -- but worth keeping in step with the DRV8825's microstep
// jumpers if they are ever changed.
#define stepsPerRevolution 200

// Half-period of the step pulse. 1200 us each way is 2.4 ms per step, which
// is what the original sketch used; the mechanism is known to cope with it.
#define stepHalfPeriodUs     1200
// The second, slow approach to the home flag. Slower means the flag is
// caught within fewer steps of where it really is.
#define homeSlowHalfPeriodUs 4000

// How far homing will search before giving up, and how far it retreats
// between the fast and the slow approach.
#define homeSearchMaxSteps 40000
#define homeBackoffSteps     400

// ---------------------------------------------------------------- EEPROM --
// The position must survive both a reset (every time the port is opened)
// and a power cut, so it goes in EEPROM. Written ONCE PER MOVE, never per
// step.
//
// Writing it always to the same cell would wear that cell out: the AVR is
// rated 100,000 write cycles, which at 100 moves a day is about four years.
// So the records rotate through a ring of slots, and the live one is
// whichever carries the highest sequence number. A blank cell reads 0xFF,
// so seq == 0xFFFFFFFF means "never written" and must not win the scan.

#include <EEPROM.h>

#define SLOT_SIZE  8            // uint32 seq + int32 position
// Sized from the chip, not written down: the Mega 2560 has 4096 bytes of
// EEPROM and a Nano 1024, so a fixed 512 slots would have run four times
// off the end of a Nano and corrupted the position in silence.
//   Mega 2560 -> 512 slots, over 51 million moves
//   Nano      -> 128 slots, nearly 13 million
#define SLOT_COUNT ((E2END + 1) / SLOT_SIZE)
// If a future chip's EEPROM is not a whole number of slots, the last bytes
// would go unused and the arithmetic above would quietly stop describing
// what runs. Caught at compile time instead.
static_assert(SLOT_COUNT * SLOT_SIZE == E2END + 1,
              "the ring must fill the EEPROM exactly");
#define SEQ_EMPTY  0xFFFFFFFFUL

long position = 0;
unsigned long sequence = 0;
int slot = -1;                  // slot holding the live record

void positionLoad() {
  unsigned long best = 0;
  bool found = false;
  for (int i = 0; i < SLOT_COUNT; i++) {
    unsigned long seq;
    EEPROM.get(i * SLOT_SIZE, seq);
    if (seq == SEQ_EMPTY) continue;           // never written
    if (!found || seq > best) {
      long pos;
      EEPROM.get(i * SLOT_SIZE + 4, pos);
      best = seq;
      position = pos;
      slot = i;
      found = true;
    }
  }
  if (!found) {                 // first run on a blank board
    position = 0;
    sequence = 0;
    slot = -1;
  } else {
    sequence = best;
  }
}

void positionSave() {
  slot = (slot + 1) % SLOT_COUNT;
  sequence++;
  // EEPROM.put is update-based: bytes that do not change are not written.
  EEPROM.put(slot * SLOT_SIZE, sequence);
  EEPROM.put(slot * SLOT_SIZE + 4, position);
}

// ------------------------------------------------------ limit switches --

bool atHome() { return digitalRead(homePin) == SWITCH_BLOCKED; }
bool atEnd()  { return digitalRead(endPin)  == SWITCH_BLOCKED; }

// A switch only blocks motion TOWARDS itself. Moving away from one that is
// already made has to stay possible, or there would be no way off it.
bool blocked(bool movingIn) { return movingIn ? atEnd() : atHome(); }

// ------------------------------------------------------------------ move --

// Steps the motor, watching the limit switch it is heading for, and returns
// how far it actually went. Does NOT touch the EEPROM: homing makes several
// of these and only the final position is worth a write.
long stepMotor(long steps, unsigned int halfPeriodUs, bool *limited) {
  *limited = false;
  if (steps == 0) return 0;
  bool movingIn = steps > 0;
  long n = movingIn ? steps : -steps;
  digitalWrite(dirPin, movingIn ? DIR_IN : DIR_OUT);
  // The DRV8825 wants the direction settled before the first step edge.
  delayMicroseconds(10);
  long moved = 0;
  for (long i = 0; i < n; i++) {
    // Checked BEFORE the step, so it never takes one more into the flag.
    if (blocked(movingIn)) { *limited = true; break; }
    digitalWrite(stepPin, HIGH);
    delayMicroseconds(halfPeriodUs);
    digitalWrite(stepPin, LOW);
    delayMicroseconds(halfPeriodUs);
    moved += movingIn ? 1 : -1;
  }
  position += moved;
  return moved;
}

// ----------------------------------------------------------------- reply --

void printReply(const char *tag, long moved) {
  Serial.print(tag);
  Serial.print(' ');
  Serial.print(moved);
  Serial.print(' ');
  Serial.print(position);
  Serial.print(' ');
  Serial.print(atHome() ? 1 : 0);
  Serial.print(' ');
  Serial.println(atEnd() ? 1 : 0);
}

void printIdentity() {
  Serial.print("MotorApertura ");
  Serial.print(FW_VERSION);
  Serial.print(' ');
  Serial.println(APERTURE_NAME);
}

// ------------------------------------------------------------------ home --

// Finds the zero flag and calls it 0.
//
// The flag is approached twice and ALWAYS FROM THE SAME SIDE, from inside
// moving out. That is what makes zero repeatable on a mechanism with
// backlash: the gear train is loaded the same way every time, so the slack
// is always taken up in the same direction and does not land in the answer.
// The second approach is slow, so the flag is caught within a few steps of
// where it really is -- the sensor itself repeats to 0.025 mm.
bool doHome(long *movedTotal) {
  bool limited;
  long moved = 0;

  // If it is sitting on the flag already, come off it first: the search
  // below looks for the flag going from clear to blocked.
  if (atHome()) {
    moved += stepMotor(homeBackoffSteps, stepHalfPeriodUs, &limited);
    if (atHome()) { *movedTotal = moved; return false; }  // never came off
  }

  // Fast approach: out, until the flag is found.
  moved += stepMotor(-homeSearchMaxSteps, stepHalfPeriodUs, &limited);
  if (!limited || !atHome()) { *movedTotal = moved; return false; }

  // Retreat clear of the flag, then approach it again slowly.
  moved += stepMotor(homeBackoffSteps, stepHalfPeriodUs, &limited);
  if (atHome()) { *movedTotal = moved; return false; }    // never came off
  moved += stepMotor(-homeBackoffSteps * 4, homeSlowHalfPeriodUs, &limited);
  if (!limited || !atHome()) { *movedTotal = moved; return false; }

  *movedTotal = moved;
  return true;
}

// ----------------------------------------------------------------- setup --

void setup() {
  pinMode(stepPin, OUTPUT);
  pinMode(dirPin, OUTPUT);
  pinMode(enablePin, OUTPUT);
  digitalWrite(stepPin, LOW);
  // Enabled on boot, which is what a floating ENABLE did before this pin
  // was driven at all: the motor holds the aperture where it is.
  digitalWrite(enablePin, DRIVER_ON);
  // The EE-SX770 is an open-collector output and needs a pull-up. The
  // internal one works; an external 4k7-10k at the board is better with a
  // couple of metres of cable running beside a switching motor driver.
  pinMode(homePin, INPUT_PULLUP);
  pinMode(endPin, INPUT_PULLUP);
  positionLoad();
  Serial.begin(9600);
  printIdentity();
}

void loop() {
  if (Serial.available() <= 0) return;

  String input = Serial.readStringUntil('\n');
  input.trim();
  if (input.length() == 0) return;

  char c = input.charAt(0);

  if (c == 'I') {
    printIdentity();
    return;
  }
  if (c == '?') {
    Serial.print("POS ");
    Serial.print(position);
    Serial.print(' ');
    Serial.print(atHome() ? 1 : 0);
    Serial.print(' ');
    Serial.println(atEnd() ? 1 : 0);
    return;
  }
  if (c == 'Z') {
    position = 0;
    positionSave();
    printReply("OK", 0);
    return;
  }
  if (c == 'E') {
    if (input.length() != 2 ||
        (input.charAt(1) != '0' && input.charAt(1) != '1')) {
      Serial.println("ERR formato");
      return;
    }
    digitalWrite(enablePin,
                 input.charAt(1) == '1' ? DRIVER_ON : DRIVER_OFF);
    printReply("OK", 0);
    return;
  }
  if (c == 'H') {
    long moved = 0;
    bool ok = doHome(&moved);
    if (!ok) {
      // The position is wherever the search left it, and still counted, so
      // it stays usable; only the attempt failed.
      positionSave();
      Serial.println("ERR nohome");
      return;
    }
    position = 0;
    positionSave();
    printReply("OK", moved);
    return;
  }

  if (c == '+' || c == '-') {
    String rest = input.substring(1);
    // toInt() returns 0 for anything it cannot parse, which would silently
    // turn a typo into a no-op. Check the digits ourselves instead.
    if (rest.length() == 0) { Serial.println("ERR formato"); return; }
    for (unsigned int i = 0; i < rest.length(); i++) {
      if (!isDigit(rest.charAt(i))) { Serial.println("ERR formato"); return; }
    }
    long steps = rest.toInt();
    if (c == '-') steps = -steps;
    bool limited;
    long moved = stepMotor(steps, stepHalfPeriodUs, &limited);
    positionSave();             // once per move, not per step
    printReply(limited ? "STOP" : "OK", moved);
    return;
  }

  Serial.println("ERR formato");
}
