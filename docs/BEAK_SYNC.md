# Beak Sync — how it works

Nigel's beak moves in time with his speech. This describes the current design,
the settings, and how to calibrate them. Written up before experimenting with
proportional PWM drive, so the working baseline is on record.

## The design: the ESP32 owns the schedule

The host — the Mac in the lab, the Dell in production — computes when the beak
should open and close, uploads that whole
schedule to the ESP32 **before** playback, then sends exactly **one**
timing-critical message. The ESP32 runs the schedule off its own clock.

```
   nigel_api (audio.py)                          ESP32 firmware
   ────────────────────                          ──────────────
   compute_envelope(wav)          RMS envelope + magnitudes (one WAV pass,
                                   cached by path+mtime; the old
                                   compute_envelope_binary name was retired —
                                   this is the single function both drive
                                   modes below read from)
   envelope_to_transitions(...)   ms offsets (binary drive, the default)
   envelope_to_levels(...)        (time, pwm) pairs (proportional drive,
                                   beak_proportional=True)
        │
        ├── beak:clear ─────────────────────────►  discard old timeline
        ├── beak:add:120,340,890,… (chunked) ───►  fill the event array
        │      (round trips here are free —
        │       nothing is playing yet)
        │
        ├── spawn the audio player
        └── beak:play[:lead_ms] ────────────────►  start the clock
                                                   ↓
                                                  loop() steps the timeline,
                                                  fast-forwarding if late,
                                                  self-terminates closed
```

The beak starts **closed**, and each event time toggles it.

### Why not just stream motor commands?

That is what it used to do, and it drifted badly — worse the longer Nigel
talked. Each transition sent a motor command that waited for a TCP round trip;
whenever a round trip outlasted the gap to the next transition, the loop fell
behind and never caught up, then fired catch-up bursts that looked like random
flapping. There was also a plain bug: a 2.0s `pre_roll` sleep ran against WAVs
with only ~0.2s of leading silence, so the first ~2s of transitions all fired
at once.

The timeline makes drift structurally impossible: a late loop iteration
fast-forwards to the *correct* state rather than replaying stale events.
Measured across three recordings, there is no significant drift.

## The settings

All live in `~/.nigel_cache/nigel.conf`, hot-reloaded per playback, and
editable from the WebUI's **Beak Sync** card.

| Setting | Meaning | Notes |
|---|---|---|
| `beak_offset` | Timing shift in seconds. Negative = beak earlier. | Positive values route through `beak:play:<lead_ms>` to delay the timeline start. **Compensates for audio output latency — see calibration.** |
| `beak_threshold_pct` | RMS percentile counted as speech. | Lower = beak moves more often. |
| `beak_min_open_ms` | Movements shorter than this are dropped. | Quantised to the 50 ms envelope window, so anything under ~70 behaves identically. |
| `beak_min_closed_ms` | Gaps shorter than this are **bridged** (kept open). | Stops chatter inside a word. Raising it makes opens *longer*. |
| `beak_min_gap_ms` | Guaranteed **closed** time between movements. | The opposite operation: shortens the preceding open, and drops a movement if two can't be separated. **This is the knob for "he holds his beak open too long."** |
| `beak_pwm` | Motor PWM while open (0-255). | Currently fixed; see "Ideas" below. |

Env overrides at launch: `NIGEL_BEAK_SYNC=0` disables sync entirely,
`NIGEL_BEAK_LEAD_MS`, `NIGEL_BEAK_MIN_OPEN_MS`, `NIGEL_BEAK_MIN_CLOSED_MS`,
`NIGEL_BEAK_MIN_GAP_MS`.

## Mechanical reality

The beak closes on a **spring**, and it cannot physically keep up with
everything you command:

- Commanded open rate arrives at roughly **half** what you ask for.
- Duty cycle comes out roughly **1.4×** what you command.
- Commanding movements with short gaps makes adjacent opens **merge** into one
  long hang-open. That's what `beak_min_gap_ms` exists to prevent.

So there is a ceiling: you cannot get both a high movement rate and crisp
closes. Around 1.5-2 physical opens per second with a ~30% duty cycle looks
like talking; pushing past that produces a beak that hangs half-open.

## Calibrating the timing

`beak_offset` compensates for **audio output path latency** — the delay between
the player starting and sound actually emerging. This is a property of the
**output device**, not of Nigel:

- Display over HDMI (measured on an LG 4K HDR): **~300 ms**
- Bluetooth: expect **150-250 ms**, possibly more
- Built-in speakers: small

