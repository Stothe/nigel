// Nigel ESP32 Production — WiFi TCP Motor Controller + Beak Timeline
// WiFi station + TCP server on port 5000
//
// Protocol (newline-terminated over TCP or USB serial):
//   ping                → OK: pong
//   status              → OK: WiFi=<ip> uptime=<s> clients=<n>
//   motor1:<dir>:<spd>  → OK: motor1 <dir> <spd>      (body motor)
//   motor2:<dir>:<spd>  → OK: motor2 <dir> <spd>      (head: beak/eyes)
//   stop                → OK: stopped (also aborts any beak timeline)
//
// Beak timeline — the fix for beak/audio sync drift:
//   beak:clear          → discard the loaded timeline
//   beak:add:<ms>,<ms>… → append transition times (ms from playback start,
//                         ascending; beak starts CLOSED, each time toggles)
//   beak:addp:<ms>:<pwm>,… → same, with an explicit PWM per event for
//                         amplitude-proportional drive (0 = closed)
//   beak:play[:<ms>]    → start the timeline now, or after <ms> of lead-in
//   beak:stop           → abort and close the beak
//   beak:status         → OK: beak events=<n> playing=<yes|no> level=<pwm> …
//   beak:pwm:<n>        → full-gape PWM for binary mode (0-255, default 255)
//
// Limit switches — characterizing the body switch (mechanism not yet known):
//   limit:status        → OK: body=<open|closed> raw=<0|1> pin=<n> edges=<n> …
//   limit:raw           → undebounced sample, for spotting contact chatter
//   limit:adc           → analogRead + mV; mid-scale means resistor divider,
//                         rails mean a plain dry contact
//   limit:trace         → raw edge ring, oldest first, as "+<us>:<level>"
//   limit:reset         → zero the edge count and trace
//   limit:debounce:<ms> → debounce window (0-250, default 5)
//   limit:home[:<pwm>[:<timeout_ms>]]
//                       → run forward until the index, then stop. Non-blocking;
//                         poll body:odo for home_result. Times out rather than
//                         running forever if the switch never fires.
//
// Body cam positioning — the host owns phase, this side owns the clock:
//   body:odo            → OK: index=<n> since_index_ms=<ms> fwd_ms=<ms>
//                             bwd_ms=<ms> m1=<dir> pwm=<n> homing=<yes|no>
//                             home_result=<none|found|timeout|aborted> …
//   body:run:<dir>:<pwm>:<ms>
//                       → precisely timed run that stops itself
//   body:abort          → stop motor1 and cancel any homing or timed run
//
// Eyes — motor2 BACKWARD; one run both opens and closes. The switch rests
// CLOSED, so the cycle waits for it to OPEN and then CLOSE again:
//   eye:cycle[:<pwm>[:<timeout_ms>]]
//                       → one full lid cycle, stopping on the re-close.
//                         Non-blocking; poll eye:status for result.
//   eye:status          → OK: eye=<open|closed> phase=<idle|wait_open|wait_close>
//                             result=<none|done|timeout|aborted> cycle_ms=<n> …
//   eye:close[:<pwm>[:<timeout_ms>[:<overdrive_ms>]]]
//                       → run the lids to the CLOSED contact and hold there.
//                         Needs the GPIO 25 switch; the cam holds unpowered.
//                         overdrive_ms (0-400) keeps driving that long past
//                         the contact — the leaf switch fires early, so the
//                         bare contact pose is a squint, not fully closed.
//   eye:open[:<pwm>[:<timeout_ms>]]
//                       → run the lids to the OPEN (rest) contact. Works from
//                         any position, so it is the way to re-reference.
//   eye:squint[:<pwm>[:<timeout_ms>]]
//                       → SWITCH-REFERENCED partial close: run until the
//                         closed contact triggers, keep going until it is no
//                         longer detected, stop and hold. (The old timed
//                         eye:squint:<ms> form is gone — duration could
//                         never guarantee a pose.)
//   eye:stop            → abort a running cycle
//   eye:trace / eye:reset / eye:debounce:<ms>   → same instruments as limit:
//
// PROPORTIONAL DRIVE: the beak returns on a spring, so PWM acts as an
// amplitude control — motor torque versus spring force settles at a position.
// Louder audio can therefore open the beak further rather than every syllable
// slamming to full gape. Internally both modes share one array of (time, level)
// events and one runner; binary mode just alternates full-gape and 0.
//
// WHY A TIMELINE: the host used to send one motor command per envelope
// transition during playback, each waiting for a TCP round trip. When a round
// trip outlasted the gap to the next transition the loop fell behind and never
// caught up — drift that compounded over long utterances, plus bursts of
// flapping as it tried to catch up. Now the host uploads the whole timeline
// ahead of time (no timing pressure) and sends ONE timing-critical message,
// "beak:play". The ESP32 runs the schedule off its own millis(), so a late or
// jittery loop iteration simply fast-forwards to the correct state instead of
// replaying a queue of stale commands.

#include <WiFi.h>
#include <WiFiClient.h>
#include <ESPmDNS.h>
#include <soc/gpio_struct.h>   // GPIO.out_w1tc — direct, IRAM-safe pin clear from the eye ISR

// ── Board identity ──────────────────────────────────────────────────────────
// Hostnames belong to BOARDS, not to roles. Board #1 (MAC a4:f0:0f:83:99:00)
// is "esp-1"; board #2 is "esp-2". They keep those names wherever they are
// installed, so the number tells you nothing about which bird is live:
//
//   since 2026-08-01:  esp-1 = PRODUCTION bird     esp-2 = bench board
//   before that:       esp-1 = bench board          esp-2 = production bird
//
// Flashing the wrong name puts two boards on the same mDNS record, which
// fails in a way that looks like flaky WiFi. Override per-flash rather than
// editing this line, so the default can never follow a stale checkout onto
// the wrong board:
//
//   arduino-cli compile --build-property \
//       "compiler.cpp.extra_flags=-DBOARD_HOSTNAME=\"esp-2\"" ...
//
#ifndef BOARD_HOSTNAME
#define BOARD_HOSTNAME "esp-1"
#endif

// ── WiFi credentials ───────────────────────────────────────────────────────
// Live in secrets.h, which is gitignored — see secrets.h.example. They were
// literals here until 2026-08-01, which put the PSK in every checkout and in
// the history. If the compile stops at the #error below, you have not made
// your copy yet:
//
//     cp secrets.h.example secrets.h   # then fill it in
//
#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "secrets.h missing — copy secrets.h.example to secrets.h and fill it in"
#endif

const char* WIFI_SSID = NIGEL_WIFI_SSID;
const char* WIFI_PASS = NIGEL_WIFI_PASS;

// ── Motor pins (TB6612) ────────────────────────────────────────────────────
// ⚠️ NAMING WARNING: these HEAD_/BODY_ names are historical and MISLEADING.
// The daemon (nigel_api) uses them the other way around:
//     motor1 (HEAD_* pins) → _body_shift()          = the BODY motor
//     motor2 (BODY_* pins) → _do_blink(),            = the HEAD motor
//                            _beak_twitch(),           (beak forward,
//                            audio.py beak sync         eyes backward)
// Don't rename the pins (the daemon's motor1/motor2 protocol is what's wired
// and deployed) — use the BEAK_* aliases below when you mean the beak.
#define HEAD_IN1  16
#define HEAD_IN2  17
#define HEAD_PWM  4
#define BODY_IN1  18
#define BODY_IN2  19
#define BODY_PWM  21
#define STBY_PIN  23

// The beak/eyes motor is motor2 — forward opens the beak, backward blinks.
#define BEAK_IN1  BODY_IN1
#define BEAK_IN2  BODY_IN2
#define BEAK_PWM  BODY_PWM

// ── Limit switches ─────────────────────────────────────────────────────────
// Body-movement switch, the first of Squawkers McCaw's original position
// switches to be wired up.
//
// MEASURED on the bench, Jul 26 2026 (dev bird, board esp-1 — that bird was
// promoted to production on 2026-08-01, so these numbers describe the LIVE
// mechanism now, not the bench one) — it is a
// NORMALLY-OPEN MOMENTARY CAM PULSE, one closure per cam revolution. A home
// index, not an end-of-travel limit:
//     PWM 180 → closed ~62ms, revolution ~3.78s
//     PWM 120 → closed ~97ms, revolution ~6.26s
//   Duty closed ~1.6% at either speed; contact bounce 3-154us.
// Confirmed mechanical rather than motor noise: dropping the speed stretched
// BOTH the closure and the period by the same ~1.6x, the period repeats to
// within 0.75%, and driving the motor with this lead unplugged produced zero
// edges. Full write-up in docs/electronics/SQUAWKERS_LIMIT_SWITCH_INTEL.md.
//
// Two consequences worth remembering before touching this code:
//   • At 1.6% duty, polling digitalRead() in a loop MISSES the closure ~98% of
//     the time. Catch the edge with the ISR; don't "simplify" it to a poll.
//   • Nothing mechanically stops the motor at the index, so any run-until-edge
//     homing loop needs a timeout or a failed switch means a motor that never
//     stops.
//
// WHY GPIO 33 — every existing pin (4, 16-19, 21, 23) is on the DevKit's
// right-hand header, so the whole left header is free and physically away
// from the motor wiring. Within that side, 33:
//   • has an internal pull-up — GPIO 34/35/36/39 are input-only with NONE
//   • is not a strapping pin — unlike 0, 2, 12, 15, it can't upset boot mode
//   • doesn't glitch at boot — unlike 14, which pulses as it comes up
//   • is ADC1_CH5, so if the switch turns out to be a resistor divider rather
//     than a dry contact, `limit:adc` reads it WITHOUT rewiring. ADC1 also
//     keeps working while WiFi is up; ADC2 (GPIO 25/26/27) does not.
//
// ⚠️ WIRING: dry contact between GPIO 33 and GND only. With INPUT_PULLUP,
// open reads HIGH and closed reads LOW. Do NOT feed the original harness's
// 5V into this pin — verify with a meter before connecting. See
// docs/electronics/SQUAWKERS_LIMIT_SWITCH_INTEL.md.
#define BODY_LIMIT_PIN 33

// ── Eye switch ─────────────────────────────────────────────────────────────
// The eyelid mechanism is motor2 BACKWARD, and one run both opens and closes
// the eyes — it is a cam cycle, not a two-direction actuator.
//
// ⚠ THIS SWITCH IS THE OPPOSITE SENSE TO THE BODY INDEX. The body switch rests
// OPEN and pulses closed as the cam lobe passes. The eye switch rests CLOSED,
// OPENS as the cam leaves the rest position, and CLOSES again on arrival. So a
// "run until the switch closes" loop would stop instantly on the resting state
// and never move. The cycle primitive therefore waits for OPEN first, then for
// CLOSE — see eyeTask().
//
// Wiring: dry contact between GPIO 32 and GND, same as the body switch. With
// INPUT_PULLUP, closed reads LOW and open reads HIGH.
//
// GPIO 32 for the same reasons as 33: internal pull-up (34-39 have none), not a
// strapping pin, no boot glitch, and ADC1 so it survives WiFi if it ever turns
// out to be a divider rather than a contact.
#define EYE_SWITCH_PIN 32
// Its own ring size rather than borrowing the limit switch's: the two switches
// are independent, and coupling them would mean this block could not be moved
// without breaking that one.
#define EYE_TRACE_MAX 64
#define EYE_TIMEOUT_DEFAULT_MS 6000
#define EYE_TIMEOUT_MAX_MS     20000

