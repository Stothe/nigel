# Nigel Ask-Bird Architecture

## Overview

Nigel runs entirely on the Dell thin client (nigel.local). The system accepts text or voice input,
routes through a multi-tier dispatch chain, generates TTS audio locally, and drives physical motors
(beak, eyes, body) synchronized with speech output.

## Dispatch Chain

When a question arrives, it flows through these handlers in order. The first match wins.

```
QUESTION
  |
  v
[1] Routines (handle_*) ──────────────────> play audio ──> DONE
  |                                            |
  | no match                                   |  impersonation,
  v                                            |  "make me X", parrot taunts, greetings
[2] Tier 1: check_drink_cache() ────────────> speak_cached() ──> DONE
  |                                            |
  | no match (29 drinks)                       |  instant, exact recipe match
  v
[3] Tier 2: check_rec_cache() ──────────────> speak_cached() ──> DONE
  |                                            |
  | no match (10 dynamic pools + 16 static)    |  instant, fuzzy-matched QA
  v
[4] Tier 3a: check_drink_db() ───────────────> speak_cached() ──> DONE
  |  (only on drink-format questions)          |
  | no match / not a drink question            |  Kapu Tracker DB (localhost:8521)
  v
[5] Tier 3b: ask_local_llm() or               nigel-voice ──> play_audio() ──> DONE
     ask_local_recommend()                        |
     (with body animation + stalling)             |  novel questions, ~5-45s
```

## Audio Pipeline

```
Text answer
  |
  v
nigel-voice / speak-pi
  |  edge-tts (en-GB-RyanNeural) -> /tmp/bird_tts.wav
  |  ffmpeg shrill chain (pitch + parrot EQ + bitcrush + loudnorm) -> /tmp/bird_out.wav
  v
beakplay <wav>  ──POST /nigel/audio/play──►  nigel_api/audio.py: play_wav()
                                                  |
                                                  |  compute_envelope() — one pass over the WAV,
                                                  |  RMS per 50ms window, cached by (path, mtime)
                                                  v
                                              envelope_to_transitions() / envelope_to_levels()
                                                  |  smoothing (min_open/min_closed/min_gap ms),
                                                  |  coarsened if it would overflow the firmware's
                                                  |  2048-event array
                                                  v
                                              upload_beak_timeline()  ──beak:clear, beak:add[p]──►  ESP32
                                                  |                        (fills the timeline; nothing
                                                  |                         is playing yet, so round trips
                                                  |                         here cost nothing)
                                                  v
                                              spawn audio player (paplay/afplay)
                                                  |
                                                  ├──beak:play[:lead_ms]──► ESP32 runs the schedule off
                                                  |                        its own clock (motor2 forward)
                                                  ├── talking_body_loop        (motor1, background task)
                                                  └── _run_blink_schedule      (motor2 backward, in-speech
                                                                                blinks placed in measured
                                                                                silences — same t=0 as
                                                                                beak:play)
```

Beak sync is **ON by default on every platform** — `NIGEL_BEAK_SYNC=0` opts
out to audio-only playback with no ESP32 commands at all. See
`docs/BEAK_SYNC.md` for the full design, the mechanical constraints, and
per-bird calibration.

## Motor System

Nigel drives two motors via an ESP32 microcontroller. **Production** talks
to it over USB serial via `esp32-bridge.service` (a TCP↔serial bridge on
`127.0.0.1:5000`, board at `/dev/nigel-esp32`) — since 2026-08-02 the
board's mDNS hostname is no longer in this data path at all. **Mac dev**
talks directly over WiFi TCP to a bench board (`esp-2.local:5000` by
default). Address boards by hostname when going over WiFi — the DHCP leases
have gone stale before.

| Component | Motor | Channel | Pins | Behavior |
|-----------|-------|---------|------|----------|
| Body tilt | Motor 1 | TB6612 A | D16, D17, PWMA=D4 | Random movements during speech + idle shifts |
| Beak open/close | Motor 2 | TB6612 B | D18, D19, PWMB=D21 | Follows speech envelope (forward) |
| Eye blinks | Motor 2 | TB6612 B | D18, D19, PWMB=D21 | Firmware-counted (`eye:blink:<n>:<pwm>`), switch-referenced — see `docs/EYE_PRIMITIVES.md` |

**Beak and blinks share Motor 2, but in-speech blinks are ON by default**
(`blink_in_speech`, `nigel_api/config.py`) — this used to be an absolute
"never during speech" rule and no longer is. The firmware self-arbitrates
via `beakExternalHold`: an in-speech blink holds the beak's current position
for the lid movement and resumes the beak timeline on its original clock
afterward, so the two cannot drift apart. Blinks are placed off the same
smoothed envelope that builds the beak timeline, so they land in measured
silences rather than firing on a fixed timer. See `docs/EYE_PRIMITIVES.md`
for the full eye-motion contract and `docs/BEAK_SYNC.md`'s "Speech vs
animation" section for the arbitration mechanics.