**Changing the output device invalidates the calibration.** Check the current
device with `SwitchAudioSource -c`. The Dell will need its own value.

## Measuring it properly (video analysis)

Eyeballing sync is unreliable; measuring it is not much harder. Recipe that
works, using ffmpeg plus numpy/pillow:

1. **Extract the audio:** `ffmpeg -i clip.MOV -map 0:a:0 -ac 1 -ar 16000 -sample_fmt s16 audio.wav`
2. **Find the open-beak signal.** Nigel's open mouth shows a bright orange-red
   interior that segments cleanly on `R-G`. Calibrate per recording — framing
   and lighting change between clips. Past clips separated at `R-G > 70` to
   `> 100`, giving thousands of pixels open versus ~0 closed.
3. **Stream every frame** and count mask pixels:
   `ffmpeg -i clip.MOV -vf scale=760:-1,crop=W:H:X:Y -pix_fmt rgb24 -f rawvideo -`
   into numpy. **Never use `-ss` seeking** — it isn't frame-exact. Stream from
   the start so frame N is exactly N/fps seconds.
4. **Correlate the continuous signals** — audio RMS at the video frame rate
   against beak openness. Do *not* binarise the video's audio with a
   percentile: it's a room recording through a phone mic, and AGC plus room
   noise reshape the envelope. Continuous correlation needs no threshold and is
   far stronger (r≈0.78 vs r≈0.38).
5. **Measure open/close durations** for the hang-open question.

Two traps: a fat, smeared beak signal biases the lag estimate *early* (it
correlates best when shifted back), so fix crispness before trusting a timing
number. And when polling the ESP32 from a script, resolve `esp-1.local` to an
IP **once** — mDNS costs seconds per connection — and consume the connect
banner before the first command, or every response is one behind.

A labelled contact sheet (crop the beak, tile ~40 frames into one image) is the
cheap way to establish open-vs-closed ground truth by eye without reading
hundreds of images.

## Speech vs animation

The beak and the eyes are the **same motor** — `motor2`, forward opens the beak,
backward blinks — so they cannot run at once. Animation therefore **pauses for
the duration of speech**: `speech_state.py` holds a counter raised for the
length of `play_wav`, and each animation loop calls
`DaemonManager._await_quiet()` before acting, then pushes its deadlines forward
by the time waited so nothing fires in a burst afterwards.

⚠️ That gate is an **in-process Python flag**. Anything talking to the ESP32
directly cannot see it — see the legacy scripts warning below. The firmware has
a backstop: a manual `motor2` command mid-timeline *borrows* the motor rather
than aborting, and the timeline reasserts state on the borrower's
`motor2:stop`, reclaiming after 1.5s if no stop arrives.

## Legacy scripts that used to bypass all of this — removed

`bin/nigel_beak_blink.py`, `bin/nigel_idle`, and `bin/nigel_annoying` used to
drive `motor2` directly over WiFi, predating this design and invisible to the
speech gate. All three were **deleted from the repo** once their behavior was
fully absorbed into `nigel_api` — idle/annoying animation into
`daemon_manager.py`, beak sync into `audio.py` — see `docs/EYE_PRIMITIVES.md`'s
migration checklist for the full history. If you ever find a copy still
running on the Dell (a stale `~/.local/bin/` deploy, a leftover cron job, or a
systemd unit nobody cleaned up), kill it — it would fight the beak timeline
for motor2, invisibly to the speech gate.

## Deploying to production (and the board swap)

Everything above was developed and measured on the **lab bird**. Moving it to
production is not just an rsync — several values are calibrated to *this* bird
and *this* machine.

### ⚠️ The board-swap trap — this happened, exactly as predicted

The swap is **done**: `esp-2` (which had all the current firmware) is now the
production bird, and the other board came to the Mac bench as `esp-1`.

The trap this section warned about then sprang. `bin/nigel-api-dev` defaulted
`NIGEL_ESP32_HOST=esp-2.local` on macOS, which after the swap is the *production*
bird — so the Mac dev API drove the live bird on every Play. Two things made it
worse than the warning anticipated:

- The prod-bird guard matched `10.0.0.137` as "the Dell". That was never the
  Dell (`nigel.local` is 10.0.0.206) — it was the ESP32's DHCP lease, and it
  followed the board to the bench. So the guard both missed the real prod board
  and would have cried wolf on the bench.
- Fixing the default in the script isn't enough. A dev server already running
  keeps its old environment — `--reload` reloads Python, not the shell. The
  corrected default only takes effect on a restart.

