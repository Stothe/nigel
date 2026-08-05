# Official Eye Primitives

Settled 2026-07-31 on the bench (esp-1), all switch-referenced, all timed on
the ESP32. This is the contract: **every lid movement goes through these
primitives.** No host-timed `motor2:backward` runs, no host sleeps in a
motion path — WiFi jitter is tens of ms, the lid cycle is ~150 ms, and the
switch closures are sub-3 ms. Only the firmware can see them.

Measured background: `docs/electronics/SWITCHES_AND_MOTION_PRIMITIVES.md`
(canonical). Design history: `docs/superpowers/specs/2026-07-31-eye-blink-primitives-design.md`.

## The vocabulary

| Motion | Firmware | Host (DaemonManager) | HTTP |
|--------|----------|----------------------|------|
| Blink ×n | `eye:blink:<n>:<pwm>` — closed contact fires, then open contact fires, stop. ISR-counted. | `_do_blink(cfg)`, `_do_double_blink(cfg)`, `blink_eyes(pwm, count)` | `POST /nigel/eyes/blink` `{pwm, count}` |
| Squint (held) | `eye:squint[:<pwm>]` — run until the closed contact triggers, keep going until it is no longer detected (raw-edge burst quiet 10 ms), stop and hold. | `squint_eyes(pwm=120)` | `POST /nigel/eyes/squint` |
| Squint beat | (composed — no firmware command) | `_do_squint(cfg)`, `squint_beat(cfg=None)` | — |
| In-speech blink | `eye:blink:1:<pwm>` at a scheduled offset | `_run_blink_schedule()`, `plan_blink_schedule()` | — |
| Open (re-reference) | `eye:open` — seek the open contact; **idempotent** (no-op when already parked on it). | `open_eyes()`, `_park_eyes_open()` | `POST /nigel/eyes/open` |
| Status | `eye:status` (key=value line), `eye:ctrace` (closed-pin raw edge trace) | `_eye_status()`, `_wait_eye_idle(timeout)` | — |

## Invariants (the why behind each)

- **`blink_pwm = 150`.** Counted blinks are switch-exact at ≤150; at 255 the
  count is still exact but momentum coasts the cam and the lids settle half
  closed. 80–140 is the deliberate slow band (~200 ms/cycle at 80). Defaults
  live in `nigel_api/config.py` ×3 and `~/.nigel_cache/*.conf`.
- **Cap priming.** After an ESP32 reboot, blink PWM is capped at 180 until
  the closed switch fires (`closed_sw=unseen` in `eye:status`). The primer
  is `eye:blink:1:180` → `eye:open` (`_prime_eye_cap()` does this; every
  host primitive calls it). `eye:close` can NOT prime — the firmware refuses
  that seek while the switch is unseen.
- **There is no "fully closed."** The closed contact fires at max lid
  travel; driving past it (firmware overdrive arg, tested 0–400 ms) only
  runs on toward reopening. Squint IS the held pose. The overdrive arg and
  `eye:close` remain in firmware as bench tools; nothing in the host uses
  them.
- **Squint is soft.** No lock, no flag: any blink runs a full cycle and
  lands back at open, so blinks naturally reset a squint.
- **The squint beat occupies the blink slot.** Timer-driven squints are rolled
  inside the blink branch of each loop, never on a timer of their own — an
  independent timer could fire a blink into the middle of a hold. The two rolls
  are independent, so the effective rate is
  `(1 - double_blink_chance) * squint_chance`.
- **A hold yields to speech.** `_hold_unless_speech` slices the wait; speech
  starting mid-hold abandons the exit blink and leaves the squint standing.
  The next scheduled blink clears it, but that is not "soon": the
  interrupted beat still reschedules `next_blink` normally, and the loop
  then blocks out the rest of the utterance before that blink can fire — in
  practice the squint can stand ~38-50s post-interruption. A lingering
  squint beats a stolen beak.
- **Sequencing is poll-based.** Fire the command, then `_wait_eye_idle()`
  polls `eye:status` for `phase=idle`. A late poll costs nothing — the
  firmware already stopped the motor.
- **Motor sharing.** motor2 forward = beak, backward = lids. The animation
  daemons still hold off entirely during speech (`_await_quiet`) — but the
  speech path itself now moves the lids, so "nothing touches the eyes while
  he talks" is no longer true. The firmware self-arbitrates via
  `beakExternalHold`.
