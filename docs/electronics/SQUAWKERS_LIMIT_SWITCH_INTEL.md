# Squawkers McCaw — Limit Switch / Position Switch Intel

Research date: 2026-07-26
Scope: internal position-sensing switches on the Hasbro FurReal Friends "Squawkers McCaw"
(UK/EU market name: "Squawkers McGraw"), ~2006–2010, and how body motor motion is bounded.

---

## Bottom line

The body/torso motor has exactly **one** position-sensing switch, and it is not on the torso —
it is the switch on the **left leg**, and the only substantive public description of it is one
sentence: it "is pressed at certain positions during the parrot's body movement." The best
primary source (the playfultechnology reverse-engineering repo) treats it as a plain dry
contact pair — one signal wire, one ground, read with `INPUT_PULLUP` — and its body homing
routine is simply "start the motor and stop when the leg switch changes state." That confirms
the architecture Steve suspected (single motor + cam stack + one switch marking a known pose)
and confirms the electrical interface is a passive contact, **not** a resistor divider.

What is genuinely undocumented is everything quantitative: whether the switch is
normally-open or normally-closed, how many times it actuates per body cycle, whether it is a
momentary cam pulse or a latching end-of-travel stop, and its pulse width. No teardown,
forum thread, or Hasbro patent I could reach answers those. **The multimeter procedure below
is therefore the real deliverable** — Steve will have to characterize this switch himself, and
it is a 15-minute bench job. One important safety finding surfaced along the way: the
reference implementation reads these switches on ESP32 pins 34/35/36/39, which are
input-only and have **no internal pull-ups at all**, so copying that code verbatim will not work.

---

## Confidence-rated findings

### Architecture and motor count

**CONFIRMED — Two DC motors total; motion is multiplexed by a cam system and motor direction.**
> "All the movements are controlled via only two DC hobby motors. By using a clever CAM
> system, reversing the direction of the motors can trigger different actuators."

Body/hip motor drives "Wings and fully body tilt" (White/Grey wires). Head motor drives
"Eyelid and mouth movement" (Blue/Purple wires).
Source: https://github.com/playfultechnology/SquawkersMcGraw (README)

**CONFIRMED — This is the single-motor-plus-cam-stack architecture Steve described.** Reversing
direction selects which actuator the cam engages, rather than each function having its own motor.
Source: as above.

### The body/torso position switch — priority question 1

**CONFIRMED — The body motor's position feedback is the "leg switch", and there is only one of them.**
> "Leg switch, located on the left leg, is pressed at certain positions during the parrot's
> body movement."

This is the complete extent of the public description. Note "positions" is plural and vague.
Source: https://github.com/playfultechnology/SquawkersMcGraw (README)

**CONFIRMED — The reference firmware uses the leg switch as a stop/home signal for the body motor.**
From `SquawkersMcGraw.ino`, verbatim:
```cpp
const byte legPin = 35; // Blue wire
```
```cpp
void calibrateBody(){
  moveBody(0);
}
```
```cpp
else if(sensor.getPin() == legPin) {
  Serial.println(sensor.isPressed() ? "Leg pin pressed" : "Leg pin released");
  stopMoving();
}
```
`calibrateBody()` does nothing but start the motor in direction 0; the leg-switch callback is
what stops it. That is a homing routine: **run until the switch changes, then stop.**
Source: https://github.com/playfultechnology/SquawkersMcGraw/blob/master/SquawkersMcGraw/SquawkersMcGraw.ino

**LIKELY — The switch is treated as a momentary landmark, not a latching limit.** The callback
above calls `stopMoving()` on *both* the pressed and released edges — the author did not care
which edge, only that a transition occurred. That is how you write code for a momentary
cam-actuated switch that pulses as the cam lobe passes, not for a latching end-of-travel switch
(where you would only care about one edge and would need to reverse off it). This is an
inference from code style, not from a teardown photo. Source: as above.

**LIKELY — Body motion is bounded by the switch, not by a timer.** `moveBody()` contains no
delay, no timeout, and no stop condition — it only sets direction and writes full PWM:
```cpp
digitalWrite(bodyMotorPins[0], dir);
digitalWrite(bodyMotorPins[1], 1-dir);
analogWrite(bodyMotorPins[2], 255);
```
The switch callback is the sole mechanism that ends the movement. Source: as above.
Caveat: this also means the reference firmware has **no timeout guard** — if the switch never
fires, the motor runs indefinitely. Steve should add one (see wiring implications).

### Switch inventory — priority question 2

**CONFIRMED — Four switch/sensor inputs total in the reverse-engineered design,** plus a
separate light sensor on its own daughterboard:

