# Hardware — the breadboard between the bird and the software

What physically sits between Nigel's donor-toy mechanics and the software
stack: one ESP32, one motor driver, three repurposed limit switches, and a
USB cable. This documents the wiring as-built. The measurement background
lives in `docs/electronics/` (switch timing, cam calibration, donor-toy
reverse engineering).

## Parts

| Part | Role |
|------|------|
| Hasbro Squawkers McCaw (donor toy) | Body, beak, eyelids, both motors, position switches — all original mechanics |
| ESP32 DevKit v1 | Runs `nigel_firmware/nigel_esp32_production/`; talks to the host over its onboard CH340 USB serial |
| TB6612FNG dual H-bridge | Drives both DC motors; PWM per channel |
| Dell thin client (Linux) | Host: wake word, speech pipeline, API, LLM — see `HOW-IT-WORKS.md` |
| USB microphone (lavalier) | Input for the wake-word listener |
| Powered speaker on the host (`plughw:0,0`) | Nigel's voice — audio never routes through the ESP32 |
| USB wall charger (5 V) | Motor supply — a USB cable feeds TB6612 VM, separate from the ESP32's own USB link |

## ESP32 pin map

| GPIO | Firmware name | Goes to | Purpose |
|------|---------------|---------|---------|
| 16 | `HEAD_IN1` | TB6612 IN1 (ch. 1) | motor1 direction — **body** motor |
| 17 | `HEAD_IN2` | TB6612 IN2 (ch. 1) | motor1 direction |
| 4  | `HEAD_PWM` | TB6612 PWM (ch. 1) | motor1 speed |
| 18 | `BODY_IN1` | TB6612 IN1 (ch. 2) | motor2 direction — **head** motor (beak/eyes) |
| 19 | `BODY_IN2` | TB6612 IN2 (ch. 2) | motor2 direction |
| 21 | `BODY_PWM` | TB6612 PWM (ch. 2) | motor2 speed |
| 23 | `STBY_PIN` | TB6612 STBY | driver enable (held HIGH after boot) |
| 33 | `BODY_LIMIT_PIN` | body position switch | `INPUT_PULLUP` — switch closes to GND |
| 32 | `EYE_SWITCH_PIN` | eyelid open contact | `INPUT_PULLUP` — fires at lid-open |
| 25 | `EYE_CLOSED_PIN` | eyelid closed contact | `INPUT_PULLUP` — fires at max lid travel |
| 2  | `INDEX_LED_PIN` | onboard LED | visual sync marker for video calibration |

> ⚠️ **Naming warning** (also in the firmware source): the `HEAD_*`/`BODY_*`
> pin names are historical and **backwards** relative to the protocol.
> `motor1` (the *body* motor) drives the `HEAD_*` pins; `motor2` (the *head*
> motor: beak forward, eyelids backward) drives the `BODY_*` pins. The
> firmware's `BEAK_*` aliases exist so nobody has to remember this. Don't
> "fix" the names — the motor1/motor2 protocol is what's wired and deployed.

## The motor topology (what the toy gives you)

Two brushed DC motors, everything else is cams:

- **motor1 — body.** Leans/sways the body through a cam. A position switch
  on the cam (`GPIO 33`) gives the firmware odometry for homing and timed
  runs.
- **motor2 — head.** One motor, two mechanisms, selected by direction:
  **forward opens the beak** (against a return spring), **backward cycles
  the eyelids**. The spring return is why PWM acts as beak *position*
  control (torque vs. spring settles at a gape) — see `docs/BEAK_SYNC.md`.
- **Eyelid switches.** The lid cam closes contacts at lid-open (`GPIO 32`)
  and max-travel (`GPIO 25`). Lid cycles are ~150 ms with sub-3 ms contact
  closures — only the firmware is fast enough to see them, which is why all
  eye motion is firmware-timed (`docs/EYE_PRIMITIVES.md`).

All switches wire to GND and rely on internal pull-ups — no external
resistors. TB6612 logic side runs on the ESP32's 3V3; the motor side (VM)
is 5 V from a dedicated USB wall charger (a sacrificed USB cable), sharing
common ground with the ESP32. The toy's original motors are happy on 5 V,
and a phone charger delivers more stall current than they'll ever ask for.

## Host link

The DevKit's micro-USB is both power (logic side) and data. On the host, a
udev rule (`deploy/99-nigel-esp32.rules`) pins the CH340 to
`/dev/nigel-esp32`, and `esp32-bridge.service` exposes it as a TCP↔serial
bridge on `127.0.0.1:5000`. The firmware still contains its original WiFi
TCP server — production abandoned WiFi after an 18% packet-loss floor
(`deploy/nigel-api.service` has the story).

## Per-bird calibration

If you rebuild this on different hardware, the constants that will NOT
transfer are in `nigel_api/config.py` and documented in
`docs/BEAK_SYNC.md`: `beak_pwm_min` (motor deadband — walk PWM down until
movement stops), `beak_offset` (host audio-path latency), and the
`talk_body_*` cadence. Measure yours; don't copy mine.