All three remediation steps were applied at the time:

1. ✅ Incoming bench board flashed with current firmware, `BOARD_HOSTNAME=esp-1`.
2. ✅ macOS default in `bin/nigel-api-dev` set to the then-bench board; the Linux
   default matched `deploy/nigel-api.service`.
3. ✅ The guard's `case` list keyed to the then-production board, no longer
   listing the bench board's DHCP lease.

The dashboard's Status card also shows a **Board** row now — the active host
plus the IP the board reports, in red when it is the production bird. Check it
before hitting Play.

### It happened again — 2026-08-01

The bench bird was promoted to production. This time the **boards did not move
between birds**: each board kept both its hostname and its mechanism, and it
was the *roles* that swapped. So the mapping simply inverted:

| | production | bench |
|---|---|---|
| before 2026-08-01 | `esp-2` / `10.0.0.92` | `esp-1` / `10.0.0.137` |
| **now** | **`esp-1` / `10.0.0.137`** | **`esp-2` / `10.0.0.92`** |

Because the mechanism travelled with the board this time, every calibration
constant is still attached to the hardware it was measured on — the cam period
table, `beak_pwm_min=155`, the eye switch numbers. They now describe the
*production* bird. The corollary bites `bin/bodycheck`: its baselines are
valid against `esp-1` only, which is the board you least want a harness
hammering. It defaults to the bench and needs `--allow-production` to do a
genuine regression check.

The same four places had to be updated, and they are the checklist for next
time: `bin/nigel-api-dev` (both platform defaults *and* the guard's `case`
list), `deploy/nigel-api.service`, `nigel_api/esp32.py`'s fallback, and the
dashboard's `isProd` regex in `nigel_api/static/index.html`. Plus the bench
tools that hardcode a host: `bodycheck`, `camtrace`. (`capture_squint.py`
also hardcoded one, but was removed from the repo in the audit-fixes
dead-code sweep — `measure_squint.py`, the video-analysis pass that remains,
sends nothing to the board.)

And the reload trap from last time still applies — a dev server that is already
running keeps its old `NIGEL_ESP32_HOST`. Restart it, don't rely on `--reload`.

**Refer to boards by hostname, never IP.** Every IP in this repo's history has
gone stale at least once.

### Per-bird calibration — do NOT copy these across

| Setting | Why it differs |
|---|---|
| `beak_offset` | Compensates for **audio output path latency**, a property of the machine and its output device. The lab value (+0.13) was measured against a Mac playing to an LG display. The Dell's path is different — measure it. Bluetooth would add another 150-250ms. |
| `beak_pwm_min` | The **motor's deadband**, per unit. 155 is this bird's. Find the other's by driving `motor2:forward` at descending PWM until movement stops. Too low is the worst case: it creeps the beak open without letting the spring shut it. |
| `talk_body_*` | Cadence is taste, but PWM interacts with each bird's linkage stiffness. |

### Behaviour changes to expect on first deploy

- **`talk_body` defaults to `True`** — the production bird will start moving its
  body during speech. Set it `False` in the Dell's `nigel.conf` if you'd rather
  introduce that deliberately.
- **`beak_proportional` defaults to `False`** — production gets binary drive
  until you enable it, which is intentional since proportional was only
  evaluated in the lab.

### Check before you go

- Confirm no stray copy of `nigel_idle`, `nigel_annoying`, or
  `nigel_beak_blink.py` survives anywhere on the Dell (`~/.local/bin/`,
  systemd units, crontab). All three were removed from the repo; a leftover
  copy would drive `motor2` directly, invisibly to the speech gate, and fight
  the beak timeline.
- `python3 -m pytest tests/ -v` on the Dell after the rsync.
- Play one long script end to end and confirm the beak animates all the way
  through — that's how the 512-event capacity bug showed up, and long content is
  the only thing that exposes it.

## Ideas not yet built

**Proportional PWM drive.** Instead of binary open/closed, modulate PWM with
audio amplitude. The spring return makes PWM an effective *amplitude* control
(motor torque versus spring force settles at a position), and the Squawker
Talker does exactly this, so it should read as more lifelike. Would need: an
amplitude timeline of `(time, level)` pairs rather than bare transitions,
firmware to `analogWrite` per step, a PWM floor for motor deadband, and care
with the 512-event array (~440 events for a 22s clip at 50 ms steps). A
2-3 level version — quiet/mid/loud — would capture most of the benefit for far
fewer events.