volatile uint32_t eyeTraceUs[EYE_TRACE_MAX];
volatile uint8_t  eyeTraceLvl[EYE_TRACE_MAX];
volatile uint16_t eyeTraceHead = 0;
volatile uint32_t eyeEdgeCount = 0;

// MEASURED on the bench, Jul 27 2026, PWM 190: the eye switch rests OPEN and
// emits a closure SHORTER THAN 3ms once every ~143ms (min 141, med 143, max
// 150 over nine intervals). It is a brief momentary pulse like the body index,
// NOT a normally-closed contact that opens and re-closes.
//
// That distinction broke the first implementation completely. A 5ms debounce
// makes a sub-3ms pulse invisible — the debounced level never reaches LOW — so
// a state machine waiting on the debounced state waits forever. It was not
// mistuned; it could not fire at all.
//
// Pulses are therefore counted in the ISR, where debounce cannot hide them.
// Edges arriving more than EYE_PULSE_GAP_US after the previous one start a new
// pulse; anything closer is contact bounce within the same one.
#define EYE_PULSE_GAP_US 20000
#define EYE_BLINK_PWM_MAX 180
volatile uint32_t eyePulseCount = 0;      // contacts on the OPEN switch
volatile uint32_t eyeLastEdgeUs = 0;

// ── Second eye switch: lids CLOSED ────────────────────────────────────────
//
// GPIO 25, chosen off the free list below for the same reasons as 32 and 33:
// internal pull-up, not a strapping pin, no boot glitch.
//
// One switch could only say "a cycle finished". It fires once per complete lid
// revolution, so between contacts the cam position was unknowable, and that
// single fact caused every open problem here: a squint stayed partial or did
// not depending on where the cam happened to start, and a blink count could be
// wrong with no way to tell.
//
// A second contact at the closed position turns one reference per cycle into
// two. That buys three things:
//
//   * Lids can be PARKED CLOSED. Previously impossible — a blink always ran
//     back to rest, so there was no way to hold the eyes shut. The cam holds
//     position unpowered, so seeking this contact and stopping holds closed
//     indefinitely.
//   * A squint can be timed from a known contact rather than from wherever the
//     cam happened to be, which is what makes it repeatable.
//   * Cycles can be counted by ALTERNATION instead of by raw pulses. See
//     eyeIsr — this is a real test of the overshoot hypothesis, not a guess.
// Source of the signal: the 6-wire connector running from the head down the
// LEFT side of the body goes directly to the eye switches — pin 1 open, pin 2
// closed, pin 6 common ground. Traced on the out-of-service production bird,
// Jul 28 2026; not published anywhere else that we could find.
//
// Both switches share the pin 6 return, so on a bird still using the factory
// harness a break there disables BOTH at once and looks exactly like two
// unwired switches — an INPUT_PULLUP idles HIGH whether the switch is absent,
// disconnected, or merely at rest. If this pin never fires there, check that
// ground before suspecting the switch.
//
// The dev bird bypasses the harness: its switches were pulled out of it and run
// straight to the ESP32, so that failure mode does not apply on the bench.
#define EYE_CLOSED_PIN 25
volatile uint32_t eyeClosedCount = 0;
volatile uint32_t eyeClosedLastEdgeUs = 0;

// Raw edge trace for the closed switch — every CHANGE edge, no pulse
// grouping. The grouped eyeClosedCount answers "how many contacts"; this
// answers WHERE the contact zone is: entry/release timing and dwell length,
// which is what a full-close primitive has to be designed against.
volatile uint32_t eyeClosedEdgeCount = 0;
volatile uint32_t eyeClosedTraceUs[EYE_TRACE_MAX];
volatile uint8_t  eyeClosedTraceLvl[EYE_TRACE_MAX];
volatile uint16_t eyeClosedTraceHead = 0;

// eye:close overdrive — keep driving this many ms past the closed-contact
// fire before stopping. The leaf switch contacts EARLY (traced 2026-07-31:
// one ~6 ms momentary burst per cycle, well before the lids look shut), so
// stopping on the contact parks a squint. The motor never stops in between,
// so stiction — which eats short restarts entirely at seek PWM — never
// enters. 0 = stop on the contact (previous behaviour).
volatile uint32_t eyeOverdriveMs = 0;
volatile uint32_t eyeOverdriveAtUs = 0;   // micros() when the contact fired

// eye:squint seek mode: ride through the closed-contact burst and stop when
// the line goes quiet — "triggered, then no longer detected". Shares the
// don't-cut-in-ISR path with overdrive; the loop's stop condition differs.
volatile bool eyeSquintSeek = false;

// Whether the closed switch has EVER fired. Until it does, this firmware
// cannot tell an unwired pin from a wired one — an unconnected INPUT_PULLUP
// idles HIGH and simply never interrupts. So every behaviour that depends on
// the second switch degrades to the old single-switch behaviour while this is
// false, and upgrades itself the first time a contact arrives. That keeps one
// binary working on a bird mid-solder, which is exactly the situation here.
volatile bool eyeClosedSeen = false;

// Which switch fired most recently, and how many full alternations we have
// seen. A genuine lid cycle must touch open, then closed, then open — so a
// contact that fragments into two pulse groups shows up as two hits on the
// SAME switch with no closed contact between them, and does not advance the
// cycle count. That is precisely the failure the PWM cap was guarding against.
#define SW_NONE   0
#define SW_OPEN   1
#define SW_CLOSED 2
volatile uint8_t  eyeLastSwitch = SW_NONE;
volatile uint32_t eyeCycleCount = 0;

// Set while a blink is counting, so the ISR knows to cut the motor the instant
// the target pulse lands. Stopping from eyeTask() instead OVERSHOT: at PWM 255
// pulses arrive ~56ms apart, and a request for 2 reliably produced 3 because
// another pulse arrived before the next loop iteration cut power. At PWM 190
// and below the gap is wide enough to hide the problem, which is exactly why it
// would have surfaced later, mid-performance, at the fast end.
// What the ISR should stop on. A single boolean was enough with one switch;
// with two there are four distinct things worth waiting for.
//   ARM_CYCLES — n full open->closed->open alternations (a blink)
//   ARM_OPEN   — the next contact on the open switch
//   ARM_CLOSED — the next contact on the closed switch (park the lids shut)
//   ARM_ANY    — whichever contact arrives first (bounds a squint)
enum EyeArm : uint8_t { ARM_OFF, ARM_CYCLES, ARM_OPEN, ARM_CLOSED, ARM_ANY };
volatile EyeArm   eyeArm = ARM_OFF;
volatile uint32_t eyeArmAt = 0;        // target count, meaning set by the mode
volatile uint8_t  eyeStoppedBy = SW_NONE;

int eyeState       = HIGH;   // debounced level
int eyeRawLast     = HIGH;
unsigned long eyeRawChangedMs = 0;
unsigned long eyeStateChangedMs = 0;
int eyeDebounceMs  = 5;      // same basis as the body switch

// Cycle state machine. Deliberately non-blocking: a cycle can take seconds and
// blocking here would stall the beak timeline and every TCP client, which is
// the mistake the beak timeline exists to avoid.
// EYE_RUNNING counts switch pulses (a full blink); EYE_TIMED runs for a fixed
// duration instead. The distinction is the whole difference between a blink and
// a squint: a squint is a PARTIAL lid movement, so it cannot be defined by a
// pulse — the pulse only arrives at the end of a complete cycle.
//
// Found by accident. Several single blinks came back at 45-59ms because the cam
// happened to sit near the contact, and those short runs read as a squint rather
// than a blink.
enum EyePhase { EYE_IDLE, EYE_RUNNING, EYE_TIMED, EYE_SEEK };
EyePhase eyePhase = EYE_IDLE;
unsigned long eyeStartMs = 0, eyeTimeoutMs = 0;
uint32_t eyeTargetPulses = 0;     // absolute pulse count to stop at
unsigned long eyeRunUntilMs = 0;  // EYE_TIMED stop time
int eyeWantPulses = 0;            // how many were requested, for reporting
int eyeCyclePwm = 0;
const char* eyeResult = "none";   // none|done|squint|rest|closed|timeout|aborted
unsigned long eyeCycleMs = 0;

// Next free pins for the switches still to come: 26, 27, 13.
// Avoid 12 (strapping) and 34-39 (no pull-up).

// Transitions are captured by an ISR, not polled. loop() can stall for
// milliseconds servicing WiFi and TCP, which is more than long enough to miss
// a short cam pulse — the exact signal we are trying to characterize.
#define LIMIT_TRACE_MAX 64
volatile uint32_t limitTraceUs[LIMIT_TRACE_MAX];   // micros() at the edge
volatile uint8_t  limitTraceLvl[LIMIT_TRACE_MAX];  // pin level after the edge
volatile uint16_t limitTraceHead = 0;              // next write slot
volatile uint32_t limitEdgeCount = 0;              // total edges since reset
volatile uint32_t limitLastUs    = 0;              // micros() of the last edge

// Debounced logical state, derived in loop(). Kept separate from the trace on
// purpose: the trace stays RAW so contact chatter stays visible instead of
// being silently filtered into a clean-looking signal.
int limitState       = HIGH;   // debounced level
int limitRawLast     = HIGH;   // last raw sample
unsigned long limitRawChangedMs = 0;
unsigned long limitStateChangedMs = 0;
// 5ms: 30x margin over the worst bounce measured (154us), and ~8x headroom
// under the shortest closure (62ms at PWM 180). Above roughly 20ms it starts
// eating real closures at speed.
int limitDebounceMs  = 5;

// ── Body cam odometry and automation (motor1) ──────────────────────────────
// The firmware deliberately does NOT compute cam phase. Phase requires the
// revolution period, which changes with PWM and direction and is per-bird
// calibration data living in the host's config. So this side reports raw
// mechanical odometry — how many milliseconds motor1 has run in each direction
// since the last index pulse — and executes precisely-timed runs. The host owns
// the arithmetic and the pose names. Same split as the beak timeline: the host
// decides, the ESP32 keeps the clock.
#define INDEX_LED_PIN 2        // onboard LED on DevKit v1; visual sync marker
// 150ms ≈ 4.5 frames at 30fps. 50ms was tried first and is a trap: at ~1.5
// frames it can straddle two frames and read as a dim smear, or land mid
// exposure and barely register. Still only ~4% of a revolution, so there is no
// ambiguity about which index a flash marks. Measure from the FIRST frame the
// flash appears in — a longer flash costs no timing precision.
#define INDEX_LED_MS  150
#define HOME_TIMEOUT_DEFAULT_MS 20000
#define HOME_TIMEOUT_MAX_MS     60000

int m1Dir = 0;                 // +1 forward, -1 backward, 0 stopped
int m1Pwm = 0;
unsigned long m1SinceMs = 0;   // when the current motor1 state began
unsigned long odoFwdMs = 0;    // motor1 on-time since the last index...
unsigned long odoBwdMs = 0;    // ...split by direction, because the cam
                               // engages a different actuator each way
