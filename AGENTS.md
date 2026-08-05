# AGENTS.md — Nigel Ask-Bird

## Project Overview

Nigel is a voice-activated animatronic tiki bartender parrot running on a Dell thin client
(nigel.local). The system accepts text or voice input, routes through a multi-tier dispatch
chain, generates TTS audio locally, and drives physical motors (beak, eyes, body) synchronized
with speech.

## Key Facts

- **Host:** nigel.local (Dell thin client, Ubuntu), **Mac dev** (macOS for dev/test)
- **Repo:** `~/nigel-ask-bird/` — source code lives in `bin/`, API in `nigel_api/`
- **Deployment:** Scripts run from `~/.local/bin/`. `bin/nigel-api-dev` rsyncs a whitelist of bin/* scripts into `~/.local/bin/` on each launch so paths resolve to fresh repo versions.
- **Dev server:** `bin/nigel-api-dev` — runs FastAPI on `http://localhost:8501/nigel/ui/` with `--reload`
- **Dev venv:** `.venv-dev/` — Python venv with uvicorn + fastapi (gitignored)
- **Cache:** Runtime data at `~/.nigel_cache/` — NOT tracked in git
- **Motor controller:** ESP32 motor controller. **Production** talks to it over USB serial via `esp32-bridge.service` (a TCP↔serial bridge on `127.0.0.1:5000`, board at `/dev/nigel-esp32`) — the board's mDNS hostname is no longer in the data path at all. **Mac dev** talks directly over WiFi TCP to a bench board (`esp-2.local:5000` by default, overridable via `NIGEL_ESP32_HOST`).
- **LLM:** Local Hermes (`hermes chat`) with `tiki-chatter` skill
- **TTS:** edge-tts (en-GB-RyanNeural) + ffmpeg shrill chain
- **STT:** Deepgram streaming API via WebSocket

## Mac Dev Setup

Development happens on the Mac. The Nigel API and web UI can run locally for fast iteration
before deploying to the Dell.

### Prerequisites

```bash
# One-time setup (done — venv at .venv-dev/)
python3.14 -m venv .venv-dev
.venv-dev/bin/pip install uvicorn fastapi pydantic
```

```bash
# nigel-voice TTS (edge-tts + ffmpeg) — needed for the ask-bird text/speech
# split (see nigel_api/ask.py); Homebrew python3 is externally-managed, hence
# --break-system-packages
python3 -m pip install --user --break-system-packages edge-tts
brew install ffmpeg  # skip if already installed
```

### Running the Dev Server

```bash
# Default on Mac: bench ESP32 at esp-2.local, afplay for audio, port 8501
cd ~/nigel-ask-bird
./bin/nigel-api-dev

# Override ESP32 (e.g. to a board on a different IP):
NIGEL_ESP32_HOST=10.0.0.42 ./bin/nigel-api-dev

# Point at the prod bird (warns unless NIGEL_FORCE_PROD_ESP32=1):
NIGEL_ESP32_HOST=esp-1.local ./bin/nigel-api-dev

# Dashboard at: http://localhost:8501/nigel/ui/
```

The dev server uses `--reload` — edit `nigel_api/*.py` or `nigel_api/static/index.html`
and the changes take effect instantly.

### Key Env Vars

Extracted by grepping `os.environ`/`os.getenv` across `nigel_api/` and `bin/`,
plus the shell `${VAR:-default}` forms in `bin/*`. Every var actually read in
code as of this writing; nothing here is aspirational.

| Variable | Default | Purpose |
|---|---|---|
| `NIGEL_ESP32_HOST` | `esp-2.local` (`nigel_api/esp32.py` fallback) — but both `bin/nigel-api-dev` and `deploy/nigel-api.service` set it explicitly before the API ever imports the module, so this fallback is only reached by an ad-hoc import. **Mac dev script default:** `esp-2.local` (bench). **Prod unit default:** `127.0.0.1` (the USB serial bridge). | ESP32 IP/hostname (dev, bench boards) or the local bridge address (prod). The dashboard's Status card shows the active board, in red when it is prod. |
| `NIGEL_ESP32_PORT` | `5000` | ESP32/bridge TCP port |
| `NIGEL_AUDIO_PLAYER` | `afplay` (Mac) / `paplay` (Linux) | Audio playback command |
| `NIGEL_AUDIO_DEVICE` | unset | macOS output device name for `SwitchAudioSource` routing. Left unset by default so playback uses whatever the system default already is. Requires `brew install switchaudio-osx`. Restored to the prior device after playback. |
| `NIGEL_BEAK_SYNC` | on (unset or `1`) everywhere, on every platform | `0` disables beak sync entirely — audio-only playback, no ESP32 commands. This is the **only** path where `audio_volume` (the WebUI slider) has any effect, and only on macOS via `afplay -v`. |
| `NIGEL_BEAK_LEAD_MS` | `0` | Launch-time ms offset between spawning the audio player and the beak timeline's t=0 — compensates for player startup latency. Combines with the per-call `beak_offset` from `nigel.conf`. |
| `NIGEL_BEAK_MIN_OPEN_MS` / `NIGEL_BEAK_MIN_CLOSED_MS` / `NIGEL_BEAK_MIN_GAP_MS` | unset (falls back to `nigel.conf`'s `beak_min_open_ms`/`beak_min_closed_ms`/`beak_min_gap_ms`) | Launch-time overrides for beak-motion smoothing. Normally tuned live from the WebUI instead. |
| `NIGEL_FORCE_PROD_ESP32` | (unset) | Suppress the prod-bird warning when `NIGEL_ESP32_HOST` resolves to the Dell. Set to `1` to silence the warning. |
| `NIGEL_API_HOST` | `127.0.0.1` | Dev API listen address |
| `NIGEL_API_PORT` | `8501` | Dev API listen port |
| `NIGEL_API_URL` | `http://127.0.0.1:8500` | Base URL the CLI/wake tooling (`bin/ask-bird`, `bin/beakplay`, `bin/nigel_wake.py`) hits for the running API — audio playback, speech-state polling, mode/body endpoints. |
| `NIGEL_ASK_TEXT_ONLY` | (unset) | Set by the Mac dev API when it SSHes to the Dell for answer text (`nigel_api/ask.py`) — `ask-bird` dispatches normally but skips TTS/playback/motor calls. Not meant to be set by hand. |
| `NIGEL_ENABLE_ASK` / `NIGEL_DISABLE_ASK` | (unset) | Force the `/nigel/ask` pipeline on (`=1`, useful on Mac dev to test cache-hit paths) or off (`=1`, forces the stub even on Linux). `nigel_api/ask.py`. |
| `NIGEL_REMOTE_ASK_BIRD_HOST` | `nigel.local` | SSH target the Mac dev API's ask pipeline fetches answer text from. |
| `NIGEL_WAKE_TAP` | unset | Debug tap path — `bin/nigel_wake.py`'s detection loop appends every raw audio chunk it consumes to this file, ground truth for tap-replay analysis. |
| `SHERPA_KWS_DIR` | `~/.nigel_cache/sherpa-kws` | Model directory for the sherpa-onnx keyword spotter (expects `encoder.onnx`, `decoder.onnx`, `joiner.onnx`, `tokens.txt`, `keywords.txt`). |
| `SHERPA_KWS_THRESHOLD` | `0.20` (code default; **live value on the Dell is `0.15`** via an env drop-in — tap forensics on 2026-08-02 showed no false-fires down to 0.05) | Keyword-spotter detection confidence threshold. Lower = more sensitive. |
| `DEEPGRAM_KEY` / `DEEPGRAM_API_KEY` | (unset) | Deepgram STT API key, checked in that order, then `~/.hermes/.env` as a fallback (`bin/nigel_wake.py`). `bin/transcribe_demos.py` reads `DEEPGRAM_API_KEY` only. |
| `HASS_TOKEN` / `HA_TOKEN` | (unset) | Home Assistant long-lived access token, `HASS_TOKEN` checked first (`nigel_api/home_assistant.py`). Set via the uncommitted `token.conf` systemd drop-in in prod. |
| `HA_URL` | `http://nigel.local:8123` | Home Assistant base URL. |
| `NIGEL_IDLE_BIN` | `~/.local/bin/nigel_idle` | `bin/ask-bird`'s legacy best-effort launch path for the old standalone idle daemon binary — a no-op today since that binary no longer exists in the repo; see the Mode System section below. |
| `NIGEL_DRINKS_API` | `http://localhost:8521` | Tier 3a Kapu Tracker DB base URL override (`bin/ask-bird`). |
| `NIGEL_API_MAX_TIME` | `180` | `bin/beakplay`'s `curl --max-time` — bounds how long it waits on a wedged API, not normal playback latency (playback is serialized and queued sounds legitimately wait). |
| `NIGEL_VOICE_OUT` | `/tmp/bird_out.wav` | Output WAV path for `bin/nigel-voice`; `ask-bird` and `nigel_api/ask.py` set this per-invocation to a private path so overlapping asks can't clobber each other's audio mid-playback. |
| `NIGEL_API` | `http://localhost:8500` | Base URL `bin/nigelctl` hits — distinct from `NIGEL_API_URL` above; `nigelctl` reads only this one, not `NIGEL_API_URL`. |
| `MOTOR_PORT` | `/dev/cu.usbserial-110` | Serial port override for the direct-serial bench tools `bin/motortest` and `bin/switchtest` (not routed through the API or the bridge). |
| `RECOMMEND_CACHE` | `~/.nigel_cache/recommend_cache.json` | Cache file path override for `bin/pool.sh`'s `pool_get`. |

**Prod-bird safety check:** When `NIGEL_ESP32_HOST` points at the production bird
(`esp-1.local`, `esp-1`, `10.0.0.137`, `nigel.local`, or `nigel`) on macOS,
`bin/nigel-api-dev` prints a loud warning before launching. The Mac dev workflow
should always use the bench board (`esp-2.local`) so accidental motor commands
don't drive the live bird.

### Mac vs Dell — Runtime Differences

The dev API (`bin/nigel-api-dev`) runs the **same code** as the Dell production API
(`nigel_api/main:app`). Only the runtime environment differs. The Mac is wired for
testing motor control, modes, daemons, config, and individual routines against a bird
on the bench — not for the full ask-bird dispatch pipeline.

| Behavior | Mac (dev) | Dell (prod) |
|---|---|---|
| Beak sync via ESP32 | On (ESP32 beak timeline) — set `NIGEL_BEAK_SYNC=0` to opt out | On |
| Audio playback | `afplay` via macOS output (or `NIGEL_AUDIO_DEVICE`) | `paplay` via PulseAudio |
| `/nigel/ask` (ask-bird pipeline) | Not a stub by default: `nigel_api/ask.py` SSHes to the Dell for answer text (`NIGEL_ASK_TEXT_ONLY=1 ask-bird`), then synthesizes and plays it locally via `nigel-voice` + `play_wav()`. Falls back to a `model: "stub"` response only when the pipeline is disabled (`NIGEL_DISABLE_ASK=1`) or the `ask-bird` binary/`nigel-voice` isn't found. | Full local pipeline |
| ESP32 motor commands | Fire if reachable; fail soft otherwise | Always fire |
| `/nigel/audio/play`, `/nigel/beak/test` | Plays WAV only (no beak motion) | Plays WAV + drives beak via ESP32 |
| Idle / annoying / auto daemons | Run (body shifts, blinks via ESP32 if reachable) | Run normally |
| `~/.nigel_cache/` | Empty by default — rsync from Dell to seed | Populated by background crons |

**One-time Mac setup for audio device routing (optional):**

```bash
brew install switchaudio-osx
NIGEL_AUDIO_DEVICE="MacBook Pro Speakers" ./bin/nigel-api-dev
```

Without `SwitchAudioSource`, audio plays on the macOS system default output — set your
Bluetooth headphones as the default in System Settings → Sound → Output.

### Dev-Test-Deploy Loop

1. Edit code on Mac (`nigel_api/*`, `nigel_api/static/index.html`, `bin/*`)
2. Run `./bin/nigel-api-dev` — it defaults to the bench ESP32 (`esp-2.local`); override `NIGEL_ESP32_HOST` only for ad-hoc boards
3. Test at `http://localhost:8501/` (redirects to dashboard)
4. Rsync the repo to the Dell, excluding dev-only and generated directories:
   ```bash
   rsync -avz --delete \
     --exclude=.venv-dev --exclude=.venv --exclude=__pycache__ \
     --exclude=.pytest_cache --exclude=.claude --exclude=.superpowers \
     ~/nigel-ask-bird/ nigel.local:~/nigel-ask-bird/
   ```
5. **`~/.local/bin/` is deployed, not symlinked.** Scripts a service or
   `ask-bird` shells out to (see the File Map) run from copies in
   `~/.local/bin/`, and the rsync above doesn't touch that directory. Re-copy
   anything you changed — most importantly `nigel_wake.py`/`nigel_wake`
   (`nigel-wake.service`'s `ExecStart` is `~/.local/bin/nigel_wake`, which
   execs `~/.local/bin/nigel_wake.py`):
   ```bash
   ssh nigel.local 'cp ~/nigel-ask-bird/bin/nigel_wake.py ~/nigel-ask-bird/bin/nigel_wake ~/.local/bin/'
   ```
   **Pool changes need `refresh_nigel_pool.py` copied before (or atomically
   with) `pool.sh`.** `pool.sh` is sourced by `ask-bird` and calls
   `refresh_nigel_pool.py` via `nohup ... &` with output sent to
   `/dev/null`; a newer `pool.sh` that passes `--used-entry` to an
   old-in-`~/.local/bin` `refresh_nigel_pool.py` crashes the refresher
   silently, with no error surfaced anywhere. Copy
   `refresh_nigel_pool.py` first, or in the same `cp` invocation as
   `pool.sh`, never after.
6. Restart only the services whose area changed. `nigel-api`, `nigel-wake`,
   and `esp32-bridge` are all systemd **user** units — `systemctl --user`,
   never `sudo systemctl`.
   - `nigel_api/*`, `bin/nigel-api`, `deploy/nigel-api.service` → `ssh nigel.local systemctl --user restart nigel-api`
   - `bin/nigel_wake.py`, `bin/nigel_wake`, `deploy/nigel-wake.service` → `ssh nigel.local systemctl --user restart nigel-wake`
   - `bin/esp32_serial_bridge.py`, `deploy/esp32-bridge.service` → `ssh nigel.local systemctl --user restart esp32-bridge`
7. `deploy/99-nigel-esp32.rules` (the `/dev/nigel-esp32` udev symlink the USB
   serial bridge depends on) is a one-time install, not part of this loop:
   `sudo cp deploy/99-nigel-esp32.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger`.
   **Install and enable `esp32-bridge.service` before (or in the same setup
   pass as) `nigel-api.service`** — `nigel-api.service`'s checked-in default
   is `NIGEL_ESP32_HOST=127.0.0.1`, so on a fresh install the API expects the
   bridge to already own `/dev/nigel-esp32` and be listening on
   `127.0.0.1:5000`:
   `cp deploy/esp32-bridge.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now esp32-bridge`.
8. Production layers **uncommitted** systemd drop-ins on top of the
   checked-in unit files, in `~/.config/systemd/user/<unit>.service.d/` — a
   redeploy never touches these:
   - `nigel-api.service.d/token.conf` — sets `HASS_TOKEN` (secret, kept out of the repo on purpose)
   - `nigel-api.service.d/usb-transport.conf` — sets `NIGEL_ESP32_HOST=127.0.0.1`; now redundant since the committed unit defaults to the same value, but left in place in case that default needs to change again for local dev

## Boards

Two ESP32 boards share the same firmware. They're told apart by mDNS
hostname whenever something reaches them over WiFi — Mac dev, and the
"testing against the production bird" workflow below:

- **ESP-1**: `esp-1.local` over WiFi. MAC `a4:f0:0f:83:99:00`, currently `10.0.0.137`.
- **ESP-2**: `esp-2.local` over WiFi. Currently `10.0.0.92`.

**Hostname is not how production picks a board.** Since 2026-08-02,
`esp32-bridge.service` owns `/dev/nigel-esp32` — a udev symlink
(`deploy/99-nigel-esp32.rules`) that matches any CH340 USB-serial adapter —
and exposes it as a TCP↔serial bridge on `127.0.0.1:5000`.
`deploy/nigel-api.service` sets `NIGEL_ESP32_HOST=127.0.0.1`, so the API
always talks to whichever physical board is plugged into that USB port on
the Dell; the board's mDNS hostname is no longer in the data path at all.
Board selection in production is therefore physical (which unit is plugged
in), not a hostname pin — see `deploy/nigel-api.service`'s own comment for
the fuller history (this replaced pinning `esp-1.local` directly, which hit
an 18% WiFi packet-loss floor).

**The numbering has never tracked which physical unit is live, and inverted
at least once** back when hostname pinning was still how production reached
the board (the boards swapped on 2026-08-01, both keeping their hostnames).
That history matters for the WiFi-based dev/testing paths below, which still
key off hostname — `bin/nigel-api-dev` and `nigel_api/esp32.py` both do.

Refer to boards by **hostname, never IP**, for anything that talks WiFi — the
IPs are DHCP and have already gone stale once, which sent the Mac dev
dashboard at the live bird for a full morning.

### Testing against the production bird

**Current situation (2026-08-01): the bench bird is broken, so `esp-1` — the
production board — is the only working bird.** Testing has to run against it
until the bench bird is repaired.

The guards are deliberately *not* removed for this. They exist so driving the
live bird is a decision rather than an accident, and a guard that gets deleted
the first time it is inconvenient never comes back. Instead, one export
redirects every tool, and each guard still makes you say yes:

```bash
export NIGEL_ESP32_HOST=esp-1.local
export NIGEL_FORCE_PROD_ESP32=1     # silences nigel-api-dev's prod banner
```

`bin/bodycheck` and `bin/camtrace` both take their default host from
`NIGEL_ESP32_HOST`, so that export covers them too. `bodycheck` additionally
needs `--allow-production`, on purpose — it is the one that drives long
automated motor sweeps. (`bin/capture_squint.py` was removed in the
audit-fixes dead-code sweep — see docs/EYE_PRIMITIVES.md's migration
checklist; `bin/measure_squint.py`, the video-analysis pass, remains and
sends nothing to the board.)

Two things to keep in mind while this is the arrangement:

- **Park the daemons first** (`bin/nigelctl mode awake`, or stop `nigel-api` on
  the Dell). The API and a bench harness both driving the same board will fight
  over motor2 and quietly corrupt any measurement.
- **`bodycheck`'s baselines are now a genuine regression check**, not
  characterisation — the mechanism they were measured on is the one in
  production. That is the one upside of this arrangement.

**When the bench bird is repaired:** unset both variables. Nothing else needs
changing — the defaults already point at `esp-2`.

### Building and flashing

Two prerequisites, both one-time:

- **`secrets.h`** — `cp secrets.h.example secrets.h` in the sketch directory and
  fill in the WiFi SSID/PSK. It is gitignored; the compile stops with a clear
  `#error` if it is missing. The board needs 2.4 GHz — a 5 GHz SSID presents as
  an endless "WiFi: connecting to…" with no error.
- **No committed binary.** Flashable images are built, never tracked. The
  `merged.bin` that used to live here went 21 source commits stale without
  anything noticing, and flashing it would have quietly reverted two weeks of
  firmware work.

Flash at `UploadSpeed=115200` — the 921600 default fails on these USB adapters:

```bash
cd nigel_firmware/nigel_esp32_production
arduino-cli compile --fqbn esp32:esp32:esp32 --build-path ./build .
arduino-cli upload --fqbn esp32:esp32:esp32 --board-options UploadSpeed=115200 --port /dev/cu.usbserial-110 --input-dir ./build .
```

**Set the hostname at build time, not by editing the source.** `BOARD_HOSTNAME`
defaults to `esp-1` but is wrapped in `#ifndef`, so pass it per-flash — that way
a stale checkout can never carry the wrong name onto a board:

```bash
arduino-cli compile --fqbn esp32:esp32:esp32 \
  --build-property 'compiler.cpp.extra_flags=-DBOARD_HOSTNAME="esp-2"' \
  --build-path ./build .
```

Confirm before uploading — two boards answering to one mDNS name fails in a way
that looks like flaky WiFi:

```bash
strings ./build/nigel_esp32_production.ino.bin | grep -x 'esp-[12]'
```

Then update `NIGEL_ESP32_HOST` in your dev server, and remember a running dev
server keeps its old environment — `--reload` reloads Python, not the shell.

## Git Workflow (HARD RULE)

**Branch-first, always. Never commit to master directly.**

1. `git checkout -b feature/name` from master
2. Make changes, commit to branch
3. Show diff with `git diff master..feature/name`
4. Get explicit approval before merging
5. `git checkout master && git merge --ff-only feature/name`

## File Map

| File | Role |
|------|------|
| `bin/ask-bird` | Main dispatcher (Bash): routines → Tier 1 → Tier 2 → Tier 3a → Tier 3b |
| `bin/nigelctl` | Mode manager (Bash): set/read mode, status, interactive menu |
| `bin/nigel_wake` | Thin wrapper: execs `nigel_wake.py` under the `wake_venv` Python. What `nigel-wake.service` actually launches. |
| `bin/nigel_wake.py` | Wake word listener (Python): "hey nigel" via **sherpa-onnx** open-vocabulary keyword spotting → chirp ack → Deepgram STT → ask-bird, dispatched on a worker thread. Replaced the retired livekit-wakeword verifier. See `docs/WAKE_WORD.md`. |
| `bin/nigel-voice` | TTS pipeline (Bash): edge-tts → ffmpeg shrill → /tmp/bird_out.wav |
| `bin/speak-pi` | Short-form TTS for stalling/banter (Bash) |
| `bin/beakplay` | The one entry point for CLI-driven playback — hands the WAV to `nigel_api`'s `/nigel/audio/play`, which computes the envelope and drives the beak via the ESP32 timeline. Falls back to plain `paplay` if the API is unreachable. |
| `bin/esp32_serial_bridge.py` | USB serial ↔ TCP bridge daemon: owns `/dev/nigel-esp32`, exposes it as `127.0.0.1:5000`. Run as `esp32-bridge.service`. |
| `bin/nigel_body_anim.py` | Body-only animation during LLM wait (Python, deployed at ~/.local/bin/) |
| `bin/refresh_nigel_pool.py` | Background pool refresher: data-driven via pool_config.json (Python) |
| `bin/pool.sh` | Pool API: `pool_get` / `pool_refresh_bg` (Bash library) |
| `bin/pool_config.json` | Pool configuration: max sizes, prompts, skills, static/dynamic flags |
| `deploy/nigel-wake.service` | Systemd service for the wake-word listener — sherpa-onnx KWS, `hey nigel` |
| `deploy/esp32-bridge.service` | Systemd service for the USB serial bridge — must start before `nigel-api.service` |
| `deploy/99-nigel-esp32.rules` | udev rule: stable `/dev/nigel-esp32` symlink for the production bird's CH340 USB-serial adapter |
| | |
| **Nigel API (Python/FastAPI, `nigel_api/`)** | |
| `nigel_api/main.py` | FastAPI app: all HTTP endpoints, startup routine registration |
| `nigel_api/daemon_manager.py` | Asyncio daemon lifecycle: idle, annoying, **auto** modes |
| `nigel_api/modes.py` | Mode state machine: awake/idle/annoying/**auto** with timeout/fallback |
| `nigel_api/routines.py` | Routine registry: register/trigger pool-backed routines |
| `nigel_api/config.py` | Hot-reloadable config models: nigel.conf, timeouts, daemon tuning, **auto schemas** |
| `nigel_api/audio.py` | WAV playback with beak envelope sync |
| `nigel_api/ask.py` | API bridge: shells out to ask-bird, filters errors from responses |
| `nigel_api/esp32.py` | Per-command TCP connection manager to whatever `NIGEL_ESP32_HOST` resolves to. In production that's the local USB-serial bridge (`127.0.0.1:5000`, see `esp32-bridge.service`); Mac dev talks directly over WiFi to a bench board. |
| `nigel_api/motor.py` | Motor command model |
| `nigel_api/static/index.html` | Web dashboard: status, mode, ask, motor test, daemon tuning, **auto modes** |

## Dispatch Chain

Question arrives → checked in this order, first match wins:

1. **Mode Commands** — `handle_mode_command` (highest priority, matches "go silent", "wake up", "idle mode")
2. **Routines** — `handle_impersonation`, `handle_make_me`, `handle_stupid_questions`, `handle_greetings`
2. **Tier 1** — Exact drink cache (`cache_index.json`, 29 drinks)
3. **Tier 2** — Fuzzy recommendation cache (`recommend_cache.json`, 10 pools)
4. **Tier 3a** — Kapu Tracker DB (`${NIGEL_DRINKS_API:-http://localhost:8521}/api/drinks?search=`)
5. **Tier 3b** — Local Hermes LLM (with body animation + stalling)

## Pool System

Dynamic pools use `pool.sh` API + `pool_config.json` config. To add a pool:

1. Add entry to `pool_config.json` with `max_size`, `prompt`, `skills`, `fallbacks`
2. Seed initial entries in `recommend_cache.json` under the pool name
3. In ask-bird handler: `pool_get <name>` prints the value read; hand that
   exact value back as `pool_refresh_bg <name> "<value>"` so the refresher
   evicts it by identity. (An index-based `pool_refresh_bg <name> <index>`
   form still exists in `refresh_nigel_pool.py` for old callers, but it's
   deprecated — an index captured at read time goes stale the moment a
   concurrent refresher pops an earlier entry.)

Static pools (`"static": true`) are never LLM-refreshed — fallbacks are permanent.

## Mode System

Modes define Nigel's baseline behavior. One active at a time, persisted at `~/.nigel_cache/mode`.

| Mode | Motors | Audio | Listens? | Ask-bird behavior |
|------|--------|-------|----------|-------------------|
| **awake** | yes | yes | yes | Full normal dispatch |
| **idle** | yes (idle daemon) | no | yes | Pauses daemon, answers, resumes — mode stays "idle" |
| **annoying** | yes (aggressive daemon) | yes (random squawks) | yes | Same as idle but with aggressive body motion + audio |
| **auto** | yes (auto daemon) | yes (routines) | yes | Runs motor animations + fires routines on weighted timer. Configurable via web UI |

**See `nigelctl mode [name]`** — CLI and menu. Voice control via `handle_mode_command` in ask-bird.

**Idle/annoying/auto daemons run in-process:** all three are asyncio tasks
inside the API (`nigel_api/daemon_manager.py`), sharing the API's own ESP32
connection — not standalone scripts. A mode change cancels the old task and
spawns the new one (`sync_to_mode`); only one of idle/annoying/auto runs at a
time.

**Pause/resume are no-ops:** `daemon_mgr.pause_idle()`/`resume_idle()`
(`POST /nigel/daemon/pause`/`/resume`) do nothing — kept only for API
compatibility. There's nothing to pause: the idle loop already shares the
same ESP32 connection as the code answering a question. What actually keeps
animation and speech from fighting over motor2 is `_await_quiet()` (animation
holds off for the duration of speech) plus a firmware-level refusal
("ERR: eye already running") if two lid commands land at once — worst case
is one skipped animation beat, never real contention.

`bin/ask-bird` still carries a legacy `pause_idle`/`resume_idle`/`start_idle`
SIGSTOP/SIGCONT/PID-file path (`/tmp/nigel_idle.pid`), a holdover from when
idle ran as the standalone `bin/nigel_idle` script. That script was removed
from the repo when idle animation moved into `daemon_manager.py`; the
ask-bird code is best-effort and does nothing when the binary isn't found on
disk, which is the normal case today.

**Annoying daemon:** more aggressive motor patterns (higher PWM, longer
bursts, jitter sequences) plus a background audio thread playing pirate-bird
squawks from `~/.nigel_cache/annoying/` every 30-90 seconds. 30-minute
timeout (configured in `~/.nigel_cache/timeouts.conf`), falls back to idle.

**Auto daemon:** Replaces idle/annoying when an auto schema is active. Runs motor animations (blinks, body shifts) using the schema's motor range, plus periodically fires pool-based routines at weighted-random intervals. Blink timing, PWM, and duration are configurable per-schema with a test button in the web UI. Config via web UI at `nigel.local:8500/nigel/ui/` (Auto Modes card). Schemas persist in `~/.nigel_cache/auto_modes.json`. Falls back to idle on timeout.


## Common Pitfalls

- **Always deploy before testing:** `cp bin/<script> ~/.local/bin/<script>`
- **Both LLM paths need fixes:** `ask_local_llm` AND `ask_local_recommend` — fix both
- **Don't kill the hermes gateway:** Use `pkill -9 -f 'hermes chat'` not `pkill -f hermes`
- **Blink and beak share motor2:** Never fire blinks during speech or beak desyncs
- **Cache files are NOT in git:** They're at `~/.nigel_cache/`, protected by `.gitignore`
- **Backlog items are doc-only:** Update `docs/NIGEL_BACKLOG.md`, don't implement unless explicitly asked

## Documentation

- `README.md` — Project overview, quick start, file map
- `docs/ARCHITECTURE.md` — Full architecture, dispatch chain, audio/motor pipeline
- `docs/BEAK_SYNC.md` — **Official beak-sync design** — the ESP32-timeline pipeline, calibration, per-bird settings. The house standard; don't contradict it elsewhere.
- `docs/WAKE_WORD.md` — Wake-word listener architecture (sherpa-onnx KWS), single-owner-mic rule, model layout, threshold tuning, tap-replay debugging.
- `docs/EYE_PRIMITIVES.md` — **Official eye-motion contract** (blink/squint/open, all switch-referenced on the ESP32, blink_pwm 150) + migration checklist for remaining legacy lid motion. Every lid movement goes through these primitives — no host-timed motor2 runs.
- `docs/ROUTINES.md` — Routine handler reference (triggers, behaviors, code locations)
- `docs/NIGEL_BACKLOG.md` — Feature backlog (add items here, don't implement without approval)
- `docs/GIT_WORKFLOW.md` — Branch workflow, commit conventions, deployment steps
- `docs/HOME_ASSISTANT.md` — HA infrastructure on Dell, integrations (HACS, Govee, Hubitat, Nabu Casa), API token + Alexa bridge, abandoned-proxy story. Read before doing anything HA-related.
- `docs/archive/` — Superseded design docs, kept for their hard-won detail. Not current — each archive directory has its own README explaining what changed and why.

## Hermes Skill

Troubleshooting recipes — day-to-day "it's doing X, try Y" debugging tables —
live in the `nigel-ask-bird-workflow` Hermes skill; load it with
`skill_view(name='nigel-ask-bird-workflow')`. Everything durable — contracts,
architecture, calibration values, the reasoning behind a design — lives in
`docs/` above instead, so it survives independent of the Hermes install.