| Function | Wire colours (per README) | Reference pin | Senses |
|---|---|---|---|
| Tongue switch (head) | 2x Blue (one is ground) | 36 | User press on tongue (input, not position) |
| Eyelid limit — fully open | 2x Orange (one is ground) | 39 | Head-motor end of travel |
| Eyelid limit — fully closed | 2x Purple (one is ground) | 34 | Head-motor end of travel |
| Leg switch (left leg) | Blue | 35 | **Body-motor position** |
| Light sensor | Red, Black, Grey, White | — | Ambient light, separate daughterboard |

> "one is pressed when eyes are fully-open (2x Orange wires, one is ground), and one switch
> pressed when they are fully-closed (2x Purple wires, one is ground). When neither switch is
> pressed, eyes are in the neutral position."

Source: https://github.com/playfultechnology/SquawkersMcGraw

So: the **eyes** get a proper two-switch bracketing pair (open limit + closed limit, with a
neutral dead zone between). The **body** gets a single switch. The **wings** and **beak** get no
dedicated switch at all — they are cam-slaved to the two motors.

**WARNING — the two sources contradict each other on eye wire colours.** The README says
orange = fully-open and purple = fully-closed. The code comments say the opposite:
`eyesClosedPin = 39; // Orange wire` and `eyesOpenPin = 34; // Purple wire`. One of the two is
wrong. Do not trust either without ringing it out. (This does not affect the leg switch, but it
is a good calibration on how much to trust the wire-colour table generally.)

### Wire colours and connector pinout — priority question 3

**LIKELY — The leg/body switch is a Blue wire pair.** The code comments `legPin = 35; // Blue
wire`. Independently, a Flickr teardown labels a blue wire as "Body Transmission (side)
(limit switch?)" — note the documenter's own question mark. Note also that the tongue switch is
*also* a blue pair, so colour alone does not disambiguate; the leg pair runs in the leg/body,
the tongue pair runs into the head.
Sources: https://github.com/playfultechnology/SquawkersMcGraw/blob/master/SquawkersMcGraw/SquawkersMcGraw.ino
and https://www.flickr.com/photos/48154193@N00/albums/72157637653178033

**SPECULATIVE — The original Hasbro board used discrete per-switch nets labelled SWn.** A
Flickr teardown references silkscreen designators SW2, SW6, and SW7, with SW7 associated with
the body transmission. This suggests discrete switch nets rather than a multiplexed bus, but I
could not read the photos directly to verify the numbering or trace the nets.
Source: https://www.flickr.com/photos/48154193@N00/albums/72157637653178033

**NOT DOCUMENTED — No connector housing type, pin count, or pin order is published anywhere I
could find.** The Flickr album contains a photo titled "Body Switch Termination" which likely
shows exactly this, but photo content is not machine-readable and the album has no textual
pinout. Steve may want to open that album manually:
https://www.flickr.com/photos/48154193@N00/albums/72157637653178033

### MEASURED — the head connector pinout, Jul 28 2026

This closes the "NOT DOCUMENTED" gap directly above. As far as I can tell it is
not published anywhere.

**The 6-wire connector running from the head down the LEFT side of the body
carries the eye switches, wired directly to them:**

| Pin | Function |
|-----|----------|
| 1 | eyes OPEN switch |
| 2 | eyes CLOSED switch |
| 3 | not identified |
| 4 | not identified |
| 5 | not identified |
| 6 | common ground (shared by both switches) |

Pins 3–5 are **unidentified, not unused** — nothing here should be read as a
claim that they are spare.

**How it was found:** by tracing the connector on the *production* bird, which
is out of service. A broken unit is the better specimen for this — the wires
can be followed without risking a working one.

**Why it could not be found on the dev bird:** the common ground on pin 6 was
broken there, so continuity tests against it came back dead and the pins could
not be mapped.

### Practical consequence: pin 6 is a single point of failure

Both switches return through pin 6. A break there takes out **both** eye
switches at once, and the symptom is indistinguishable from two independently
unwired switches — an ESP32 input with `INPUT_PULLUP` idles HIGH whether the
switch is missing, disconnected, or simply at rest. There is no signal to
distinguish "not wired" from "wired but no ground return".

So on a bird still using the factory harness, when an eye switch reads
permanently inactive, check continuity from pin 6 to ground BEFORE suspecting
the switch or the solder joint at the pin.

**The dev bird does not use the harness at all** — its switches were removed
from the harness and run directly to the ESP32. That is why its open switch on
GPIO 32 works normally (blink counts asked 1/2/3 came back 1/2/3, which needs a
good return path) despite the harness ground being broken, and it means the
pin 6 warning above does not apply there. The broken harness ground on dev cost
nothing operationally; it only blocked using dev to identify the pinout, which
is what sent the investigation to the production bird in the first place.