unsigned long indexCount = 0;
unsigned long indexAtMs  = 0;
unsigned long ledOffAtMs = 0;

bool homing = false;
unsigned long homeStartMs = 0, homeTimeoutMs = 0, homeTargetIndex = 0;
const char* homeResult = "none";   // none | found | timeout | aborted

// How long the last successful home actually took, timed on the ESP32's own
// clock. This is the instrument for measuring motor coast: park at phase p, then
// home, and the shortfall of homeDurMs against (1-p)*period is how far the cam
// overran when it stopped. Host-side polling is ~600ms granular — far too coarse
// to see a coast of tens of milliseconds.
unsigned long homeDurMs = 0;

bool timedRun = false;
unsigned long runUntilMs = 0;

// IRAM_ATTR: the ISR must not live in flash, or it faults if it fires while a
// flash operation is in progress. Keep it to the bare minimum — timestamp the
// edge into the ring and return; all interpretation happens in loop().
// Cut the lid motor from interrupt context. Direct register writes — IRAM-safe,
// unlike analogWrite/digitalWrite.
//
// SHORT BRAKE: both inputs HIGH. The brake was tried once before against the
// overshoot and appeared to do nothing, so it was reverted and momentum was
// written off as the cause. That conclusion was WRONG, and the reason is worth
// keeping: the experiment scored itself on raw open-switch pulse counts, and
// those vary run to run for one identical lid cycle (measured 1,2,1,1 across
// four single blinks). The metric could not have detected an improvement, so
// "no improvement" meant nothing.
//
// With alternation counting the metric is stable, and the picture changed: at
// PWM 140 a single blink is exactly 1 every time, while at 255 it is reliably
// one OVER (asked 1/3/5, got 2/4/6). Speed-dependent overshoot with an exact
// low-speed case is momentum, so the motor has to resist rather than be let go.
static inline void IRAM_ATTR eyeCut(uint8_t by) {
  GPIO.out_w1ts = (1UL << BEAK_IN1) | (1UL << BEAK_IN2);
  eyeArm = ARM_OFF;
  eyeStoppedBy = by;
}

void IRAM_ATTR eyeIsr() {
  uint32_t now = micros();
  if (eyeLastEdgeUs == 0 || (now - eyeLastEdgeUs) > EYE_PULSE_GAP_US) {
    eyePulseCount++;
    // A cycle completes only on the way back to open, and only if the closed
    // contact was touched in between. Two open pulses in a row are one contact
    // seen twice, not two cycles.
    if (eyeLastSwitch == SW_CLOSED) eyeCycleCount++;
    eyeLastSwitch = SW_OPEN;
    if ((eyeArm == ARM_CYCLES && eyeCycleCount  >= eyeArmAt) ||
        (eyeArm == ARM_OPEN   && eyePulseCount  >= eyeArmAt) ||
        (eyeArm == ARM_ANY)) {
      eyeCut(SW_OPEN);
    }
  }
  eyeLastEdgeUs = now;
  eyeTraceUs[eyeTraceHead]  = now;
  eyeTraceLvl[eyeTraceHead] = digitalRead(EYE_SWITCH_PIN);
  eyeTraceHead = (eyeTraceHead + 1) % EYE_TRACE_MAX;
  eyeEdgeCount++;
}

void IRAM_ATTR eyeClosedIsr() {
  uint32_t now = micros();
  if (eyeClosedLastEdgeUs == 0 ||
      (now - eyeClosedLastEdgeUs) > EYE_PULSE_GAP_US) {
    eyeClosedCount++;
    eyeClosedSeen = true;
    eyeLastSwitch = SW_CLOSED;
    if ((eyeArm == ARM_CLOSED && eyeClosedCount >= eyeArmAt) ||
        (eyeArm == ARM_ANY)) {
      if (eyeArm == ARM_CLOSED && (eyeOverdriveMs > 0 || eyeSquintSeek)) {
        // Overdrive: don't cut — mark the contact instant, disarm, and let
        // the loop stop the motor eyeOverdriveMs later while it keeps
        // spinning through the gap.
        eyeOverdriveAtUs = now;
        eyeArm = ARM_OFF;
        eyeStoppedBy = SW_CLOSED;
      } else {
        eyeCut(SW_CLOSED);
      }
    }
  }
  eyeClosedLastEdgeUs = now;
  eyeClosedTraceUs[eyeClosedTraceHead]  = now;
  eyeClosedTraceLvl[eyeClosedTraceHead] = digitalRead(EYE_CLOSED_PIN);
  eyeClosedTraceHead = (eyeClosedTraceHead + 1) % EYE_TRACE_MAX;
  eyeClosedEdgeCount++;
}

void IRAM_ATTR limitIsr() {
  uint32_t now = micros();
  limitTraceUs[limitTraceHead]  = now;
  limitTraceLvl[limitTraceHead] = digitalRead(BODY_LIMIT_PIN);
  limitTraceHead = (limitTraceHead + 1) % LIMIT_TRACE_MAX;
  limitEdgeCount++;
  limitLastUs = now;
}

// ── Beak timeline ──────────────────────────────────────────────────────────
// Capacity must exceed the longest script's event count, or the beak stops dead
// partway through. 512 was NOT enough: the 133s demo_full.wav needs 727 events
// in proportional mode (558 binary), so the beak went still at ~70%.
//
// 2048 covers roughly 6 minutes of speech at the measured ~5.5 events/sec, and
// costs 10KB of the 275KB free RAM. The host also coarsens its smoothing to fit
// rather than truncating, so exceeding even this degrades gracefully.
// ⚠️ Keep BEAK_CAPACITY in nigel_api/audio.py in step with this.
#define BEAK_MAX_EVENTS 2048

uint32_t beakEvents[BEAK_MAX_EVENTS];  // ms offsets from play start, ascending
uint8_t  beakLevels[BEAK_MAX_EVENTS];  // PWM to apply at each event; 0 = closed
int  beakEventCount = 0;
int  beakNextIdx    = 0;
bool beakPlaying    = false;
int  beakCurLevel   = 0;               // PWM currently applied (0 = closed)
int  beakPwmValue   = 255;             // full-gape PWM, used by binary mode
unsigned long beakStartMs = 0;         // millis() at timeline t=0

// True while a manual motor2 command (a blink, usually) has borrowed the head
// motor mid-timeline. The timeline keeps its clock running so it can't drift,
// but stops driving until the borrower issues motor2:stop.
bool beakExternalHold = false;
unsigned long beakHoldStartedMs = 0;
// Safety net: if a borrower never sends its motor2:stop, don't freeze the beak
// for the rest of the utterance. Blinks and twitches last ~150-300ms.
#define BEAK_HOLD_MAX_MS 1500

// ── TCP server ─────────────────────────────────────────────────────────────
WiFiServer tcpServer(5000);
WiFiClient clients[4];
const int MAX_CLIENTS = 4;

// ── Timing ─────────────────────────────────────────────────────────────────
unsigned long bootTime = 0;

// ── Forward declarations ───────────────────────────────────────────────────
void processCommand(const String& cmd, WiFiClient* client);
void handleMotor(const String& cmd, WiFiClient* client);
bool handleBeak(const String& cmd, WiFiClient* client);
void beakDrive(bool open);
void beakDriveLevel(int pwm);
void beakAbort();
void beakTask();
bool handleLimit(const String& cmd, WiFiClient* client);
void limitTask();
bool handleEye(const String& cmd, WiFiClient* client);
void eyeTask();
void eyeDrive(int pwm);
void eyeAbort(const char* why);
bool handleBody(const String& cmd, WiFiClient* client);
bool handleLed(const String& cmd, WiFiClient* client);
void bodyTask();
void m1Accumulate();
void m1SetRaw(int dir, int pwm);
void onIndex();

// ═══════════════════════════════════════════════════════════════════════════
//  SETUP
// ═══════════════════════════════════════════════════════════════════════════

void setup() {
  Serial.begin(115200);
  delay(100);
  Serial.println("\nNigel ESP32 Production — Motor Controller + Beak Timeline");

  // Motor pins
  pinMode(HEAD_IN1, OUTPUT);
  pinMode(HEAD_IN2, OUTPUT);
  pinMode(HEAD_PWM, OUTPUT);
  pinMode(BODY_IN1, OUTPUT);
  pinMode(BODY_IN2, OUTPUT);
  pinMode(BODY_PWM, OUTPUT);
  pinMode(STBY_PIN, OUTPUT);

  // Body limit switch — pulled up internally, so an unconnected pin idles HIGH
  // and a closed contact to GND reads LOW. Seed the debounce state from the
  // real pin so a switch already closed at boot isn't reported as an edge.
  pinMode(BODY_LIMIT_PIN, INPUT_PULLUP);
  limitState = limitRawLast = digitalRead(BODY_LIMIT_PIN);
  limitStateChangedMs = limitRawChangedMs = millis();
  attachInterrupt(digitalPinToInterrupt(BODY_LIMIT_PIN), limitIsr, CHANGE);

  // Eye OPEN switch — a brief momentary contact, so it rests HIGH like the body
  // switch. (An earlier comment here claimed it rests CLOSED; that was wrong,
  // and eye:status reporting raw=1 at idle is the evidence.)
  pinMode(EYE_SWITCH_PIN, INPUT_PULLUP);
  eyeState = eyeRawLast = digitalRead(EYE_SWITCH_PIN);
  eyeStateChangedMs = eyeRawChangedMs = millis();
  attachInterrupt(digitalPinToInterrupt(EYE_SWITCH_PIN), eyeIsr, CHANGE);
  Serial.printf("Eye: open switch on GPIO %d, idle=%s\n",
                EYE_SWITCH_PIN, eyeState == LOW ? "LOW (closed)" : "HIGH (open)");

  // Eye CLOSED switch. An unwired pin idles HIGH and never interrupts, so this
  // is harmless before the switch is soldered in — every dependent behaviour
  // waits on eyeClosedSeen rather than assuming the pin is connected.
  pinMode(EYE_CLOSED_PIN, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(EYE_CLOSED_PIN), eyeClosedIsr, CHANGE);
  Serial.printf("Eye: closed switch on GPIO %d, idle=%s (unwired until it fires)\n",
                EYE_CLOSED_PIN, digitalRead(EYE_CLOSED_PIN) ? "HIGH" : "LOW");

  // Index marker LED — flashed on every index pulse so a phone video of the
  // mechanism carries a visible sync point to measure cam phase against.
  pinMode(INDEX_LED_PIN, OUTPUT);
  digitalWrite(INDEX_LED_PIN, LOW);
  m1SinceMs = millis();

  Serial.printf("Limit: body switch on GPIO %d, idle=%s\n",
                BODY_LIMIT_PIN, limitState == HIGH ? "HIGH (open)" : "LOW (closed)");

  // Stop all motors on boot
  digitalWrite(HEAD_IN1, LOW);
  digitalWrite(HEAD_IN2, LOW);
  digitalWrite(BODY_IN1, LOW);
  digitalWrite(BODY_IN2, LOW);
  analogWrite(HEAD_PWM, 0);
  analogWrite(BODY_PWM, 0);

  // Enable TB6612 driver
  digitalWrite(STBY_PIN, HIGH);

  // WiFi
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);

  // Modem-sleep OFF. The ESP32 defaults to WIFI_PS_MIN_MODEM, which parks the
  // radio between DTIM beacons: inbound packets sit in the AP's buffer until
  // the next beacon, so a command that should take ~2ms takes hundreds and a
  // busy AP drops it outright.
  //
  // Measured on esp-1 2026-08-02, before this line existed:
  //   ping   46% loss, rtt 101/182/249 ms      — degrading to
  //   ping   75% loss, rtt 306/458/611 ms      over ~20 minutes idle
  // Against CMD_TIMEOUT=2.0s in nigel_api/esp32.py that means roughly half of
  // all commands never complete. It cost 52 seconds of continuous retries to
  // land a single motor1:stop — a motor ran on because its stop was lost.
  //
  // This was misdiagnosed twice: once as ESP32 client-slot saturation (the
  // board reported clients=1 while timing out) and once as a dead switch
  // harness. Both were the radio dropping packets. Costs a few mA idle; a
  // motor that will not stop costs more.
  WiFi.setSleep(false);
  Serial.printf("WiFi: connecting to %s", WIFI_SSID);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 40) {
    delay(500);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("\nWiFi: connected, IP=%s\n", WiFi.localIP().toString().c_str());

    // Register mDNS hostname — reachable as <BOARD_HOSTNAME>.local
    if (MDNS.begin(BOARD_HOSTNAME)) {
      Serial.printf("mDNS: %s.local registered\n", BOARD_HOSTNAME);
      MDNS.addService("http", "tcp", 80);
    } else {
      Serial.println("mDNS: failed to start");
    }
  } else {
    Serial.println("\nWiFi: FAILED — running in serial-only mode");
  }

  // TCP server
  tcpServer.begin();
  Serial.println("TCP: listening on port 5000");

  bootTime = millis();
  Serial.println("Ready.");
}

