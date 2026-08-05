# Talker/ESP Head-Motor Relay — Wiring Walkthrough

Beginner-level guide to installing the SPDT relay that lets the Squawker
Talker and the ESP32 share Nigel's head motor without fighting each other.

Companion: the design rationale lives in `docs/NIGEL_BACKLOG.md` under
"Talker/ESP head motor coexistence".

## The problem this solves

Nigel's head motor does two jobs depending on direction:

- **Forward** → beak opens (the Talker drives this, in time with speech)
- **Backward** → eyes blink (the ESP32 drives this, on an 8–20 s timer)

If both controllers are wired to the same motor leads at once, they fight: the
Talker's forward drive cancels the ESP's reverse command and the eyes never
blink. A relay fixes it by giving exactly one controller the motor at a time.

**Why not the 74HC4066 that was originally planned?** It's a *signal* switch —
about 25 mA maximum per channel and tens-to-hundreds of ohms of on-resistance.
The head motor pulls hundreds of milliamps, more at stall. The motor wouldn't
move and the chip would latch up. A relay carries motor current on real metal
contacts. (The 4066 you ordered becomes a spare.)

## How it behaves

The relay sits on **motor lead A** and picks who is connected:

| Relay state | Contact | Who drives the motor |
|---|---|---|
| De-energized (default, idle) | COM→**NC** | **Talker** — beak follows speech, ESP uninvolved |
| Energized (ESP asserts GPIO27) | COM→**NO** | **ESP32** — blinks and twitches |

The default matters: if the ESP is rebooting, crashed, or unplugged, the relay
falls back to the Talker and the beak keeps working.

The firmware handles the switching automatically — **any** `motor2` drive
command grabs the relay first, and `motor2:stop` hands it back about 400 ms
later. The daemon needs no changes.

## Parts

- 1-channel **SPDT** 5 V relay module, 3 screw terminals, no JD-VCC jumper.
  **Verified empirically:** the module is **ACTIVE-HIGH** (GPIO27 high →
  energized) and the firmware is already set for it (`RELAY_ACTIVE_LOW false`).
  Terminal map, numbering them **1-2-3 left to right**:

  | Terminal | Role | Connects to |
  |---|---|---|
  | **1** | NC | Talker HEAD-A (default path) |
  | **2** | **COM** | motor lead A |
  | **3** | NO | ESP TB6612 motor2 OUT_A |

  Derived from continuity: 1↔2 closed when de-energized, 2↔3 closed when
  energized — terminal 2 is in both pairs, so it's COM.
- 3 jumper wires for the module's VCC / GND / IN pins
- 1 free ESP32 GPIO — **GPIO27** (no boot-strapping function, safe to use)

## Wiring

⚠️ **Do the low-voltage side first and test it before touching the motor
wires.** A clicking relay with nothing connected can't break anything; a
miswired motor lead can.

### Step 1 — Power and control (motor still untouched)