Motor control — idle/annoying/auto animation, in-speech blinks, and body
gestures during speech — lives entirely in `nigel_api/` now:
`daemon_manager.py` for the background daemons, `audio.py` for
speech-synchronized motion. There are no standalone `bin/` scripts left in
this path; the old `nigel_beak_blink.py` / `nigel_idle` / `nigel_annoying`
scripts were removed from the repo once their behavior was fully absorbed.

## Cache Architecture

### Cache Files

| Cache | Path | Type | Entries |
|-------|------|------|---------|
| Tier 1 (drinks) | `~/.nigel_cache/cache_index.json` | Static, exact match | 29 drink recipes |
| Tier 2 (QA) | `~/.nigel_cache/recommend_cache.json` | Hybrid static + dynamic pools | 10 pools + 16 static entries |

### Pool System

Dynamic pools live in `recommend_cache.json` under `_` prefixed keys. Each pool has a config entry
in `bin/pool_config.json` that specifies max size, LLM prompt, skills, and static/dynamic behavior.

| Pool | Type | Size | Refresh |
|------|------|------|---------|
| `_parrot_taunts` | Dynamic | 3 | LLM regenerated after use |
| `_greetings` | Dynamic | 5 | LLM regenerated after use |
| `_shitlist` | Dynamic | 5/drink | LLM regenerated per drink key |
| `_impersonation_reluctance` | Static | 7 | Never refreshed (authored voice) |
| `_impersonation_acquiescence` | Static | 6 | Never refreshed |
| `_personas` | Static | 7 | Never refreshed |
| `_persona_acquiescence` | Static | 4 | Never refreshed |

Pool operations use the `pool.sh` API:
```bash
source ~/nigel-ask-bird/bin/pool.sh
ENTRY=$(pool_get _parrot_taunts)              # read random entry, returns its text
pool_refresh_bg _parrot_taunts "$ENTRY"       # evict that exact entry by identity,
                                               # fire background LLM refresh
```

Stalling banter no longer comes from pools. `play_thinking` asks
`stalling_bits.py` for a plan built from `stalling_bits.json`: a category
opener that acknowledges the question (keyword-matched: rum, gin, whiskey,
tequila, vodka, tropical, food, general) plus ONE curated "bit" — a scripted
micro-story whose setup and fillers play in order, with a closer that fires
via the transition mechanism when the answer lands. Bits rotate (never the
same one twice in a row) and every line is pre-rendered through the render
cache. New bits are drafted with `draft_stalling_bits.py` (claude CLI) and
enter `stalling_bits.json` only after human approval.
`pool_refresh_bg` evicts by the exact value read, not by position — an index
captured at read time goes stale the moment a concurrent refresher pops an
earlier entry, which would evict the wrong one. `refresh_nigel_pool.py` still
accepts an index (`--used-entry` vs. the deprecated positional index form)
for old callers, but every current caller passes the value.

## LLM Integration

Cache misses route to local Hermes (`hermes chat`) with `tiki-chatter` skill for Nigel's voice.

```
ask_local_llm()      -> hermes chat -s tiki-chatter -q "$QUESTION" -Q   (drink queries)
ask_local_recommend() -> hermes chat -s tiki-chatter -q "$QUESTION" -Q   (non-drink queries)
```

Both paths have a `timeout -k 5 90` wrapper. On timeout, Nigel says "Sorry, I could not find an answer."

## Routines

Routines run **first** in the dispatch chain — they cannot be overridden by cache hits.

| Routine | Trigger | Behavior |
|---------|---------|----------|
| Impersonation | "do an impression of [name]" | Reluctance phrase -> acquiescence -> character WAV |
| Make Me | "make me a [thing]" | Magic sound -> "Pooooof! You are a [thing]." |
| Parrot Taunts | "polly want a cracker", "can you fly", etc. | Rotating snark from dynamic pool |
| Greetings | "hello", "good morning", etc. | Dynamic greeting from pool |

See `docs/ROUTINES.md` for full trigger lists, code locations, and implementation details.

## Deployment

Source code lives in `~/nigel-ask-bird/bin/`. Running scripts are at `~/.local/bin/`.
Always deploy to `~/.local/bin/` before testing:

```bash
cp ~/nigel-ask-bird/bin/<script> ~/.local/bin/<script>
```

Cache files (`~/.nigel_cache/`) are runtime data — not tracked in git.

## Nigel API Server

The Python FastAPI server at `nigel_api/main.py` runs as `nigel-api.service`
(systemd **user** unit — `systemctl --user`, not `sudo systemctl`) on port
8500. It provides:
- Web dashboard at `http://nigel.local:8500/nigel/ui/`
- Mode switching (awake/idle/annoying/auto) with timeout auto-transition
- Motor control, eye primitives (`/nigel/eyes/blink|squint|open`), gesture,
  and audio playback endpoints (`/nigel/audio/play|stop|drain`)
