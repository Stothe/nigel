# Nigel — Switches & Motion Primitives (MEASURED)

Measured: 2026-07-28, bench bird, head harness rewired and verified end-to-end.
Everything here is from live runs against the production firmware
(`nigel_firmware/nigel_esp32_production`, at commit 437f8d0), not from upstream
docs. Where this contradicts `SQUAWKERS_LIMIT_SWITCH_INTEL.md`, this wins.

**Standing precondition: the head must be rigidly anchored.** An unanchored
head flexes under motor torque and absorbs exactly the travel that presses the
closed-switch contact. Symptom is precise: the switch counts fine under hand
actuation (13/13 that session) and counts **zero** across dozens of driven
cycles. No firmware setting recovers this; supporting the head fixed it
instantly. The same applies inside the skin — mount the head the way the stock
plastic shell did.

---

## Switch map

| GPIO | Firmware name | Measured behavior |
|------|---------------|-------------------|
| 32 | `EYE_SWITCH_PIN` ("open") | Multi-lobe cam **pulser**. ~2 contacts per counted lid cycle; free-runs ~16 pulses/s at PWM 255. Closures are sub-3 ms — counted by ISR pulse-grouping (`EYE_PULSE_GAP_US`), so `eye:debounce` has no effect on the count. |
| 25 | `EYE_CLOSED_PIN` (end-stop) | ~2 contacts per lid cycle at speed. ISR `CHANGE`-counted, no debounce dependence. First contact per boot sets the sticky `eyeClosedSeen`, which unlocks blink PWM > 180. |
| 33 | `BODY_LIMIT_PIN` | Fires in **both** body directions: ~1.6–1.8 edges/s during `body:run` at PWM 255 (measured +19 backward, +22 forward over 12 s each). |

Identification is behavioral, not by label or wire colour: the pulser is the
line that free-runs ~16/s during a lid-direction drive; the end-stop is the one
that clicks ~2/cycle. If a connector swap "changes nothing", the swap didn't
actually move the signals — the pulser signature always tells you which switch
is on which pin.

Head connector (6-wire, traced on the production bird): pin 1 = open switch,
pin 2 = closed switch, pin 6 = **common ground — single point of failure**.
Unplugging pin 6 kills both eye sensors at once AND silences the brush-noise
signature, which reads as "motor not turning" from the pin side.

## Lid park states

The cam holds position unpowered, so wherever the motor stops is a pose:

- **On the GPIO 32 contact** (`raw=0`): true open rest. The verified
  "eyes open" pose.
- **On/near the GPIO 25 contact** (`closed_raw=0`): closed/squint zone.
  Resting here looks like a squint — **and that squint is max lid travel**
  (bench, 2026-07-31): the contact is a single ~6 ms momentary burst per
  cycle (`eye:ctrace`, raw-edge trace of GPIO 25), and driving past it with
  firmware overdrive (`eye:close:<pwm>:<tmo>:<overdrive_ms>`, 0–400 ms,
  tested across the range) never closes further — extra drive only runs on
  toward reopening. There is no fuller "closed" in this mechanism; the
  overdrive arg remains in the firmware but nothing uses it.
- **Both pins HIGH**: parked mid-travel between lobes — also a squint.

## Verified motion recipes

- **Blink**: `eye:blink:n:150` — exact cycle-counted blinks via switch
  alternation. **150 is the visually-reliable full-blink PWM** (bench,
  2026-07-31): at 255 the count is still exact but momentum coasts the cam
  past the stop and the lids settle half closed even after the re-park.
  After any reboot the 180 cap is back: run `eye:blink:1:180` once — the
  closed contact during it lifts the cap (`eye:close` cannot prime it: the
  firmware refuses that seek while the switch is unseen).
- **Park open**: `eye:open` (default PWM 120 as of 437f8d0). At the old
  default 160 the mechanism coasts one cam lobe past the contact — a visible
  squint; 120 stops dead on it. A seek-to-open only lands at *true* open when
  started from the closed contact (the pulser has multiple lobes, so "next
  contact" from an arbitrary phase is an arbitrary lobe). The reliable sequence
  from an unknown pose is `eye:close` → `eye:open`. The daemon does this
  automatically after every timed blink (`_park_eyes_open` in
  `nigel_api/daemon_manager.py`).
- **Squint**: `eye:squint[:<pwm>[:<timeout_ms>]]` (2026-07-31) —
  switch-referenced partial close: runs until the closed contact triggers,
  keeps driving until the raw-edge burst has been quiet 10 ms ("no longer
  detected"), stops and holds. Replaces the old timed `eye:squint:<ms>`,
  which could never guarantee a pose. `result=squint`.
- **Body**: `body:run:<forward|backward>:<pwm>:<ms>`; `limit:status` edges
  advance in both directions.
- **Motor sharing**: motor2 forward = beak, motor2 backward = lids. Motor1 =
  body.

## Failure-mode playbook (all diagnosed live, 2026-07-28)

| Symptom | Cause | Fix |
|---------|-------|-----|
| Switch counts by hand, zero under drive | Unanchored head absorbing travel | Anchor the head. Not firmware. |
| Both eye pins dead AND no brush-noise edges on 32 during drive | Motor not turning, or common ground (head pin 6) unplugged | Reseat connector; the noise signature is the tell that the motor circuit is live |
| Connector swap changes nothing | Swap didn't move the signals, or the break is elsewhere in that line | Identify switches by pulse signature, then meter the dead line end-to-end |
| Motor commands arriving during bench tests with prod stopped | Forgotten dev daemon on the Mac (`uvicorn nigel_api.main:app`, port 8501, `--reload`) | `pgrep -fal uvicorn` on the Mac, not just the Dell |
| Blink `result=done` but bird visibly squints | Full-speed coast parked the cam in the 25 zone | Always park after blinks (`eye:open`); daemon now does |

## Known noise floor

Motor brush EMI sprays **+300 to +3,000 raw edges per blink** onto the switch
lines, and a line parked on its contact chatters thousands of counts while
idle. Counting survives this because of ISR pulse-grouping, but the planned
hardware fix is a ~100 nF ceramic across the eye motor terminals — the Baby
Squawkers PCB ships exactly this cap for exactly this reason (see
`SQUAWKERS_BABY_INTEL.md`).

`eye:debounce` is **not persisted** — reboots reset it to 5 ms. It only shapes
the debounced level readouts (`eye=open/closed`), never the ISR counts.