1. Module **VCC** → **5 V** (the lonely binary's 5 V side — the coil needs 5 V
   even though the ESP's logic is 3.3 V).
2. Module **GND** → ground, shared with the ESP.
3. Module **IN** → ESP32 **GPIO27**.
4. If the module has a **JD-VCC jumper** near the power pins, leave it in its
   factory position (that setting shares the coil supply with the logic
   supply, which is what this wiring assumes).

**✅ Test — listen for clicks.** With the firmware flashed:

```
relay:status     → OK: motor_owner=Talker ...
relay:grab       → audible click
relay:release    → audible click back
```

No click on `relay:grab`? Check 5 V at the module's VCC pin and that IN really
lands on GPIO27. The module's own LED usually lights when energized.

**✅ Test — confirm the contacts with the meter.**

⚠️ **Learn from the first attempt — two traps wasted a lot of time here:**

1. **Bare screw terminals read open.** The screw head often isn't in the
   current path until a wire is clamped. **Clamp a jumper wire into each of
   the three terminals and probe the wire ends instead.**
2. **The firmware's 30-second safety timeout auto-releases the relay** — which
   is longer than it takes to reposition probes across three terminal pairs,
   so a slow measurement silently reads the *released* state every time. This
   produced a completely false "the relay never switches" conclusion.
   **Fix: park the probes on ONE pair and don't move them**, then have the
   relay cycled repeatedly (15 s per state) and watch the reading change.

With probes parked on **2↔3**, cycling `relay:grab` / `relay:release` should
make continuity appear and disappear in step with the commands:

| Command sent | 1↔2 (COM–NC) | 2↔3 (COM–NO) |
|---|---|---|
| `relay:release` (idle) | closed | open |
| `relay:grab` | open | closed |

Also note: the green LED tracks the relay state and the red one is power, but
LEDs and clicks both proved misleading during bring-up — **the continuity
reading is the only ground truth.**

### Step 2 — The motor lead (only after step 1 passes)

Currently both controllers connect to the same motor leads. You're going to
break lead A and route it through the relay.

1. **Disconnect motor lead A** from both the Talker's HEAD-A output and the
   TB6612's motor2 OUT_A.
2. **Terminal 2 (COM)** ← motor lead A (the wire going to the motor itself).
3. **Terminal 1 (NC)** ← Talker **HEAD-A** output.
4. **Terminal 3 (NO)** ← TB6612 **motor2 OUT_A**.
5. **Motor lead B stays exactly as it is** — shared between the Talker's
   HEAD-B and the TB6612's motor2 OUT_B. Don't change it.

Screw terminals: strip about 5 mm, insert, tighten firmly, then tug each wire
gently to confirm it's held.

## Test sequence

Run these in order — each one proves a different half works.

**1. ESP path (blink).** Send:

```
motor2:backward:200
```

Expect: a relay click, then the motor drives (eyes). Then:

```
motor2:stop:0
```

Expect: motor stops, and about 400 ms later a second click as the motor goes
back to the Talker. Confirm with `relay:status` → `motor_owner=Talker`.

**2. Talker path (beak).** With the ESP idle, play audio into the Talker. The
beak should follow speech normally, with no relay clicking at all — the ESP
isn't involved.

**3. Both, interleaved.** Let the idle daemon run so blinks fire on their
timer while speech happens. Blinks should interrupt for their fraction of a
second and hand the beak straight back.

## ⚠️ Important: turn off the software beak sync

The daemon has its *own* software beak sync (it analyzes the WAV and pulses
`motor2:forward`). With the Talker installed that's redundant — and worse, it
makes the ESP grab the relay for the entire utterance, so the Talker never
gets to drive the beak at all.

The codebase already has the switch, in `nigel_api/audio.py`:

```
NIGEL_BEAK_SYNC=0
```

Default is *enabled* on Linux (the Dell) and *disabled* on macOS — the comment
in that file already notes "the Squawker Talker owns beak motion
independently." So **when the Talker goes into the Dell-driven bird, set
`NIGEL_BEAK_SYNC=0` in the Dell's environment** (the systemd unit at
`deploy/nigel-listen.service` is the natural place).

Symptom if you forget: the beak moves during speech but stiffly/wrongly, the
relay is held the whole time, and `relay:status` shows `motor_owner=ESP`
throughout an utterance.

## Firmware reference

| Command | Effect |
|---|---|
| `relay:grab` | ESP takes the head motor |
| `relay:release` | hand it back to the Talker |
| `relay:status` | who owns it, hold time, polarity, pin |
| `stop` | emergency stop — also frees the relay immediately |

Automatic behavior: any `motor2:forward`/`motor2:backward` grabs the relay
(with a 15 ms contact-settle delay); `motor2:stop` schedules a hand-back
400 ms later. Rapid command bursts keep the relay held rather than chattering
it. A 30-second safety timeout force-releases if something upstream never
sends a stop.

Tuning constants live at the top of
`nigel_firmware/nigel_esp32_production/nigel_esp32_production.ino`:
`RELAY_PIN`, `RELAY_ACTIVE_LOW`, `RELAY_SETTLE_MS`, `RELAY_LINGER_MS`,
`RELAY_MAX_HOLD_MS`.

## Failure modes

- **No click ever** — 5 V missing at VCC, IN not on GPIO27, or polarity
  inverted (`RELAY_ACTIVE_LOW`).
- **Clicks constantly during speech** — software beak sync still enabled; set
  `NIGEL_BEAK_SYNC=0`.
- **Beak dead, eyes work** — NC and NO are swapped, or the Talker's HEAD-A
  isn't landing on NC.
- **Eyes dead, beak works** — NO isn't connected to the TB6612's motor2 OUT_A.
- **Both dead** — COM isn't connected to the motor lead, or lead B got
  disturbed during step 2.
- **Relay clicks but motor doesn't move** — check lead B; it carries the
  return path for both controllers and is easy to knock loose.