- Config editing (nigel.conf, timeouts, idle/annoying daemon tuning, auto
  mode schemas) — hot-reloaded, no restart needed
- Ask endpoint (`/nigel/ask`) — on the Dell, shells out to `ask-bird`
  end to end; on Mac dev, SSHes to the Dell for answer text and
  synthesizes/plays it locally (`nigel_api/ask.py`, see AGENTS.md's
  Mac-vs-Dell table)
- Home Assistant integration (`nigel_api/home_assistant.py`) — see
  `docs/HOME_ASSISTANT.md`
- **Auto-mode daemon** (see below)

### pool_config.json search order

At startup, `_find_pool_config()` (`nigel_api/main.py`) locates
`pool_config.json` by checking, in order:

1. `~/.local/bin/pool_config.json` — the deployed copy, authoritative.
   `bin/refresh_nigel_pool.py` writes here too, so this is what's actually
   in effect.
2. `~/.nigel_cache/pool_config.json` — fallback.
3. `~/nigel-ask-bird/bin/pool_config.json` — the repo copy, checked last.

The first path that exists wins; `startup()` and the dashboard's
`available_pools()` both call this one helper so the registered routines
and the pool list shown in the UI can never diverge by reading two
different files.

### Deployment

Install: `cp deploy/nigel-api.service ~/.config/systemd/user/ &&
systemctl --user daemon-reload && systemctl --user enable --now nigel-api`.
Production layers two **uncommitted** drop-ins on top of the checked-in unit
file, in `~/.config/systemd/user/nigel-api.service.d/`: `token.conf` (sets
`HASS_TOKEN`, a secret kept out of the repo) and `usb-transport.conf` (sets
`NIGEL_ESP32_HOST` — redundant with the committed default since 2026-08-02,
but kept in place). The committed unit itself now defaults
`NIGEL_ESP32_HOST=127.0.0.1`: the API always reaches the bird through the
local USB-serial bridge (`esp32-bridge.service`, see the Motor System
section above), regardless of which physical board is plugged into
`/dev/nigel-esp32`. See AGENTS.md's Dev-Test-Deploy Loop for the full
rsync/restart recipe and the `~/.local/bin/` deployed-copy contract.

## Auto-Mode Engine

The auto-mode engine adds a **fourth system mode** (`auto`) alongside awake/idle/annoying.
When active, it runs an asyncio daemon loop inside the Nigel API process that combines
motor animations with periodically fired routines.

### Daemon Loop (`daemon_manager.py`, `_run_auto()`)

```
[auto loop]
  |
  ├── timer: blink (8-20s)
  │     └── motor2:backward burst (eye blink)
  ├── timer: body shift (15-45s)
  │     └── motor1:forward/backward (schema's PWM & duration range)
  └── timer: routine (configurable interval)
        ├── weighted-random pick from active routines
        ├── animate_until_speaking (in-process pre-speech body warmup;
        │     hands motor1 off the moment playback starts)
        ├── routines.call(pool) (play WAV with beak sync + talking-body loop)
        └── pool_refresh_bg (background pool refresh)
```

### Config Schema (`~/.nigel_cache/auto_modes.json`)

Named schemas (e.g. "chatty", "party") contain:
- **Routines**: list of `{pool, label, weight}` — pool names from `pool_config.json`
- **Timer**: `routine_interval_min/max` (seconds between routine fires)
- **Motor**: `motor_pwm_min/max`, `motor_dur_min/max` (controls animation energy)
- **Blink**: `blink_interval_min/max` (seconds), `blink_pwm`, `double_blink_chance` (0.0-1.0). There is no duration knob — blinks are firmware-counted (`eye:blink:<n>:<pwm>`) and end on the open switch contact, so `blink_pwm` sets speed and nothing sets length. See `docs/EYE_PRIMITIVES.md`.
- **Timeout**: `timeout` (seconds before fallback — shown/entered as minutes in web UI), `fallback` (target mode)

### Web UI

The **Auto Modes card** at the bottom of `nigel.local:8500/nigel/ui/` provides:
- Schema selector dropdown (lists all saved schemas)
- Schema editor with cascading dropdowns for routine selection
- Weight sliders per routine (0.0-1.0, higher = more frequent)
- **Blink controls**: interval, double chance, PWM, duration + **Test Blink** button
- Interval, motor, timeout (in minutes), and fallback fields
- Save, Activate, Deactivate buttons
- Active schema indicator

### Lifecycle

- Only one daemon type runs at a time (idle XOR annoying XOR auto)
- `sync_to_mode('auto')` stops idle/annoying, starts the active schema
- `sync_to_mode('awake')` stops all daemons
- Routine config is re-read from disk on each timer tick (changes take effect immediately)
- `touch_activity()` resets mode timeout on each routine fire
- Startup: if mode=auto but no valid schema, falls back to awake
