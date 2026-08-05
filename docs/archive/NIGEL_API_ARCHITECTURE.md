# Nigel API Architecture

**Current state:** Phase 1 complete. Phase 2 (daemon config system) complete as of Jul 9, 2026 — see 5 merged feature branches below.

## System overview

```
┌─────────────────────────────────────────────────┐
│          Nigel API (Port 8500)                  │
│        (systemd user service)                   │
├─────────────────────────────────────────────────┤
│                                                 │
│  ┌──────────────────────────────────────────┐  │
│  │ FastAPI app (nigel_api/main.py)          │  │
│  │ - Mode state machine + timeout             │  │
  │  │   auto-transition (background loop)         │  │
│  │ - Config hot-reload                      │  │
│  │ - Motor control                          │  │
│  │ - Audio playback + beak sync             │  │
│  │ - Daemon lifecycle                       │  │
│  │ - Routine registry + endpoint           │  │
│  │ - [PENDING] Ask-bird pipeline            │  │
│  └──────────────────────────────────────────┘  │
│                      │                         │
│  ┌────────────────────┼────────────────────┐   │
│  │                    │                    │   │
│  ▼                    ▼                    ▼   │
│ ESP32              Mode                  Daemon│
│ connection         state                 manager
│ manager            machine               (idle/
│ (persistent         (4 modes)             annoying)
│  TCP)               + timeouts            + lifecycle
│                                                 │
│  ┌──────────────────────────────────────────┐  │
│  │ Submodules                               │  │
│  │ - esp32.py       (TCP connection)        │  │
│  │ - modes.py       (state machine)         │  │
│  │ - config.py      (hot-reload config)     │  │
│  │ - motor.py       (motor schemas)         │  │
│  │ - audio.py       (TTS + beak sync)       │  │
│  │ - daemon_manager.py (daemon lifecycle)   │  │
│  │ - routines.py     (routine registry)     │  │
│  └──────────────────────────────────────────┘  │
│                                                 │
└─────────────────────────────────────────────────┘
           │
           ├── nigelctl (thin HTTP CLI)
           ├── curl / REST clients
           └── Web UI (future)
           
┌─────────────────────────────────────────────────┐
│           Dell workstation (nigel.local)        │
├─────────────────────────────────────────────────┤
│                                                 │
│ ┌──────────────┐         ┌────────────────┐   │
│ │ ESP32        │◄────────┤ Motor drivers  │   │
│ │ esp-1.local  │ TCP5000 │ TB6612 DRV     │   │
│ │              │         │ (body, beak)   │   │
│ │ Firmware:    │         └────────────────┘   │
│ │ nigel_esp32  │                              │
│ └──────────────┘         ┌────────────────┐   │
│                          │ Audio output   │   │
│ ┌──────────────┐         │ (speaker)      │   │
│ │ Storage      │         └────────────────┘   │
│ │ ~/.nigel_    │                              │
│ │  cache/      │         ┌────────────────┐   │
│ │  ├ mode      │         │ Config files   │   │
│ │  ├ nigel.    │────────►│ (hooked by     │   │
│ │  │  conf     │         │  API for       │   │
│ │  ├ timeouts. │         │  hot-reload)   │   │
│ │  │  conf     │         └────────────────┘   │
│ │  └ ask_hist. │                              │
│ │    log       │                              │
│ └──────────────┘                              │
│                                                 │
└─────────────────────────────────────────────────┘
```

## API Endpoints (Phase 1 complete)

### Status & Health
- `GET /nigel/ping` — ESP32 connection check
- `GET /nigel/status` — Full system status (mode, daemons, uptime, ESP32)

### Mode control
- `GET /nigel/mode` — Current mode with time_remaining + fallback
- `POST /nigel/mode?mode=<awake|idle|annoying>` — Switch mode
- `POST /nigel/touch` — Refresh activity timestamp (resets timeout counter)
- ✓ **Auto-transition:** Background task (`_check_timeout_loop`) polls every 5s and
  transitions idle→awake or annoying→idle when timeout expires

### Daemon management
- `GET /nigel/daemon` — Daemon status (idle/annoying running, PIDs)
- `POST /nigel/daemon/pause` — Pause running daemon (SIGSTOP)
- `POST /nigel/daemon/resume` — Resume paused daemon (SIGCONT)

### Motor control
- `POST /nigel/motor` — Send motor command (JSON body: motor, direction, speed)
- `POST /nigel/stop` — Emergency stop (both motors)

