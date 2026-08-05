# Nigel API — Phase 2: Ask-bird Pipeline Endpoint

**Status:** ✅ COMPLETE (Tasks 2.1 and 2.2 done)  
**Branch:** `feature/port-daemons` (3 commits, pending merge)

## Task 2.1: Ask-bird Pipeline Endpoint (COMPLETE)

`POST /nigel/ask` — Full pipeline: LLM → TTS → audio playback → log.

- `hermes chat -s tiki-chatter` for LLM responses
- `edge-tts` (en-GB-RyanNeural) + Nigel shrill chain for TTS
- `nigel_beak_blink.py` subprocess for proven beak + body playback
- ESP32 connection is now per-command TCP (refactored Jul 2026 — was persistent with close/reconnect handoff)
- Q&A logging to `~/.nigel_cache/ask_history.log`
- 4 reviewer logic errors caught and fixed before merge

## Task 2.2: Port Idle/Annoying Daemons (COMPLETE)

Replaced external subprocess spawns with asyncio tasks using per-command ESP32 TCP connections (was persistent, refactored Jul 2026).

### Idle mode
- Natural blinks (single/double, 8-20s intervals)
- Body cam shifts (forward/backward, 15-45s intervals)
- Rare beak twitches (30-90s intervals)
- All constants ported verbatim from `nigel_idle`

### Annoying mode
- Aggressive body moves (70%: shifts 120-255 PWM, bursts)
- Gentle body moves (30%: shifts 80-150 PWM)
- Blinks (8-20s intervals)
- Immediate squawk on mode start
- Random squawks every 30-90s with beak envelope sync
- Beak offset from `nigel.conf` (hot-reloaded on each squawk)
- Beak syncs to squawk audio via `play_wav()` (matches original `beakplay` behavior)

### Architecture
- `_safe_cmd()` wrapper silently ignores ESP32 errors during transient failures
- `pause_idle`/`resume_idle` are no-ops (daemons share the API's connection pattern)
- `DaemonManager(esp32)` constructor — passes ESP32 connection instance
- `get_status()` no longer reports PIDs (tasks, not processes)

## Next: Phase 3 — Web UI, Nginx, Production Hardening