// ═══════════════════════════════════════════════════════════════════════════
//  LOOP
// ═══════════════════════════════════════════════════════════════════════════

void loop() {
  // ── Accept new TCP clients ────────────────────────────────────────────
  WiFiClient newClient = tcpServer.available();
  if (newClient) {
    for (int i = 0; i < MAX_CLIENTS; i++) {
      if (!clients[i] || !clients[i].connected()) {
        clients[i] = newClient;
        clients[i].println("OK: connected to Nigel ESP32");
        Serial.printf("TCP: client %d connected\n", i);
        break;
      }
    }
  }

  // ── Process TCP clients ───────────────────────────────────────────────
  for (int i = 0; i < MAX_CLIENTS; i++) {
    if (clients[i] && clients[i].connected()) {
      while (clients[i].available()) {
        String cmd = clients[i].readStringUntil('\n');
        cmd.trim();
        if (cmd.length() > 0) {
          processCommand(cmd, &clients[i]);
        }
      }
    } else if (clients[i] && !clients[i].connected()) {
      clients[i].stop();
    }
  }

  // ── USB serial ────────────────────────────────────────────────────────
  while (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.length() > 0) {
      Serial.print("USB: ");
      Serial.println(cmd);
      processCommand(cmd, nullptr);
    }
  }

  // ── Run the beak timeline ─────────────────────────────────────────────
  beakTask();

  // ── Debounce the limit switch ─────────────────────────────────────────
  limitTask();

  // ── Body cam: homing, timed runs, index LED ───────────────────────────
  bodyTask();

  // ── Eye cycle state machine ───────────────────────────────────────────
  eyeTask();
}

// ═══════════════════════════════════════════════════════════════════════════
//  LIMIT SWITCH
// ═══════════════════════════════════════════════════════════════════════════

// Derive the debounced logical state. The ISR already captured the raw edges;
// this only decides when a level has held long enough to be believed.
void limitTask() {
  int raw = digitalRead(BODY_LIMIT_PIN);
  unsigned long now = millis();

  if (raw != limitRawLast) {
    limitRawLast = raw;
    limitRawChangedMs = now;
    return;
  }
  if (raw != limitState && (now - limitRawChangedMs) >= (unsigned long)limitDebounceMs) {
    limitState = raw;
    limitStateChangedMs = now;
    // The index is the CLOSING edge. Fired off the debounced state rather than
    // the ISR so contact bounce can't count one cam pass as several indices.
    if (limitState == LOW) onIndex();
  }
}

// ═══════════════════════════════════════════════════════════════════════════
//  EYE CYCLE
// ═══════════════════════════════════════════════════════════════════════════

void eyeDrive(int pwm) {
  // Eyes are motor2 BACKWARD. Forward on this motor is the beak, so driving
  // forward here would open the beak instead of moving the lids.
  if (pwm > 0) {
    digitalWrite(BEAK_IN1, LOW);
    digitalWrite(BEAK_IN2, HIGH);
    analogWrite(BEAK_PWM, pwm);
  } else {
    digitalWrite(BEAK_IN1, LOW);
    digitalWrite(BEAK_IN2, LOW);
    analogWrite(BEAK_PWM, 0);
  }
}

// Hand motor2 back to the beak after an eye command borrowed it.
//
// beakTask() keeps advancing the timeline through a hold but deliberately does
// NOT drive the motor while a borrower owns it, so beakCurLevel can already
// describe a level the beak never physically reached. Clearing the hold
// without re-asserting therefore leaves the beak shut until the NEXT scheduled
// transition — and for a blink placed in a pause mid-speech, that costs a
// whole syllable.
//
// Unconditional rather than only-if-held: eyeDrive(0) has just zeroed motor2
// (same pins as beakDriveLevel), which also wipes any level the BEAK_HOLD_MAX_MS
// reclaim restored while the lids were still moving.
//
// motor2:stop does exactly this, for exactly this reason. Keep the two in step.
void eyeReleaseBeakHold() {
  beakExternalHold = false;
  if (beakPlaying) beakDriveLevel(beakCurLevel);
}

void eyeAbort(const char* why) {
  noInterrupts();
  eyeArm = ARM_OFF;
  eyeOverdriveMs = 0;
  eyeOverdriveAtUs = 0;
  eyeSquintSeek = false;
  interrupts();
  eyeDrive(0);
  eyePhase = EYE_IDLE;
  eyeResult = why;
  eyeReleaseBeakHold();
}

void eyeTask() {
  // Debounce, mirroring limitTask. Kept separate rather than shared because the
  // two switches have opposite resting states and merging them would need a
  // polarity flag threaded through everything for no real saving.
  int raw = digitalRead(EYE_SWITCH_PIN);
  unsigned long now = millis();
  if (raw != eyeRawLast) {
    eyeRawLast = raw;
    eyeRawChangedMs = now;
  } else if (raw != eyeState &&
             (now - eyeRawChangedMs) >= (unsigned long)eyeDebounceMs) {
    eyeState = raw;
    eyeStateChangedMs = now;
  }

  if (eyePhase == EYE_IDLE) return;

  if (now - eyeStartMs > eyeTimeoutMs) {
    // Nothing mechanical stops this motor either, and the lid gearing is harder
    // than the body cam's.
    eyeAbort("timeout");
    Serial.println("Eye: TIMED OUT — motor stopped, switch may be faulty");
    return;
  }

  noInterrupts();
  EyeArm arm = eyeArm;
  uint8_t by = eyeStoppedBy;
  uint32_t openC = eyePulseCount;
  uint32_t cycC = eyeCycleCount;
  interrupts();

  // Both EYE_SEEK and EYE_TIMED finish when the ISR disarms itself, which it
  // does the instant a contact lands. The main loop only tidies up LEDC and
  // state afterwards, so latency getting here costs nothing mechanically.
  if (eyePhase == EYE_SEEK) {
    if (arm == ARM_OFF) {
      bool wasSquint = eyeSquintSeek;
      if (eyeOverdriveAtUs != 0) {
        if (eyeSquintSeek) {
          // Squint: the contact triggered; keep driving until it is no
          // longer detected — the raw-edge burst (~6ms) has been quiet for
          // 10ms. Stops just past the contact, and self-scales if a slower
          // pwm stretches the burst.
          noInterrupts();
          uint32_t lastEdge = eyeClosedLastEdgeUs;
          interrupts();
          if ((uint32_t)(micros() - lastEdge) < 10000UL)
            return;
        } else {
          // Overdrive: cut once the extra travel time has elapsed. Loop
          // latency is the only slack here — sub-ms, where WiFi would be
          // tens of ms.
          if ((uint32_t)(micros() - eyeOverdriveAtUs) < eyeOverdriveMs * 1000UL)
            return;
        }
        eyeOverdriveAtUs = 0;
        eyeSquintSeek = false;
      }
      eyeCycleMs = now - eyeStartMs;
      eyeDrive(0);
      eyePhase = EYE_IDLE;
      eyeResult = (by == SW_CLOSED) ? (wasSquint ? "squint" : "closed") : "rest";
      eyeReleaseBeakHold();
    }
    return;
  }

  if (eyePhase == EYE_TIMED) {
    // A contact arrived before the clock ran out, so the lids are at a known
    // position rather than partway. Which one is reported, because "back at
    // rest" and "fully shut" are very different outcomes for a caller that
    // asked for a squint.
    if (arm == ARM_OFF) {
      eyeCycleMs = now - eyeStartMs;
      eyeDrive(0);
      eyePhase = EYE_IDLE;
      eyeResult = (by == SW_CLOSED) ? "closed" : "rest";
      eyeReleaseBeakHold();
      return;
    }
    if (now >= eyeRunUntilMs) {
      noInterrupts();
      eyeArm = ARM_OFF;
      interrupts();
      eyeCycleMs = now - eyeStartMs;
      eyeDrive(0);
      eyePhase = EYE_IDLE;
      eyeResult = "squint";
      eyeReleaseBeakHold();
    }
    return;
  }

  // EYE_RUNNING — a blink. Counted by alternation when the closed switch is
  // present, and by raw open pulses when it is not.
  uint32_t reached = eyeClosedSeen ? cycC : openC;
  if (reached >= eyeTargetPulses) {
    eyeCycleMs = now - eyeStartMs;
    eyeDrive(0);
    eyePhase = EYE_IDLE;
    eyeResult = "done";
    eyeReleaseBeakHold();
  }
}