### Electrical characteristics — priority question 4 (the one that matters most)

**CONFIRMED — The switches are simple dry contacts, one signal + one ground. Not a resistor
network, not an analog divider.** This is stated explicitly and unambiguously:
> "each of the sensors illustrated actually consists of a pair of wires - one input signal, and
> one ground wire (with the controller having onboard INPUT_PULLUPs for when the inputs are not
> triggered)."

Source: https://github.com/playfultechnology/SquawkersMcGraw (README)

This is the single most useful confirmed fact for Steve's wiring decision: **a digital input
with a pull-up is the correct interface, not an ADC pin.** Corroborated by the code, which puts
all four sensors through `pinMode(sensorPins[i], INPUT_PULLUP)` and reads them with the Button2
library (digital edge detection), never `analogRead()`.

**LIKELY — Effectively normally-open (contact closes to ground when actuated).** With
`INPUT_PULLUP` plus Button2's default active-LOW convention, "pressed" means the pin was pulled
LOW, i.e. the contact shorted the signal wire to ground. If the switch were closed at rest, the
pin would read "pressed" at rest and the body would refuse to move at all. Rated LIKELY not
CONFIRMED because no source states the contact configuration directly and Button2's polarity can
be overridden — verify with the meter, it takes 10 seconds.

**NOT DOCUMENTED — Whether the *original Hasbro* board pulled these up, and to what voltage.**
The reverse-engineering project drives the switches from its own microcontroller pull-ups, having
already discarded the stock board. Since Steve has also removed the stock board, this is moot as
long as he owns both ends of the contact — but see the meter procedure for how to confirm the
switch's "ground" wire is a real isolated return and not the motor return.

### Multiplexing — priority question 5

**LIKELY — Not multiplexed or shared.** The reference design gives each of the four switches its
own dedicated microcontroller pin with its own ground wire, and the Flickr silkscreen
designators suggest discrete SWn nets on the stock board. No source describes a shared
scan matrix, a common-line arrangement, or a resistor-ladder-on-one-ADC scheme.
Sources: as above. Rated LIKELY because absence of evidence for multiplexing is not proof; ring
out the ground wires against each other to confirm (procedure below).

### Patents — a dead end