- **Every path that clears `beakExternalHold` must re-assert `beakDriveLevel(beakCurLevel)`.**
  `beakTask()` keeps advancing the timeline through a hold but does not drive
  the motor, so `beakCurLevel` can describe a level the beak never physically
  reached. Releasing without re-asserting leaves the beak shut until the *next*
  scheduled transition — a whole swallowed syllable. `motor2:stop` and the
  `BEAK_HOLD_MAX_MS` reclaim always did this; the eye state machine did not,
  which is what made in-speech blinks freeze the beak. All five eye-side
  releases now go through `eyeReleaseBeakHold()`. Teardown paths
  (`beakAbort`, timeline-finished, `beak:play` init) are exempt — they are
  ending the timeline, not handing it back.
- **Blinks during speech are placed, not scheduled by a loop.** The animation
  daemons still hold off entirely while `is_speaking()` (`_await_quiet`).
  In-speech blinks come from the speech path itself, off the same smoothed
  envelope that builds the beak timeline, so they land in real silences.
  `beakExternalHold` holds the beak for the lid movement and resumes the
  timeline on its original clock, so the sync cannot drift.
- **Squints never run inside speech.** Measured: the longest interior silence
  in a real utterance is 1450 ms; a squint beat needs 1.5-4 s. Squints live
  only in the gaps between utterances.

## Migration checklist — COMPLETE (2026-07-31)

Every lid movement now goes through the vocabulary above. What the sweep did:

- [x] `nigel_api/main.py` — ask-pipeline "thinking" gesture was
  `motor2:backward:190` + host sleep + stop. Now
  `daemon_mgr.blink_eyes(read_idle_conf().blink_pwm)`, so it inherits the
  dashboard's idle blink speed instead of a hardcoded 190.
- [x] `nigel_api/main.py` — `POST /nigel/auto/test-blink` removed, along with
  `BlinkTestRequest`. It was the last blind-timed path, kept only as the A/B
  baseline; that comparison is settled. The dashboard's Test Blink button now
  posts to `/nigel/eyes/blink`, the same primitive the auto daemon runs.
- [x] `blink_dur` removed from `IdleConfig`, `AnnoyingConfig`, and
  `AutoModeSchema`, plus both dashboard "Dur" inputs. Nothing read it once
  blinks became firmware-timed. Conf files and `auto_modes.json` that still
  carry the key are ignored, not rejected (`hasattr` guard / pydantic
  default-ignore), so no prod migration step is needed.
- [x] `bin/nigel_idle`, `bin/nigel_annoying`, `bin/nigel_beak_blink.py` —
  deleted. All three were superseded by `daemon_manager.py` and
  `nigel_api/audio.py`; keeping timed-blink code around is what this
  migration exists to end. `bin/ask-bird`'s two `nigel_beak_blink.py` call
  sites now use `beakplay`, which is what the rest of the script already used.
- [x] `bin/capture_squint.py` — removed in the audit-fixes dead-code sweep
  (commit `c92a580`). It sent the OLD `eye:squint:<ms>:<pwm>` form, which
  since 2026-07-31 parses the first arg as PWM; the primitive it
  characterised no longer exists, and it had no remaining callers or tests.
  Its role — lid-travel measurement — now lives in `bin/measure_squint.py`
  (the video-analysis pass) and `bin/campro`, neither of which sends
  anything to the board.
- [x] Grep gate: `grep -rn "motor2:backward" nigel_api/ bin/` returns only
  comments explaining what was replaced; `grep -rn "eye:squint:[0-9]" bin/`
  returns only a narrative comment in `measure_squint.py` (a video-analysis
  tool that sends nothing). Enforced by
  `tests/test_eye_blinks.py::TestLegacyBlindPathsAreGone`, which greps for a
  `send_cmd` carrying `motor2:backward` rather than the bare string — the
  comments are meant to stay.

Still in firmware as bench tools, deliberately unused by the host:
`eye:close` (and its overdrive arg), `eye:ctrace`. `bin/switchtest` and
`bin/blink_pwm_sweep.py` are bench scripts and may use them.

Prod deploy reminder: the Dell's `~/.nigel_cache/*.conf` may pin old
`blink_pwm` values — check on deploy (`grep blink_pwm ~/.nigel_cache/*.conf`).