bool handleEye(const String& cmd, WiFiClient* client) {
  if (cmd == "eye:status") {
    noInterrupts();
    uint32_t edges = eyeEdgeCount;
    interrupts();
    String s = "OK: eye=" + String(eyeState == LOW ? "closed" : "open");
    s += " raw=" + String(digitalRead(EYE_SWITCH_PIN));
    s += " pin=" + String(EYE_SWITCH_PIN);
    s += " edges=" + String(edges);
    s += " held_ms=" + String(millis() - eyeStateChangedMs);
    s += " phase=" + String(eyePhase == EYE_IDLE ? "idle"
                          : eyePhase == EYE_TIMED ? "timed"
                          : eyePhase == EYE_SEEK ? "seek" : "running");
    noInterrupts();
    uint32_t pulses = eyePulseCount;
    uint32_t closedC = eyeClosedCount;
    uint32_t cycles = eyeCycleCount;
    bool seen = eyeClosedSeen;
    interrupts();
    s += " pulses=" + String(pulses);
    s += " closed=" + String(closedC);
    s += " cycles=" + String(cycles);
    s += " closed_sw=" + String(seen ? "yes" : "unseen");
    s += " closed_raw=" + String(digitalRead(EYE_CLOSED_PIN));
    s += " closed_pin=" + String(EYE_CLOSED_PIN);
    s += " want=" + String(eyeWantPulses);
    s += " result=" + String(eyeResult);
    s += " cycle_ms=" + String(eyeCycleMs);
    s += " debounce_ms=" + String(eyeDebounceMs);
    respond(s, client);
    return true;
  }

  // eye:blink:<n>[:<pwm>[:<timeout_ms>]] — run the lids for n switch pulses.
  // eye:cycle[...] is kept as an alias for one pulse.
  //
  // Counting pulses rather than waiting on a debounced level is the whole point:
  // the closure is under 3ms, so any debounce long enough to reject contact
  // bounce would also reject the signal.
  if (cmd == "eye:blink" || cmd.startsWith("eye:blink:") ||
      cmd == "eye:cycle" || cmd.startsWith("eye:cycle:")) {
    int n = 1, pwm = 190, tmo = EYE_TIMEOUT_DEFAULT_MS;
    bool isBlink = cmd.startsWith("eye:blink");
    String rest = "";
    int firstColon = cmd.indexOf(':', 4);
    if (firstColon >= 0) rest = cmd.substring(firstColon + 1);

    if (rest.length()) {
      int c1 = rest.indexOf(':');
      String a = (c1 < 0) ? rest : rest.substring(0, c1);
      String b = (c1 < 0) ? ""   : rest.substring(c1 + 1);
      if (isBlink) {
        n = a.toInt();
        if (b.length()) {
          int c2 = b.indexOf(':');
          pwm = (c2 < 0) ? b.toInt() : b.substring(0, c2).toInt();
          if (c2 >= 0) tmo = b.substring(c2 + 1).toInt();
        }
      } else {
        pwm = a.toInt();
        if (b.length()) tmo = b.toInt();
      }
    }
    n = constrain(n, 1, 50);
    pwm = constrain(pwm, 0, 255);
    if (pwm == 0) {
      respond("ERR: eye needs a nonzero pwm", client);
      return true;
    }
    // MEASURED CAP, and a sharp one. Asking for 2 blinks, 8 trials per step:
    //   120 -> 8/8   160 -> 8/8   170 -> 8/8   180 -> 8/8
    //   190 -> 4/8   200 -> 4/8   255 -> 3/6      (always ONE extra, never one short)
    // There is no gradual degradation: it is exact through 180 and fails half
    // the time from 190 up.
    //
    // Two fixes were tried and BOTH failed, so the cause is NOT what the
    // obvious theories say. Stopping from the ISR rather than the main loop did
    // not help, which rules out loop latency. Short-braking instead of coasting
    // did not help either (190 stayed at 4/8), which rules out freewheeling
    // momentum — the theory that motivated the brake in the first place.
    // The remaining suspect is the pulse GROUPING: above ~180 a single contact
    // may break into two groups more than EYE_PULSE_GAP_US apart and be counted
    // twice. That is untested, so it stays a note and not a fix.
    //
    // Until it is understood, the command refuses the regime where it is known
    // to miscount rather than silently returning the wrong number of blinks.
    //
    // The cap is lifted once the CLOSED switch has been seen, because counting
    // then works differently: a cycle requires open->closed->open, so the
    // fragmentation this cap guards against cannot inflate the count — two
    // groups on the same switch with no closed contact between them advance
    // nothing. If the hypothesis is right the cap becomes unnecessary; if it is
    // wrong, the overshoot will reappear above 180 and say so plainly.
    if (pwm > EYE_BLINK_PWM_MAX && !eyeClosedSeen) {
      respond("ERR: blink pwm max " + String(EYE_BLINK_PWM_MAX)
              + " until the closed switch on GPIO " + String(EYE_CLOSED_PIN)
              + " is wired — above this the count runs one over about half "
                "the time, and alternation counting is what fixes it",
              client);
      return true;
    }
    tmo = constrain(tmo, 300, EYE_TIMEOUT_MAX_MS);
    if (eyePhase != EYE_IDLE) {
      respond("ERR: eye already running", client);
      return true;
    }

    // The lids share motor2 with the beak. Borrow it the way a blink does so
    // the timeline keeps its clock and resumes, rather than being cancelled.
    if (beakPlaying) {
      beakExternalHold = true;
      beakHoldStartedMs = millis();
    }

    noInterrupts();
    if (eyeClosedSeen) {
      eyeTargetPulses = eyeCycleCount + (uint32_t)n;
      eyeArm = ARM_CYCLES;
    } else {
      eyeTargetPulses = eyePulseCount + (uint32_t)n;
      eyeArm = ARM_OPEN;
    }
    eyeArmAt = eyeTargetPulses;
    eyeStoppedBy = SW_NONE;
    interrupts();
    eyeWantPulses = n;
    eyeStartMs = millis();
    eyeTimeoutMs = tmo;
    eyeCyclePwm = pwm;
    eyeResult = "none";
    eyePhase = EYE_RUNNING;
    eyeDrive(pwm);
    respond("OK: eye blink n=" + String(n) + " pwm=" + String(pwm)
            + " timeout=" + String(tmo) + "ms", client);
    return true;
  }

  // eye:squint:<ms>[:<pwm>] — a PARTIAL lid movement, defined by duration.
  //
  // Cannot be expressed as a pulse count: the switch only fires at the end of a
  // full cycle, so anything short of one has no edge to stop on. Capped well
  // under one pulse interval (~143ms at PWM 190) because a "squint" longer than
  // a cycle is just a blink that ends somewhere arbitrary.
  //
  // The cam holds position unpowered, so the squint persists until something
  // else moves the lids — eye:blink:1 completes the cycle back to rest.
  //
  // A squint is only PARTIAL if the cam starts far enough from the next
  // contact, and where it starts is not knowable. Measured, 4 trials per step:
  //   25ms -> 0,0,0,0 partial every time
  //   40ms -> 1,0,0,0     55ms -> 0,1,1,0     70ms -> 1,1,1,1 never partial
  // Syncing to a pulse first makes it WORSE, not better: a blink ends sitting
  // ON the contact, which is the closest possible start, not the furthest.
  //
  // So the duration alone cannot guarantee a partial movement, and this ALSO
  // arms the pulse stop. Whichever comes first wins: the squint either stops
  // early at the requested time (partial) or stops at the contact (lids back
  // at rest). What it can no longer do is run through a contact and halt at an
  // arbitrary point in the next cycle. Callers get one of two known positions
  // instead of a random one, and `result` says which.
  // eye:squint[:<pwm>[:<timeout_ms>]] — SWITCH-REFERENCED partial close:
  // run the lids until the closed contact TRIGGERS, keep going until it is
  // NO LONGER DETECTED (the raw-edge burst goes quiet for 10ms), then stop
  // and hold. The cam holds unpowered, so the squint persists until
  // something else moves the lids.
  //
  // Replaces the old timed eye:squint:<ms>[:<pwm>]: a duration could never
  // guarantee a pose (measured 40-70ms was partial only sometimes), the
  // switch can. A legacy caller sending eye:squint:<ms> now gets ms read
  // as pwm — a feeble run that ends in a safe firmware timeout.
  if (cmd == "eye:squint" || cmd.startsWith("eye:squint:")) {
    int pwm = 120, tmo = EYE_TIMEOUT_DEFAULT_MS;
    int firstColon = cmd.indexOf(':', 4);
    if (firstColon >= 0) {
      String rest = cmd.substring(firstColon + 1);
      int c = rest.indexOf(':');
      pwm = (c < 0 ? rest : rest.substring(0, c)).toInt();
      if (c >= 0) tmo = rest.substring(c + 1).toInt();
    }
    pwm = constrain(pwm, 0, 255);
    if (pwm == 0) {
      respond("ERR: eye needs a nonzero pwm", client);
      return true;
    }
    if (!eyeClosedSeen) {
      respond("ERR: closed switch on GPIO " + String(EYE_CLOSED_PIN)
              + " has never fired — no contact to squint against", client);
      return true;
    }
    tmo = constrain(tmo, 300, EYE_TIMEOUT_MAX_MS);
    if (eyePhase != EYE_IDLE) {
      respond("ERR: eye already running", client);
      return true;
    }
    if (beakPlaying) {
      beakExternalHold = true;
      beakHoldStartedMs = millis();
    }
    noInterrupts();
    eyeArm = ARM_CLOSED;
    eyeArmAt = eyeClosedCount + 1;
    eyeOverdriveMs = 0;
    eyeOverdriveAtUs = 0;
    eyeSquintSeek = true;
    eyeStoppedBy = SW_NONE;
    interrupts();
    eyeWantPulses = 1;
    eyeStartMs = millis();
    eyeTimeoutMs = tmo;
    eyeCyclePwm = pwm;
    eyeResult = "none";
    eyePhase = EYE_SEEK;
    eyeDrive(pwm);
    respond("OK: eye squint seek pwm=" + String(pwm)
            + " timeout=" + String(tmo) + "ms", client);
    return true;
  }

  // eye:close[:<pwm>[:<timeout_ms>]]  — run the lids until the CLOSED contact.
  // eye:open[:<pwm>[:<timeout_ms>]]    — run them until the OPEN contact.
  //
  // These are the poses one switch could not express. A blink always ended back
  // at rest, so "eyes shut" was not a state this firmware could reach or hold;
  // the cam holds position unpowered, so stopping on the closed contact holds
  // the lids shut until something else moves them.
  //
  // eye:open is the counterpart, and the way back from any unknown position: it
  // runs until the rest contact regardless of where the lids started, which
  // makes it the reliable way to re-reference before a timed movement.
  if (cmd == "eye:close" || cmd.startsWith("eye:close:") ||
      cmd == "eye:open"  || cmd.startsWith("eye:open:")) {
    bool wantClosed = cmd.startsWith("eye:close");
    // 120, not 160: at 160 the mechanism coasts off the contact it stopped on
    // and parks one cam lobe past it — visibly a squint, not open lids. At 120
    // it stops dead ON the contact (verified on the production bird 2026-07-28:
    // 160 slid into the squint zone repeatedly, 120 parked open first try).
    int pwm = 120, tmo = EYE_TIMEOUT_DEFAULT_MS;
    // eye:close only: keep driving this many ms past the contact (the leaf
    // switch fires early — the contact pose alone is a squint).
    long od = 0;
    int firstColon = cmd.indexOf(':', 4);
    if (firstColon >= 0) {
      String rest = cmd.substring(firstColon + 1);
      int c = rest.indexOf(':');
      pwm = (c < 0 ? rest : rest.substring(0, c)).toInt();
      if (c >= 0) {
        String rest2 = rest.substring(c + 1);
        int c2 = rest2.indexOf(':');
        tmo = (c2 < 0 ? rest2 : rest2.substring(0, c2)).toInt();
        if (c2 >= 0) od = rest2.substring(c2 + 1).toInt();
      }
    }
    od = constrain(od, 0, 400);
    pwm = constrain(pwm, 0, 255);
    if (pwm == 0) {
      respond("ERR: eye needs a nonzero pwm", client);
      return true;
    }
    // Seeking a contact that cannot arrive would just run the lid motor into
    // its stop for the whole timeout. Refuse instead, and say what is missing.
    if (wantClosed && !eyeClosedSeen) {
      respond("ERR: closed switch on GPIO " + String(EYE_CLOSED_PIN)
              + " has never fired — not wired yet, so there is no contact to "
                "stop on", client);
      return true;
    }
    tmo = constrain(tmo, 300, EYE_TIMEOUT_MAX_MS);
    if (eyePhase != EYE_IDLE) {
      respond("ERR: eye already running", client);
      return true;
    }
    // Idempotent open: already parked ON the open contact means already at
    // rest — driving would arm for the NEXT pulse and move the cam one
    // arbitrary lobe onward (measured 2026-07-31: a clean eye:blink:1:150
    // lands raw=0 on the contact, and the old unconditional seek then ran
    // 185ms to the next lobe — a visible half-close). The contact level is
    // sustained while parked on the lobe, so the raw read is trustworthy
    // here. eye:close gets no such check: its contact is a ~6ms momentary
    // burst, so a parked level tells you nothing.
    if (!wantClosed && digitalRead(EYE_SWITCH_PIN) == LOW) {
      eyeResult = "rest";
      respond("OK: eye already open (on contact)", client);
      return true;
    }
    if (beakPlaying) {
      beakExternalHold = true;
      beakHoldStartedMs = millis();
    }
    noInterrupts();
    if (wantClosed) {
      eyeArm = ARM_CLOSED;
      eyeArmAt = eyeClosedCount + 1;
      eyeOverdriveMs = (uint32_t)od;
    } else {
      eyeArm = ARM_OPEN;
      eyeArmAt = eyePulseCount + 1;
      eyeOverdriveMs = 0;
    }
    eyeOverdriveAtUs = 0;
    eyeSquintSeek = false;
    eyeStoppedBy = SW_NONE;
    interrupts();
    eyeWantPulses = 1;
    eyeStartMs = millis();
    eyeTimeoutMs = tmo;
    eyeCyclePwm = pwm;
    eyeResult = "none";
    eyePhase = EYE_SEEK;
    eyeDrive(pwm);
    respond("OK: eye seek " + String(wantClosed ? "closed" : "open")
            + " pwm=" + String(pwm) + " timeout=" + String(tmo) + "ms"
            + (wantClosed && od > 0 ? (" overdrive=" + String(od) + "ms") : ""),
            client);
    return true;
  }

  if (cmd == "eye:stop") {
    eyeAbort("aborted");
    respond("OK: eye stopped", client);
    return true;
  }

  if (cmd == "eye:trace") {
    noInterrupts();
    uint32_t head = eyeTraceHead, edges = eyeEdgeCount;
    uint32_t us[EYE_TRACE_MAX];
    uint8_t  lvl[EYE_TRACE_MAX];
    for (int i = 0; i < EYE_TRACE_MAX; i++) {
      us[i] = eyeTraceUs[i];
      lvl[i] = eyeTraceLvl[i];
    }
    interrupts();
    int count = edges < EYE_TRACE_MAX ? edges : EYE_TRACE_MAX;
    String s = "OK: trace n=" + String(count) + " of " + String(edges);
    int start = (edges <= EYE_TRACE_MAX) ? 0 : head;
    uint32_t prev = 0;
    for (int i = 0; i < count; i++) {
      int idx = (start + i) % EYE_TRACE_MAX;
      s += " ";
      s += (i == 0) ? "+0" : ("+" + String((uint32_t)(us[idx] - prev)));
      s += ":" + String(lvl[idx]);
      prev = us[idx];
    }
    respond(s, client);
    return true;
  }

  // eye:ctrace — dump the closed-switch raw edge trace, same format as
  // eye:trace: "+<us since previous>:<level after edge>".
  if (cmd == "eye:ctrace") {
    noInterrupts();
    uint32_t head = eyeClosedTraceHead, edges = eyeClosedEdgeCount;
    uint32_t us[EYE_TRACE_MAX];
    uint8_t  lvl[EYE_TRACE_MAX];
    for (int i = 0; i < EYE_TRACE_MAX; i++) {
      us[i] = eyeClosedTraceUs[i];
      lvl[i] = eyeClosedTraceLvl[i];
    }
    interrupts();
    int count = edges < EYE_TRACE_MAX ? edges : EYE_TRACE_MAX;
    String s = "OK: ctrace n=" + String(count) + " of " + String(edges);
    int start = (edges <= EYE_TRACE_MAX) ? 0 : head;
    uint32_t prev = 0;
    for (int i = 0; i < count; i++) {
      int idx = (start + i) % EYE_TRACE_MAX;
      s += " ";
      s += (i == 0) ? "+0" : ("+" + String((uint32_t)(us[idx] - prev)));
      s += ":" + String(lvl[idx]);
      prev = us[idx];
    }
    respond(s, client);
    return true;
  }

  if (cmd == "eye:reset") {
    noInterrupts();
    eyeEdgeCount = 0;
    eyeTraceHead = 0;
    eyeClosedEdgeCount = 0;
    eyeClosedTraceHead = 0;
    eyePulseCount = 0;
    eyeLastEdgeUs = 0;
    eyeClosedCount = 0;
    eyeClosedLastEdgeUs = 0;
    eyeCycleCount = 0;
    eyeLastSwitch = SW_NONE;
    eyeStoppedBy = SW_NONE;
    // eyeClosedSeen is deliberately NOT cleared: it records that the switch is
    // physically wired, which a counter reset has no bearing on.
    interrupts();
    respond("OK: eye reset", client);
    return true;
  }

  if (cmd.startsWith("eye:debounce:")) {
    int ms = cmd.substring(13).toInt();
    if (ms < 0 || ms > 250) {
      respond("ERR: debounce out of range (0-250)", client);
      return true;
    }
    eyeDebounceMs = ms;
    respond("OK: eye debounce " + String(ms) + "ms", client);
    return true;
  }

  return false;
}