### Config
- `GET /nigel/config` — Read all config (nigel.conf + timeouts.conf + idle.conf + annoying.conf)
- `PUT /nigel/config/nigel` — Update nigel.conf (e.g., beak_offset)
- `PUT /nigel/config/timeouts` — Update timeouts.conf (e.g., idle duration)
- `GET /nigel/config/idle` — Read idle daemon config (IdleConfig model as JSON)
- `PUT /nigel/config/idle` — Update idle daemon config (accepts IdleConfig JSON, writes to idle.conf)
- `GET /nigel/config/annoying` — Read annoying daemon config (AnnoyingConfig model as JSON)
- `PUT /nigel/config/annoying` — Update annoying daemon config (accepts AnnoyingConfig JSON, writes to annoying.conf)
- `POST /nigel/daemon/restart` — Restart the active daemon (reloads config from disk)

### Audio (Phase 1, not yet used by ask endpoint)
- Internal: `play_wav(path, envelope_tuning=True)` — async playback with beak sync

### Routines (Jul 10, 2026)
- `GET /nigel/routines` — List registered routines
- `POST /nigel/routine/{name}` — Trigger a routine by name

### Ask-bird pipeline (PENDING Phase 2)
- `POST /nigel/ask?question=<str>` — Query Claude, play response (to be implemented)

## Deployment architecture

### Service files
```
~/.config/systemd/user/nigel-api.service    # systemd unit (enabled, auto-restart)
~/nigel-ask-bird/bin/nigel-api              # Launcher script
~/.local/bin/nigel-api                      # Symlink to launcher
```

### Process lifecycle
- systemd watches nigel-api.service
- On start: spawns Python uvicorn process (main.py)
- On startup: ESP32 reachability verified (ping over TCP); starts background
  timeout check loop (`_check_timeout_loop`)
- On mode change: starts/stops idle or annoying daemon as asyncio task
- On timeout: background loop detects expired mode, applies fallback
  transition via set_mode() + sync_to_mode()
- On shutdown: cancels timeout check task, then calls `daemon_mgr.stop_all()`
  in shutdown handler, kills all daemons

### Data files
```
~/.nigel_cache/
├── mode                      # Current mode (written by API)
├── mode_last_activity        # Unix timestamp (refreshed by /touch endpoint)
├── nigel.conf                # Config (beak_offset, etc.) — hotloaded
├── timeouts.conf             # Mode timeouts (idle=14400, annoying=1800)
├── idle.conf                 # Idle daemon config (19 fields: timing, PWM, weights) — hotloaded
├── annoying.conf             # Annoying daemon config (24 fields: timing, burst, weights) — hotloaded
├── ask_history.log           # Ask-bird Q&A log (Phase 2)
├── greetings/                # Greeting WAVs (idle daemon)
├── annoying/                 # Squawk WAVs (annoying daemon)
└── dangerous/                # Internal debug files
```

## Testing

All Phase 1 endpoints tested:
```bash
# Via systemd
systemctl --user status nigel-api

# Via curl (examples)
curl http://localhost:8500/nigel/status
curl -X POST 'http://localhost:8500/nigel/mode?mode=idle'
curl -X POST http://localhost:8500/nigel/stop

# Via nigelctl CLI (104-line HTTP wrapper)
nigelctl status
nigelctl mode idle
nigelctl stop
nigelctl motor '{"motor":1,"direction":"forward","speed":100}'
nigelctl config
```

## Performance notes

- **ESP32 connection:** Per-command TCP sockets (open → send → close).  No persistent hold — any process (beak_blink, idle daemon, etc.) can connect freely.
- **Config reload:** File-based, no DB
- **Motor timing:** ~50ms latency (TCP + command serialization)
- **Beak sync:** Envelope detection on WAV chunks, configurable offset (-0.15 default, means beak opens 150ms ahead of audio)
- **Memory:** ~33MB resident (Python + FastAPI + uvicorn)

## Known limitations (Phase 2 status)

- Ask-bird pipeline not yet ported (Phase 3)
- No nginx reverse proxy (planned)
- Single instance per Dell (no clustering)
- Logs to systemd journal only (not persistent file logging except ask_history)

## Error handling

- Invalid JSON input → 422 Unprocessable Entity
- Invalid motor values (direction/speed out of range) → 422
- ESP32 disconnected → 503 Service Unavailable (on endpoints that touch ESP32)
- Config file missing/corrupt → 500 (with clear error message)
- Daemon spawn failure → logged but non-fatal (returns current state)

## Future roadmap

1. **Phase 3:** Ask-bird pipeline endpoint
2. **Phase 4:** Nginx reverse proxy (port 80 routing /nigel/* → 8500)
3. **Phase 5:** Production hardening (monitoring, log rotation, graceful shutdown testing)