**CONFIRMED NEGATIVE — Hasbro's animatronic patents do not document a cam-position switch.**
US7207859B1 "Realistic animatronic toy" (assignee: Hasbro Inc, filed 2005-04-28) contains **no**
mention of leaf switches, microswitches, cam-lobe position detection, end-of-travel sensing, or
home-position homing. Its only cam-adjacent protective feature is a "spring loaded clutching
mechanism ... operative to protect the motor from a stall condition." Switches appear only as
*user* inputs ("One or more actuatable switches or sensors provide inputs to the electronic
control circuit"), not position feedback.
Source: https://patents.google.com/patent/US7207859

> **⚠ ATTRIBUTION CORRECTED, 2026-07-27.** This section originally said the patent "describes
> exactly the relevant architecture", implying it covers Squawkers. **It does not.** The patent's
> own text reads: *"A preferred embodiment of the doll is available from the Assignee herein under
> the product name 'FurReal Friends Newborn'"*, in a sentence describing *"a newborn animal such
> as a dog or cat"*. Verified term counts in the full text: **parrot 0, beak 0, McCaw 0.** So this
> is the Newborn puppy/kitten platform patent, not a bird patent at all.
>
> The section's CONCLUSION is unaffected and if anything strengthened — the patent literature does
> not answer questions about Squawkers' cam-position switch, and now we know it is not even about
> the same product. But "describes exactly the relevant architecture" was wrong, and it was
> repeated verbally as though the architecture had been confirmed from a primary source.
>
> Details in `SQUAWKERS_BABY_INTEL.md`, where this patent is genuinely load-bearing.

Practical read: the patent literature will not answer Steve's questions. Do not spend more time
there.

### The state of the hacking scene — read this before hunting for more docs

**CONFIRMED — The mainstream Squawkers hacking approach discards the original switches entirely.**
The dominant conversion path replaces the stock motors with hobby servos, at which point
position feedback comes from the servo and the original limit switches are cut out and thrown
away. Representative example: "Custom servo operated Squawkers Mccaw body motor conversion"
(https://www.youtube.com/watch?v=bMfT8Q_-C0w). This is *why* the switches are so thinly
documented — almost nobody keeping notes has needed them.

Steve's approach (keep the original DC motors + gearbox, drive with TB6612, reuse the original
switches) is the minority path. The playfultechnology repo is the only public project I found
that takes it, and it is a single data point that (a) targets the UK-market "McGraw" variant and
(b) has a latent ESP32 pull-up bug (below), so it should be treated as a strong hint rather than
a validated reference.

**Sources I could not retrieve** (all had long Squawkers conversion threads per search snippets,
all now blocked): HalloweenForum.com and HauntForum.com are both behind a Tollbit paywall
returning HTTP 402; Light-O-Rama forums returned HTTP 403. If Steve has browser access, these
three threads are the most likely place additional switch detail exists:
- https://www.halloweenforum.com/threads/wip-squawkers-remake-for-pirate-yarrrd-2016.146919/
- https://www.hauntforum.com/threads/squawkers-mccaw-hack.10008/
- https://forums.lightorama.com/topic/36919-animatronic-hacking-into-a-robotic-parrot/

One search snippet from the HalloweenForum thread did surface and is worth recording, though I
could not read it in context and therefore rate it **SPECULATIVE**: "There is a limit switch and
if the cam doesn't get back to proper position beak might not open next operation." If accurate,
that describes the *head* motor's cam needing to park at home — a useful warning that parking
position matters mechanically, not just cosmetically.

---

## MEASURED — dev bird body switch, bench, Jul 26 2026

**Six of the nine gaps below are now closed by measurement**, not inference. Method: switch
wired as a dry contact from GPIO 33 to GND on board `esp-1`, characterized with the `limit:*`
commands in `nigel_esp32_production.ino` (ISR edge capture, `micros()` ring buffer). No
multimeter needed — the firmware instrument was enough.

### Result

**The body switch is a normally-open, momentary cam pulse — one closure per cam revolution.**
It is a home-position index, NOT an end-of-travel limit.

| Quantity | PWM 180 | PWM 120 | ratio |
|---|---|---|---|
| Closure duration | ~62 ms | ~97 ms | 1.56 |
| Revolution period | ~3.78 s | ~6.26 s | 1.66 |
| Duty cycle closed | ~1.6% | ~1.6% | — |

Contact bounce is **microsecond scale** — bursts of 3–154 µs at each transition, far shorter
than the 0.1–5 ms typical of a leaf switch. Bounce never exceeded 154 µs across every run.

**The body cam holds its position when the motor stops** — it does not spring back the way the
beak does (observed directly on the dev bird, Jul 26 2026). This is load-bearing for control
design: a cam-phase estimate stays valid across idle periods, so homing is needed only at boot,
when the starting position is genuinely unknown, or when the estimate's confidence has decayed.
Had it sprung back, every pose move would have had to begin with a full re-home.

### How we know it is mechanical and not motor noise

This mattered, because µs-scale bounce looks a lot like electrical pickup:

1. **Noise floor is zero.** 830 s idle, then 8 s idle with the motor off: 0 edges.
2. **Lead unplugged, motor driven hard** (both directions, 6 s each at PWM 180): **0 edges**,
   versus 12 edges with it connected. The ESP32 is not picking up motor noise by itself.
3. **Both timescales scale together with motor speed.** Dropping PWM 180→120 stretched the
   closure by 1.56× and the revolution period by 1.66× — the same factor. Induced electrical
   noise tracks motor current and PWM switching; it does not stretch a *pair* of independent
   mechanical intervals by one common ratio. This is the decisive evidence.
4. **Period is highly reproducible** — successive revolutions measured 3797.7 ms and 3769.1 ms,
   0.75% apart.
5. **Direct duty confirmation** — polling the debounced state 207 times during a slow run caught
   `closed` on 4 samples, 1.9%, against 1.57% predicted from 98 ms / 6.26 s.

### The raw signal has spurious dips — debounce is load-bearing

A later 30 s run at PWM 120 logged **36 raw ISR edges but only 4 indices**. The four genuine
closures were all present and all ~96 ms as expected; between them were brief LOW dips that
recovered before the ISR's own `digitalRead` could sample, appearing in the trace as consecutive
same-level entries. Several occur per revolution.

The 5 ms debounce rejected every one of them, which is why the index count came out clean — and
it cross-checked: 4 indices plus 4604 ms of leftover travel is ~4.7 revolutions in 30 s, a
~6.4 s period against the 6.26 s measured independently.

This is a stronger argument for the debounce value than the original margin calculation. A 1 ms
window — the value the reference project ships — would likely have counted some of these dips as
real indices, and a false index corrupts the cam position estimate outright. Debounce here is not
cosmetic noise-tidying; it is what makes the index trustworthy.

### Consequences for control logic

- **You must catch the edge, not poll the state.** At 1.6% duty a polling loop misses the
  closure ~98% of the time. This is why the ISR exists; don't replace it with `digitalRead` in a
  loop.
- **Debounce 5 ms** is the right setting: 30× margin over the worst bounce seen (154 µs) and
  ~8× headroom under the shortest closure (62 ms at PWM 180). Extrapolating, even PWM 255 should
  hold a closure near 40 ms, so 5 ms stays safe. The reference project's 1 ms is unnecessarily
  tight; anything above ~20 ms starts eating real closures at speed.
- **Homing needs a park offset.** One pulse per revolution marks a cam angle, and gap 7 below is
  still open — nobody knows how that angle relates to the visually neutral pose. Expect
  "run until edge, then continue N ms" rather than "stop on the edge."
- **A timeout is mandatory.** Since this is an index rather than a limit, nothing mechanically
  stops the motor. If the switch or its wiring fails, a run-until-edge loop runs forever.

### Still open after this session

Gaps 5, 6, and 9 below (physical switch type, connector pinout, production revisions) — none
matter for control logic. Gap 7, the cam-angle-to-pose relationship, is the one worth measuring
next, and it needs eyes on the bird rather than a firmware trace.

---

## What nobody documents

> Gaps 1, 2, 3, 4, and 8 are **ANSWERED** by the measured section above; gap 7 is partially
> addressed. Kept here as written for provenance — this was the state of knowledge from
> documentation alone, before anything was measured.

These are genuine gaps. No source I reached answers any of them:

1. **Momentary pulse vs latching limit** for the leg/body switch. Inferred as momentary from
   code style only.
2. **How many actuations per full body cycle.** The README's "certain positions" is plural,
   which hints at more than one, but nothing quantifies it. This is the single most important
   unknown for Steve's control logic — one pulse per revolution means a simple home index;
   several means he needs to count or discriminate them.
3. **Pulse width in milliseconds** at any given motor duty cycle. Determines the maximum safe
   debounce time. The reference project's `setDebounceTime(1)` (1 ms) is suspiciously short and
   looks like an untuned default rather than a measured value.
4. **Normally-open vs normally-closed** as a physical fact.
5. **Switch physical type** — leaf/blade switch vs snap-action microswitch vs contact pads on a
   flex PCB. Affects contact bounce duration and expected contact resistance.
6. **Connector housing type, pin count, and pin order** for the switch harness.
7. **Cam geometry** — where in the body cycle the switch fires relative to the visually neutral
   pose. Steve may find the switch trips somewhere other than the pose he wants to park in, in
   which case he needs a fixed offset (run N ms past the switch) rather than stopping on it.
8. **Whether the switch ground is isolated** from the motor return. Unaddressed by every source;
   matters a great deal for false triggering.
9. **Production revisions.** Squawkers had a multi-year run and at least two market names
   (McCaw / McGraw). Nothing documents whether the switch arrangement changed between
   revisions. Steve's unit may not match the repo's unit.

---

## How to characterize it with a multimeter

This is the part that actually answers the open questions. Budget 15–20 minutes. Do all of
Phase A with **all power removed** — no batteries, ESP32 unpowered, TB6612 unpowered.

### Phase A — static identification (power off)

**A1. Isolate the switch pair.**
Find the two wires leaving the left leg / body transmission area (expect a blue pair). Unplug
them from anything, or at minimum unplug the harness from Steve's new board so nothing else is
in parallel. Any parallel path will corrupt every reading below.

**A2. Resistance across the two switch wires, at rest.**
Meter in resistance mode (200 Ω range, or continuity/beep). Probe wire-to-wire.

| Reading at rest | Interpretation |
|---|---|
| Open circuit / "OL" / no beep | **Normally-open dry contact.** Expected case. |
| 0–2 Ω / solid beep | **Normally-closed dry contact.** Inverts all your logic. |
| ~100 Ω – 100 kΩ, stable | **Resistor in series or a divider network** — do not treat as a dry contact; go to A4. |
| Reading that drifts or won't settle | Probably a wet/dirty contact or you are reading through the motor winding. Recheck A1. |

Note the exact value if it is not open or dead-short. A real switch contact should read
< 5 Ω closed. Anything in the tens or hundreds of ohms closed means dirty contacts (clean it)
or an unexpected series resistor.

**A3. Ring out the "ground" wire claim.**
Probe each switch wire against the battery-negative / chassis ground net, still powered off. One
of the two should read near 0 Ω to ground (that is the shared return); the other should read
open at rest. If **both** read open to ground, the switch is fully floating — good news, Steve
owns both ends and can wire it however he likes. If both read near 0 Ω, you have a wiring
error or a closed switch.

**A4. Rule out a resistor network for good.**
With the stock board disconnected, measure each switch wire to ground and to the V+ rail. A dry
contact gives open on both (except the return wire to ground). If you find a defined resistance
to V+, that pull-up lives on a board somewhere — find out which board, because if it is on a
daughterboard Steve is keeping, it may fight his ESP32 pull-up or pull the line to 5 V.
**This is the check that prevents putting 5 V into a GPIO.**

**A5. Check ground isolation from the motor.**
Probe the switch's ground wire against each of the two body-motor terminals. You want **open**.
If the switch return is common with a motor terminal or shares the motor's return path, motor
current will move the switch's ground reference and cause false edges under load. If it is
shared, plan on a dedicated return wire back to the ESP32 ground, plus an RC filter.

**A6. Confirm no multiplexing.**
Probe the leg switch's ground wire against each *other* switch's ground wire (tongue, eyes). If
they are all common, that is just a shared ground — fine. Then probe the leg switch's *signal*
wire against every other switch's signal wire: all should be open. Any continuity between two
signal wires means a shared/scanned arrangement and changes the whole approach.

### Phase B — mechanism characterization (still no board power)

**B1. Count actuations per body cycle.**
Meter in continuity/beep mode across the switch pair. Now rotate the body mechanism **by hand**
through one complete cycle — turn the motor shaft or the exposed gear, slowly, and listen.

- Count the beeps per full cycle. **This answers gap #2.** One beep per revolution = clean home
  index. Two or more = multiple landmarks, and Steve will need to count edges or use timing to
  tell them apart.
- Note *where* in the cycle each beep starts and stops relative to the visible pose. If the beep
  does not coincide with the pose Steve wants to park in, he needs a post-switch offset.

If the mechanism will not backdrive by hand, drive the motor from a bench supply current-limited
to a few hundred mA at 2–3 V so it creeps, and watch the meter. Do not use the beep function at
speed — see B3.

**B2. Momentary vs latching — the decisive test.**
Rotate until the switch actuates (beep on / state change). Then **keep rotating in the same
direction.**

- If the switch releases again and the meter returns to its rest state → **momentary
  cam-actuated pulse.** The lobe passed under the follower. This is the expected result.
- If it stays actuated no matter how much further you rotate → **latching / true end-of-travel
  limit.** You must reverse to clear it, and your firmware must never command further travel in
  that direction while it is asserted.
- If it stays actuated and the mechanism physically refuses to rotate further → hard end stop.
  Treat as a genuine limit and reverse off it immediately; do not keep driving or you will stall
  the motor and cook the TB6612.

Also record the actuation **arc**: how many degrees of rotation the switch stays closed for. A
wide arc (tens of degrees) is easy to catch; a narrow one (a few degrees) means fast polling and
tight debounce.

**B3. Measure the pulse width at operating speed.**
The meter cannot do this — its continuity function is far too slow and will miss short pulses.
Use the ESP32 itself. Wire the switch per Phase C, then run a sketch that attaches an interrupt
(or polls in a tight loop) and prints `micros()` at every edge. Drive the body motor at the PWM
duty Steve actually intends to use, and log a few full cycles.

From the log, extract: shortest closed duration, shortest open duration, and the interval
between successive genuine actuations. Then:

- **Debounce must be shorter than the shortest genuine pulse** — a good target is one quarter of
  it. If the pulse is 40 ms, debounce 5–10 ms is safe. The reference project's 1 ms is likely
  too *short* to reject contact bounce (typical mechanical bounce is 1–5 ms), so if edges look
  doubled in the log, raise it.
- If the shortest genuine pulse turns out to be under ~10 ms, mechanical debounce alone will not
  discriminate reliably; add the RC filter from Phase C and consider requiring a minimum stable
  time before accepting an edge.

**B4. Watch for electrical noise under load.**
With the motor running, log edges while the switch is *not* being actuated. Any edges you see
are noise — from brush arcing coupling into the switch wire. If present, that is what the RC
filter and the motor-terminal capacitors in Phase C are for. Do this test before trusting any
homing routine.

---

## Wiring implications for ESP32

### Read this first — a real bug in the reference implementation

The playfultechnology firmware assigns the four switches to **GPIO 34, 35, 36, and 39** and then
calls `pinMode(pin, INPUT_PULLUP)`. On the ESP32, GPIO 34–39 are **input-only pins with no
internal pull-up or pull-down hardware whatsoever.** That `INPUT_PULLUP` call silently does
nothing on those pins. Any switch wired that way sits on a floating input and will read garbage
unless something else happens to hold it.

Do not copy those pin assignments. Steve has two options:

1. **Preferred:** move the switch inputs to pull-up-capable GPIOs (any of GPIO 4, 5, 13, 14, 16,
   17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33 — avoiding whatever the TB6612 already uses, and
   avoiding the strapping pins 0, 2, 12, 15) and use `INPUT_PULLUP` normally.
2. If a 34–39 pin must be used, fit an **external 10 kΩ pull-up to 3.3 V** and declare the pin
   `INPUT`.

Also note GPIO 34–39 cannot be pulled *down* internally either, and pins 6–11 are the SPI flash
— never use those.

### Case 1 — dry contact, normally-open (the expected case, per A2/A3)

This is what the evidence points to and it is the easiest to wire.

- One side of the switch to **ESP32 GND**. Other side to a pull-up-capable GPIO.
- `pinMode(legSwitchPin, INPUT_PULLUP)` — internal ~45 kΩ.
- Logic: idle = HIGH, actuated = LOW.
- **Add an external 10 kΩ pull-up to 3.3 V in parallel** anyway. The ESP32's internal pull-up is
  weak and high-impedance, which makes a long unshielded wire running alongside a PWM'd motor
  harness an excellent antenna. The stiffer pull-up materially reduces false triggers.
- **RC low-pass:** 10 kΩ series resistor into the GPIO plus 100 nF from GPIO to GND gives a
  ~1 ms time constant. Cheap insurance against brush noise. Only fit this if B3 shows genuine
  pulses comfortably longer than a few ms — it will smear very short pulses.
- **Debounce: 5–10 ms** as a starting point, then tune against the B3 measurement. Do not ship
  the reference project's 1 ms without checking for doubled edges.
- Because Steve owns both ends of the contact and one end is his own ground, there is **no
  overvoltage risk on the GPIO** in this configuration. This is the main reason to prefer it.

### Case 2 — dry contact, normally-closed (if A2 reads a dead short at rest)

Same wiring as Case 1. Only the firmware changes: idle = LOW, actuated = HIGH.
Invert the logic and, if using a Button2-style library, set the active level explicitly rather
than relying on the default.

One operational advantage worth noting: NC gives free broken-wire detection. If the line reads
idle-HIGH when it should be idle-LOW, the harness is open. Worth an assertion at boot.

### Case 3 — switch line still tied to surviving stock electronics at 5 V (if A4 finds a pull-up to V+)

**Do not connect this to a GPIO directly.** ESP32 GPIOs are 3.3 V and not 5 V tolerant.

- Best fix: cut the switch free of the stock circuitry entirely and revert to Case 1. Steve has
  already replaced the control board, so there is rarely a reason to keep a stock pull-up.
- If the line must stay: divide it down (e.g. 10 kΩ / 20 kΩ from the line to GND, tap the
  junction → 5 V becomes 3.33 V) or use a proper level shifter or an
  opto/MOSFET buffer. A bare series resistor plus the ESP32's clamp diode is not an acceptable
  level shift.

### Case 4 — resistor network / analog divider (if A2 reads a stable mid-range resistance)

The evidence says this is **not** the case here — the primary source explicitly describes
signal-plus-ground contact pairs read with `INPUT_PULLUP`. But if the bench measurement
contradicts that:

- Read on an ADC1 pin (GPIO 32–39). **Do not use ADC2 pins (GPIO 0, 2, 4, 12–15, 25–27) — ADC2
  is unavailable whenever Wi-Fi is active,** which for Nigel it always is.
- Confirm the divider's maximum output stays under 3.3 V before connecting; add a top divider if not.
- Sample with averaging (8–16 reads), map to bands with hysteresis between them, and treat any
  reading outside the known bands as a fault rather than the nearest match.
- The ESP32 ADC is noisy and non-linear near the rails; keep band boundaries well away from
  0 and 4095, and calibrate on the actual unit.

### How this maps onto Nigel's existing firmware

`nigel_firmware/nigel_esp32_production/nigel_esp32_production.ino` already implements most of
what this research recommends. Reconciling the two:

**Already correct — no change needed:**
- `BODY_LIMIT_PIN 33` is a good choice and sidesteps the 34–39 trap entirely: GPIO33 has an
  internal pull-up, is not a strapping pin, and is ADC1_CH5 (so it keeps working with Wi-Fi up).
- The ISR-based edge capture (`limitIsr` → `limitTraceUs` / `limitTraceLvl` ring, `IRAM_ATTR`,
  timestamp-and-return) **is** the Phase B3 instrument. Steve does not need to write a logging
  sketch — `limit:status` and the trace ring already answer gaps #2 and #3 directly.
- Keeping the trace raw while deriving the debounced state separately in `limitTask()` is the
  right call for characterization: chatter stays visible instead of being filtered into a
  clean-looking lie.
- `limit:adc` via `analogReadMilliVolts()` covers Case 4 without rewiring — a good hedge given
  that the divider possibility could not be ruled out from photos alone.
- The wiring comment's warning about not feeding 5 V into the pin matches finding A4. Keep it.

**Revised guidance in light of the research:**
- `limitDebounceMs = 3` is a reasonable characterization default (deliberately short so brief cam
  pulses survive), and it is already better-reasoned than the reference project's 1 ms. But 3 ms
  sits inside the typical 1–5 ms mechanical bounce window, so expect doubled edges in the trace.
  Once B3 gives a real shortest-pulse figure, raise it to roughly one quarter of that — likely
  5–10 ms for normal operation. Keep the 3 ms value available as a diagnostic mode rather than
  making it the operating value.
- Nothing in the evidence contradicts the dry-contact-to-GND assumption the sketch is built on,
  and it is now **CONFIRMED** by the primary source rather than assumed. The `⚠️ WIRING` comment
  can be upgraded from a caution to a statement, but only after A2/A4 confirm it on Steve's
  specific unit — the repo documents a UK "McGraw", not necessarily this one.
- Consider adding the parallel external 10 kΩ pull-up to 3.3 V. The internal pull-up is ~45 kΩ
  and the leg harness runs alongside PWM'd motor wiring; the stiffer pull-up is the cheapest
  false-trigger reduction available. The ISR will faithfully record noise edges either way, so
  run B4 first and only fit it if the trace shows spurious edges under load.

**Still missing from the firmware:**
- A **timeout** on any switch-terminated body move (see below). The trace tells you what the
  switch did; it does not stop the motor if the switch never fires.
- A **post-switch offset** for park position, once B1 reveals where the switch fires relative to
  the desired neutral pose.

### Firmware guards to add regardless of switch type

- **Timeout on every switch-terminated move.** The reference `moveBody()` has none: if the
  switch fails or the mechanism jams, the motor runs forever. Cap it (e.g. 1.5× the longest
  observed full-cycle time from B1) and treat expiry as a fault — stop the motor, flag it, do
  not retry blindly.
- **Stall protection.** A cam that reaches a hard stop with the motor still driving will draw
  locked-rotor current. Either sense current or rely strictly on the timeout above.
- **Home on boot, but bounded.** Mirror `calibrateBody()`'s intent — drive until the switch
  edge — but with the timeout, and log whether homing succeeded so a failure is visible rather
  than silent.
- **Post-switch offset.** If B1 shows the switch fires somewhere other than the desired park
  pose, coast a measured number of milliseconds past the edge before braking, and store that
  offset as config so it can be tuned without a reflash.
- **Prefer brake over coast when stopping on the switch** (TB6612 short-brake, both inputs
  HIGH), so the park position is repeatable rather than dependent on momentum.

---

## Source list

Primary:
- https://github.com/playfultechnology/SquawkersMcGraw — README, the single best public source
- https://github.com/playfultechnology/SquawkersMcGraw/blob/master/SquawkersMcGraw/SquawkersMcGraw.ino — firmware; pin map, homing routine, switch handling
- https://patents.google.com/patent/US7207859 — Hasbro, filed 2005-04-28. Confirmed *negative* on cam-position switches, AND confirmed to be the FurReal Friends **Newborn** (dog/cat) patent rather than a Squawkers one — see the correction note above

Secondary / partially readable:
- https://www.flickr.com/photos/48154193@N00/albums/72157637653178033 — 38-photo teardown ("Body Switch Termination", "Body Transmission Solenoid board", "Top of Body Motor"); worth opening manually, no textual pinout
- https://www.youtube.com/watch?v=bMfT8Q_-C0w — servo conversion of the body motor; evidence the scene discards the switches
- https://en.wikipedia.org/wiki/Squawkers_McCaw — release date/model background only

Unreachable (paywalled/blocked as of 2026-07-26) — most likely to hold additional detail:
- https://www.halloweenforum.com/threads/wip-squawkers-remake-for-pirate-yarrrd-2016.146919/ (HTTP 402, Tollbit)
- https://www.hauntforum.com/threads/squawkers-mccaw-hack.10008/ (HTTP 402, Tollbit)
- https://forums.lightorama.com/topic/36919-animatronic-hacking-into-a-robotic-parrot/ (HTTP 403)

---

## SUPERSEDED IN PART — see the measured primitives doc, Jul 28 2026

The open questions this doc poses about the eye switches (normally-open vs
normally-closed, actuations per cycle, pulse width, momentary vs latching) were
answered by live measurement on the rewired bench bird. The canonical reference
is now `SWITCHES_AND_MOTION_PRIMITIVES.md` in this directory: switch map by
GPIO with measured signatures, lid park states, verified blink/park recipes,
and a failure-mode playbook. Where the two documents disagree, the measured doc
wins.