// ═══════════════════════════════════════════════════════════════════════════
//  BODY CAM — odometry, homing, timed runs
// ═══════════════════════════════════════════════════════════════════════════

// Bank the motor1 on-time accrued in the current direction. Must be called
// BEFORE m1Dir changes, or that time lands in the wrong bucket.
void m1Accumulate() {
  unsigned long now = millis();
  if (m1Dir > 0)      odoFwdMs += now - m1SinceMs;
  else if (m1Dir < 0) odoBwdMs += now - m1SinceMs;
  m1SinceMs = now;
}

void m1SetRaw(int dir, int pwm) {
  m1Accumulate();
  if (dir > 0) {
    digitalWrite(HEAD_IN1, HIGH); digitalWrite(HEAD_IN2, LOW);
    analogWrite(HEAD_PWM, pwm);
  } else if (dir < 0) {
    digitalWrite(HEAD_IN1, LOW);  digitalWrite(HEAD_IN2, HIGH);
    analogWrite(HEAD_PWM, pwm);
  } else {
    digitalWrite(HEAD_IN1, LOW);  digitalWrite(HEAD_IN2, LOW);
    analogWrite(HEAD_PWM, 0);
  }
  m1Dir = dir;
  m1Pwm = (dir == 0) ? 0 : pwm;
}

// Cam passed the index: this is phase zero, so the odometer restarts here.
void onIndex() {
  m1Accumulate();
  odoFwdMs = 0;
  odoBwdMs = 0;
  indexCount++;
  indexAtMs = millis();
  digitalWrite(INDEX_LED_PIN, HIGH);
  ledOffAtMs = indexAtMs + INDEX_LED_MS;
}

// Onboard-LED prober. Board variants put the user LED in different places —
// GPIO 2 is usual on DevKit v1, some clones use 5 or 22, and some have only a
// power LED that isn't switchable at all. The index marker is worthless if it's
// driving a pin with no LED behind it, and discovering that AFTER shooting the
// calibration video would waste the whole take. Solid-on is far easier to spot
// than a 150ms flash, so this holds one pin steady.
//
// Allowlist only: driving a motor pin from here would fight the TB6612, and
// GPIO 33 is the limit switch input.
static int ledProbePin = -1;

bool handleLed(const String& cmd, WiFiClient* client) {
  if (cmd == "led:off") {
    if (ledProbePin >= 0) {
      digitalWrite(ledProbePin, LOW);
      ledProbePin = -1;
    }
    // Hand the marker pin back to the index flasher.
    pinMode(INDEX_LED_PIN, OUTPUT);
    digitalWrite(INDEX_LED_PIN, LOW);
    ledOffAtMs = 0;
    respond("OK: led off", client);
    return true;
  }

  if (cmd.startsWith("led:on:")) {
    int pin = cmd.substring(7).toInt();
    bool allowed = (pin == 2 || pin == 5 || pin == 13 || pin == 22 ||
                    pin == 25 || pin == 26 || pin == 27 || pin == 32);
    if (!allowed) {
      respond("ERR: pin not in probe allowlist (2,5,13,22,25,26,27,32)", client);
      return true;
    }
    if (ledProbePin >= 0 && ledProbePin != pin) digitalWrite(ledProbePin, LOW);
    ledProbePin = pin;
    pinMode(pin, OUTPUT);
    digitalWrite(pin, HIGH);
    respond("OK: led on pin " + String(pin), client);
    return true;
  }

  return false;
}

bool handleBody(const String& cmd, WiFiClient* client) {
  // Raw odometry. The host turns fwd_ms/bwd_ms into cam phase using its own
  // per-bird period table — see docs/superpowers/specs for why that arithmetic
  // lives up there and not here.
  if (cmd == "body:odo") {
    m1Accumulate();   // fold in time accrued since the last bookkeeping point
    String s = "OK: index=" + String(indexCount);
    s += " since_index_ms=" + String(indexCount ? (millis() - indexAtMs) : 0);
    s += " fwd_ms=" + String(odoFwdMs);
    s += " bwd_ms=" + String(odoBwdMs);
    s += " m1=" + String(m1Dir > 0 ? "forward" : m1Dir < 0 ? "backward" : "stop");
    s += " pwm=" + String(m1Pwm);
    s += " homing=" + String(homing ? "yes" : "no");
    s += " home_result=" + String(homeResult);
    s += " home_ms=" + String(homeDurMs);
    s += " timed_run=" + String(timedRun ? "yes" : "no");
    respond(s, client);
    return true;
  }

  // body:run:<forward|backward>:<pwm>:<ms> — a precisely timed run that stops
  // itself. The host computes the duration from the pose phase it wants; the
  // ESP32 just keeps the clock, so a slow or jittery network can't stretch the
  // movement. Direction is always explicit: on this cam, direction selects
  // which actuator moves, so it is never merely the shorter route to an angle.
  if (cmd.startsWith("body:run:")) {
    String rest = cmd.substring(9);
    int c1 = rest.indexOf(':');
    int c2 = (c1 < 0) ? -1 : rest.indexOf(':', c1 + 1);
    if (c1 < 0 || c2 < 0) {
      respond("ERR: body:run:<forward|backward>:<pwm>:<ms>", client);
      return true;
    }
    String dir = rest.substring(0, c1);
    int pwm = constrain(rest.substring(c1 + 1, c2).toInt(), 0, 255);
    long ms = rest.substring(c2 + 1).toInt();

    if (dir != "forward" && dir != "backward") {
      respond("ERR: dir must be forward or backward", client);
      return true;
    }
    if (pwm == 0) {
      respond("ERR: run needs a nonzero pwm", client);
      return true;
    }
    // Cap is a runaway guard, not a design limit. It was 30000 and that was an
    // arbitrary number picked while sketching; it then silently shaped a
    // calibration run, which is exactly how an accidental limit becomes a
    // constraint. 300000 (5 min) is long enough for any sweep and still bounds a
    // typo like body:run:forward:200:999999999.
    if (ms <= 0 || ms > 300000) {
      respond("ERR: ms out of range (1-300000)", client);
      return true;
    }

    homing = false;
    timedRun = true;
    runUntilMs = millis() + (unsigned long)ms;
    m1SetRaw(dir == "forward" ? 1 : -1, pwm);
    respond("OK: run " + dir + " pwm=" + String(pwm) + " for " + String(ms) + "ms", client);
    return true;
  }

  if (cmd == "body:abort") {
    m1SetRaw(0, 0);
    homing = false;
    timedRun = false;
    homeResult = "aborted";
    respond("OK: body aborted", client);
    return true;
  }

  return false;
}

void bodyTask() {
  unsigned long now = millis();

  if (ledOffAtMs && now >= ledOffAtMs) {
    digitalWrite(INDEX_LED_PIN, LOW);
    ledOffAtMs = 0;
  }

  if (homing) {
    if (indexCount >= homeTargetIndex) {
      m1SetRaw(0, 0);
      homing = false;
      homeResult = "found";
      homeDurMs = now - homeStartMs;
    } else if (now - homeStartMs > homeTimeoutMs) {
      // The leg switch is a position index, NOT an end of travel limit —
      // nothing mechanical stops this motor. Without this guard a failed
      // switch or a broken wire means a motor that runs until someone
      // notices.
      m1SetRaw(0, 0);
      homing = false;
      homeResult = "timeout";
      Serial.println("Limit: HOME TIMED OUT — motor stopped, switch may be faulty");
    }
  }

  if (timedRun && now >= runUntilMs) {
    m1SetRaw(0, 0);
    timedRun = false;
  }
}

static String limitStateName(int level) {
  // With INPUT_PULLUP a closed contact pulls the pin down.
  return level == LOW ? "closed" : "open";
}

bool handleLimit(const String& cmd, WiFiClient* client) {
  if (cmd == "limit:status") {
    // Snapshot the volatiles once — the ISR can fire mid-read otherwise and
    // report an edge count that doesn't match the timestamp beside it.
    noInterrupts();
    uint32_t edges = limitEdgeCount;
    uint32_t lastUs = limitLastUs;
    interrupts();

    String s = "OK: body=" + limitStateName(limitState);
    s += " raw=" + String(digitalRead(BODY_LIMIT_PIN));
    s += " pin=" + String(BODY_LIMIT_PIN);
    s += " edges=" + String(edges);
    s += " held_ms=" + String(millis() - limitStateChangedMs);
    s += " last_edge_us=" + String(lastUs);
    s += " debounce_ms=" + String(limitDebounceMs);
    respond(s, client);
    return true;
  }

  // Raw undebounced sample — for spotting contact chatter the debouncer hides.
  if (cmd == "limit:raw") {
    respond("OK: raw=" + String(digitalRead(BODY_LIMIT_PIN)), client);
    return true;
  }

  // Tests the resistor-divider hypothesis.
  //
  // Read STABILITY is the discriminator, not the voltage. analogRead() switches
  // the pin to its analog function, which drops the internal pull-up — so this
  // samples the switch circuit's own drive, with nothing from the ESP32:
  //   • steady mid-scale voltage, tight spread  → resistor divider; use the ADC
  //   • ~0mV, tight spread                      → contact closed to GND
  //   • wandering, wide spread                  → nothing driving it. An open
  //                                               dry contact with no external
  //                                               pull-up. Use INPUT_PULLUP.
  // One sample can't tell a divider from a floating pin, which is why this
  // takes a batch and reports the spread.
  if (cmd == "limit:adc") {
    // Losing the pull-up looks exactly like a falling edge to the ISR, and
    // restoring it looks like a rising one. Mask the interrupt across the whole
    // sequence and re-seed the debounce state, or the trace fills with phantom
    // edges that this command itself created.
    detachInterrupt(digitalPinToInterrupt(BODY_LIMIT_PIN));

    const int N = 16;
    uint32_t sum = 0;
    int mn = 4096, mx = -1;
    for (int i = 0; i < N; i++) {
      int mv = analogReadMilliVolts(BODY_LIMIT_PIN);
      sum += mv;
      if (mv < mn) mn = mv;
      if (mv > mx) mx = mv;
      delay(2);
    }

    // Back to a digital input, and re-seed so the restore isn't logged as a
    // real transition.
    pinMode(BODY_LIMIT_PIN, INPUT_PULLUP);
    delay(2);
    limitState = limitRawLast = digitalRead(BODY_LIMIT_PIN);
    limitStateChangedMs = limitRawChangedMs = millis();
    attachInterrupt(digitalPinToInterrupt(BODY_LIMIT_PIN), limitIsr, CHANGE);

    String s = "OK: mean_mv=" + String(sum / N);
    s += " min_mv=" + String(mn);
    s += " max_mv=" + String(mx);
    s += " spread_mv=" + String(mx - mn);
    s += " n=" + String(N);
    s += " verdict=";
    if (mx - mn > 300)      s += "floating";   // nothing driving the pin
    else if (sum / N < 200) s += "grounded";
    else                    s += "driven";     // divider or active source
    respond(s, client);
    return true;
  }

  // Dump the raw edge ring, oldest first, as deltas in microseconds. Spin the
  // body motor, then read this back: evenly spaced pairs mean a cam pulsing
  // once per revolution; a single edge that never returns means a latching
  // end-of-travel limit; a burst of sub-millisecond edges is contact bounce.
  if (cmd == "limit:trace") {
    noInterrupts();
    uint32_t head = limitTraceHead;
    uint32_t edges = limitEdgeCount;
    uint32_t us[LIMIT_TRACE_MAX];
    uint8_t  lvl[LIMIT_TRACE_MAX];
    for (int i = 0; i < LIMIT_TRACE_MAX; i++) {
      us[i]  = limitTraceUs[i];
      lvl[i] = limitTraceLvl[i];
    }
    interrupts();

    int count = edges < LIMIT_TRACE_MAX ? edges : LIMIT_TRACE_MAX;
    String s = "OK: trace n=" + String(count) + " of " + String(edges);
    if (count > 0) {
      // Walk oldest→newest. Once the ring has wrapped, the oldest entry is the
      // one at head; before that, entries start at slot 0.
      int start = (edges <= LIMIT_TRACE_MAX) ? 0 : head;
      uint32_t prev = 0;
      for (int i = 0; i < count; i++) {
        int idx = (start + i) % LIMIT_TRACE_MAX;
        s += " ";
        if (i == 0) {
          s += "+0";
        } else {
          s += "+" + String((uint32_t)(us[idx] - prev));
        }
        s += ":" + String(lvl[idx]);
        prev = us[idx];
      }
    }
    respond(s, client);
    return true;
  }

  if (cmd == "limit:reset") {
    noInterrupts();
    limitEdgeCount = 0;
    limitTraceHead = 0;
    limitLastUs = 0;
    interrupts();
    respond("OK: limit reset", client);
    return true;
  }

  // limit:home[:<pwm>[:<timeout_ms>]] — run forward until the index, then stop.
  // Non-blocking: returns immediately and finishes in bodyTask(), because a home
  // can take a full revolution (~4s at PWM 180, longer slow) and blocking here
  // would stall the beak timeline and every other TCP client for the duration.
  // Poll body:odo for home_result.
  //
  // Homing is defined as FORWARD. The index is the same cam angle either way, so
  // there's no reason to home backward, and fixing the direction keeps the
  // approach consistent — which matters because motor coast is direction
  // dependent.
  if (cmd == "limit:home" || cmd.startsWith("limit:home:")) {
    int pwm = 150, tmo = HOME_TIMEOUT_DEFAULT_MS;
    if (cmd.startsWith("limit:home:")) {
      String rest = cmd.substring(11);
      int c = rest.indexOf(':');
      if (c < 0) {
        pwm = rest.toInt();
      } else {
        pwm = rest.substring(0, c).toInt();
        tmo = rest.substring(c + 1).toInt();
      }
    }
    pwm = constrain(pwm, 0, 255);
    if (pwm == 0) {
      respond("ERR: home needs a nonzero pwm", client);
      return true;
    }
    tmo = constrain(tmo, 500, HOME_TIMEOUT_MAX_MS);

    timedRun = false;
    homing = true;
    homeStartMs = millis();
    homeTimeoutMs = tmo;
    homeTargetIndex = indexCount + 1;
    homeResult = "none";
    m1SetRaw(1, pwm);
    respond("OK: homing pwm=" + String(pwm) + " timeout=" + String(tmo) + "ms", client);
    return true;
  }

  if (cmd.startsWith("limit:debounce:")) {
    int ms = cmd.substring(15).toInt();
    if (ms < 0 || ms > 250) {
      respond("ERR: debounce out of range (0-250)", client);
      return true;
    }
    limitDebounceMs = ms;
    respond("OK: debounce " + String(ms) + "ms", client);
    return true;
  }

  return false;
}

// ═══════════════════════════════════════════════════════════════════════════
//  BEAK TIMELINE
// ═══════════════════════════════════════════════════════════════════════════

void beakDrive(bool open) {
  beakDriveLevel(open ? beakPwmValue : 0);
}

// Apply a PWM level to the beak. 0 coasts, letting the spring close it.
// Both drive modes go through here: binary mode simply only ever uses 0 and
// beakPwmValue, while proportional mode uses the levels in between.
void beakDriveLevel(int pwm) {
  if (pwm > 0) {
    digitalWrite(BEAK_IN1, HIGH);
    digitalWrite(BEAK_IN2, LOW);
    analogWrite(BEAK_PWM, pwm);
  } else {
    digitalWrite(BEAK_IN1, LOW);
    digitalWrite(BEAK_IN2, LOW);
    analogWrite(BEAK_PWM, 0);
  }
}

void beakAbort() {
  beakPlaying = false;
  beakNextIdx = 0;
  beakExternalHold = false;
  if (beakCurLevel) {
    beakCurLevel = 0;
    beakDriveLevel(0);
  }
}

void beakTask() {
  if (!beakPlaying) return;

  unsigned long now = millis();

  // Reclaim the motor if a borrower went away without sending motor2:stop.
  if (beakExternalHold && (now - beakHoldStartedMs) >= BEAK_HOLD_MAX_MS) {
    Serial.println("beak: reclaiming motor — borrower never sent motor2:stop");
    beakExternalHold = false;
    beakDriveLevel(beakCurLevel);
  }

  if ((long)(now - beakStartMs) < 0) return;   // scheduled lead-in not reached
  unsigned long elapsed = now - beakStartMs;

  // Fast-forward past every event that is now due. A late loop iteration
  // lands on the CORRECT level instead of replaying stale events — this is
  // what makes the timeline immune to the old catch-up burst bug.
  bool advanced = false;
  while (beakNextIdx < beakEventCount && beakEvents[beakNextIdx] <= elapsed) {
    beakNextIdx++;
    advanced = true;
  }

  if (advanced) {
    int want = beakLevels[beakNextIdx - 1];   // level set by the last due event
    if (want != beakCurLevel) {
      beakCurLevel = want;
      // While a blink has the motor, track state but don't fight it — the
      // borrower's motor2:stop hands control back and reasserts this.
      if (!beakExternalHold) beakDriveLevel(want);
    }
  }

  if (beakNextIdx >= beakEventCount) {
    beakPlaying = false;
    beakExternalHold = false;
    if (beakCurLevel) {
      beakCurLevel = 0;
      beakDriveLevel(0);
    }
    Serial.printf("beak: timeline finished (%lums)\n", elapsed);
  }
}

// Returns true if the command was a beak command (handled).
bool handleBeak(const String& cmd, WiFiClient* client) {
  if (cmd == "beak:clear") {
    beakAbort();
    beakEventCount = 0;
    respond("OK: beak cleared", client);
    return true;
  }

  // beak:add:<ms>,<ms>,…        binary — each time toggles closed/full-gape
  // beak:addp:<ms>:<pwm>,…      proportional — explicit PWM per event
  //
  // Both fill the same arrays; binary just synthesises alternating
  // beakPwmValue / 0 levels. One runner then handles both.
  bool isAdd  = cmd.startsWith("beak:add:");
  bool isAddP = cmd.startsWith("beak:addp:");
  if (isAdd || isAddP) {
    String payload = cmd.substring(isAddP ? 10 : 9);
    int added = 0, dropped = 0, bad = 0;
    int start = 0;
    while (start < payload.length()) {
      int comma = payload.indexOf(',', start);
      String tok = (comma < 0) ? payload.substring(start) : payload.substring(start, comma);
      tok.trim();
      if (tok.length() > 0) {
        uint32_t t = 0;
        int lvl = 0;
        if (isAddP) {
          int colon = tok.indexOf(':');
          if (colon < 0) {
            bad++;
            if (comma < 0) break;
            start = comma + 1;
            continue;
          }
          t = (uint32_t)tok.substring(0, colon).toInt();
          lvl = constrain(tok.substring(colon + 1).toInt(), 0, 255);
        } else {
          t = (uint32_t)tok.toInt();
          // Binary: alternate full gape / closed, starting from closed.
          lvl = (beakEventCount % 2 == 0) ? beakPwmValue : 0;
        }
        if (beakEventCount < BEAK_MAX_EVENTS) {
          beakEvents[beakEventCount] = t;
          beakLevels[beakEventCount] = (uint8_t)lvl;
          beakEventCount++;
          added++;
        } else {
          dropped++;
        }
      }
      if (comma < 0) break;
      start = comma + 1;
    }
    String r = "OK: beak added=" + String(added) + " total=" + String(beakEventCount);
    if (dropped) r += " DROPPED=" + String(dropped) + " (max " + String(BEAK_MAX_EVENTS) + ")";
    if (bad) r += " MALFORMED=" + String(bad);
    respond(r, client);
    return true;
  }

  if (cmd == "beak:play" || cmd.startsWith("beak:play:")) {
    unsigned long leadIn = 0;
    if (cmd.length() > 10) leadIn = (unsigned long)cmd.substring(10).toInt();
    if (beakEventCount == 0) {
      respond("ERR: no beak timeline loaded", client);
      return true;
    }
    beakNextIdx = 0;
    beakCurLevel = 0;
    beakExternalHold = false;
    beakDrive(false);
    beakStartMs = millis() + leadIn;
    beakPlaying = true;
    respond("OK: beak playing events=" + String(beakEventCount) +
            " lead_in=" + String(leadIn) + "ms", client);
    return true;
  }

  if (cmd == "beak:stop") {
    beakAbort();
    respond("OK: beak stopped", client);
    return true;
  }

  if (cmd.startsWith("beak:pwm:")) {
    beakPwmValue = constrain(cmd.substring(9).toInt(), 0, 255);
    // Only meaningful for binary mode; proportional levels come from the host.
    if (beakCurLevel) { beakCurLevel = beakPwmValue; beakDriveLevel(beakPwmValue); }
    respond("OK: beak pwm=" + String(beakPwmValue), client);
    return true;
  }

  if (cmd == "beak:status") {
    String s = "OK: beak events=" + String(beakEventCount);
    s += " playing=" + String(beakPlaying ? "yes" : "no");
    s += " idx=" + String(beakNextIdx);
    s += " level=" + String(beakCurLevel);
    if (beakPlaying) {
      long el = (long)(millis() - beakStartMs);
      s += " elapsed=" + String(el) + "ms";
    }
    s += " pwm=" + String(beakPwmValue);
    s += " capacity=" + String(BEAK_MAX_EVENTS);
    respond(s, client);
    return true;
  }

  return false;
}

// ═══════════════════════════════════════════════════════════════════════════
//  COMMAND PROCESSING
// ═══════════════════════════════════════════════════════════════════════════

void respond(const String& msg, WiFiClient* client) {
  if (client) {
    client->println(msg);
  }
  Serial.println(msg);
}

void processCommand(const String& cmd, WiFiClient* client) {
  if (cmd == "ping") {
    respond("OK: pong", client);
    return;
  }

  if (cmd == "status") {
    unsigned long uptime = (millis() - bootTime) / 1000;
    int activeClients = 0;
    for (int i = 0; i < MAX_CLIENTS; i++) {
      if (clients[i] && clients[i].connected()) activeClients++;
    }
    String s = "OK: WiFi=" + WiFi.localIP().toString();
    s += " uptime=" + String(uptime) + "s";
    s += " clients=" + String(activeClients);
    s += " beak=" + String(beakPlaying ? "playing" : "idle");
    s += " bodylimit=" + limitStateName(limitState);
    // Signal strength, so "commands are timing out" can be told apart from
    // "the bird is too far from the AP" without reflashing to find out.
    // Rough guide: -30..-60 strong, -60..-70 usable, below -75 expect loss.
    // If this reads healthy and packets still drop, suspect interference or
    // the AP, not the bird's placement.
    s += " rssi=" + String(WiFi.RSSI()) + "dBm";
    respond(s, client);
    return;
  }

  if (cmd.startsWith("beak:")) {
    if (handleBeak(cmd, client)) return;
    respond("ERR: unknown beak command", client);
    return;
  }

  if (cmd.startsWith("limit:")) {
    if (handleLimit(cmd, client)) return;
    respond("ERR: unknown limit command", client);
    return;
  }

  if (cmd.startsWith("body:")) {
    if (handleBody(cmd, client)) return;
    respond("ERR: unknown body command", client);
    return;
  }

  if (cmd.startsWith("eye:")) {
    if (handleEye(cmd, client)) return;
    respond("ERR: unknown eye command", client);
    return;
  }

  if (cmd.startsWith("led:")) {
    if (handleLed(cmd, client)) return;
    respond("ERR: unknown led command", client);
    return;
  }

  if (cmd.startsWith("motor1:") || cmd.startsWith("motor2:")) {
    handleMotor(cmd, client);
    return;
  }

  if (cmd == "stop") {
    if (eyePhase != EYE_IDLE) eyeAbort("aborted");
    beakAbort();
    digitalWrite(HEAD_IN1, LOW);
    digitalWrite(HEAD_IN2, LOW);
    analogWrite(HEAD_PWM, 0);
    digitalWrite(BODY_IN1, LOW);
    digitalWrite(BODY_IN2, LOW);
    analogWrite(BODY_PWM, 0);
    respond("OK: stopped", client);
    return;
  }

  respond("ERR: unknown command", client);
}

void handleMotor(const String& cmd, WiFiClient* client) {
  int motorNum = cmd.charAt(5) - '0';
  int colon2   = cmd.indexOf(':', 7);

  String direction;
  int speed = 0;

  if (colon2 < 0) {
    direction = cmd.substring(7);
  } else {
    direction = cmd.substring(7, colon2);
    speed = cmd.substring(colon2 + 1).toInt();
    speed = constrain(speed, 0, 255);
  }

  int in1, in2, pwm;
  if (motorNum == 1) {
    in1 = HEAD_IN1; in2 = HEAD_IN2; pwm = HEAD_PWM;
  } else if (motorNum == 2) {
    in1 = BODY_IN1; in2 = BODY_IN2; pwm = BODY_PWM;
  } else {
    respond("ERR: invalid motor (use 1 or 2)", client);
    return;
  }

  bool driving = (direction == "forward" || direction == "backward");
  if (!driving && direction != "stop") {
    respond("ERR: bad direction (forward/backward/stop)", client);
    return;
  }

  // The beak and the eyes are the SAME motor (motor2: forward opens the beak,
  // backward blinks), so a blink physically has to borrow it mid-speech. It
  // BORROWS rather than cancels: the timeline's clock keeps running — so it
  // can't drift — and the beak resumes wherever the audio has got to as soon
  // as the borrower sends motor2:stop. Aborting here instead (as this used to)
  // meant any blink from an idle/annoying/auto daemon killed beak sync for the
  // rest of the utterance.
  // Body-cam bookkeeping. A manual motor1 command takes over from any homing or
  // timed run, and its on-time still has to land in the odometer — otherwise the
  // host's phase estimate silently loses track of movement that really happened,
  // which is exactly the kind of drift the index is there to prevent.
  if (motorNum == 1) {
    m1Accumulate();
    if (homing || timedRun) {
      homing = false;
      timedRun = false;
      homeResult = "aborted";
    }
    m1Dir = (direction == "forward") ? 1 : (direction == "backward") ? -1 : 0;
    m1Pwm = (m1Dir == 0) ? 0 : speed;
  }

  bool timelineActive = (motorNum == 2 && beakPlaying);
  if (timelineActive && driving) {
    beakExternalHold = true;
    beakHoldStartedMs = millis();
  }

  if (direction == "forward") {
    digitalWrite(in1, HIGH); digitalWrite(in2, LOW);
    analogWrite(pwm, speed);
  } else if (direction == "backward") {
    digitalWrite(in1, LOW); digitalWrite(in2, HIGH);
    analogWrite(pwm, speed);
  } else {  // stop
    digitalWrite(in1, LOW); digitalWrite(in2, LOW);
    analogWrite(pwm, 0);
  }

  if (timelineActive && !driving) {
    // Borrower finished — hand the motor back and restore whatever the
    // timeline says the beak should be doing at this instant, rather than
    // leaving it shut until the next scheduled transition.
    beakExternalHold = false;
    beakDriveLevel(beakCurLevel);
  }

  String resp = "OK: motor" + String(motorNum) + " " + direction + " " + String(speed);
  respond(resp, client);
}
