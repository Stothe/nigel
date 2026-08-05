# Nigel API — Session Handoff Summary

**Date:** 2026-07-09  
**Branch:** master (commit `0b0425c`)  
**Status:** Phase 1 complete, fully tested, deployed, documented  
**Service:** Running via `systemctl --user status nigel-api` on nigel.local:8500

## What's done (Phase 1: 8 commits, 864 insertions + fixes)

✅ **Core API** — FastAPI service with per-command ESP32 TCP connections (was persistent, refactored Jul 2026)  
✅ **Mode state machine** — 3 modes (awake/idle/annoying) with fallback timeouts  
✅ **Config hot-reload** — beak_offset, timeouts, all tunables editable via API  
✅ **Motor control** — all motor commands, directions, emergency stop  
✅ **Audio + beak sync** — envelope detection, configurable offset timing  
✅ **Daemon lifecycle** — idle/annoying spawn/stop/pause/resume, proper cleanup via systemd  
✅ **systemd service** — auto-restart, survives reboots, graceful shutdown  
✅ **CLI wrapper** — nigelctl (104 lines, replaces 284-line bash)  
✅ **Documentation** — architecture overview + Phase 2 spec  

All endpoints tested live via curl. No orphaned processes on clean shutdown (systemd handles cgroup cleanup).

## What's done (Current session: July 9)

✅ **Mode timeout auto-transition** — Background asyncio task (`_check_timeout_loop`)
   polls every 5 seconds and transitions idle→awake or annoying→idle on timeout

## What's pending (Phase 2: Task 2.1)

❌ **Ask-bird pipeline endpoint** — Port 636-line bash pipeline to Python REST endpoint  
- Input: POST /nigel/ask with JSON question
- Output: JSON with response + timing
- Implementation: Claude CLI + TTS + beak sync (all components already available)
- Estimated: 1–2 hours for experienced Python dev
- Docs: `docs/NIGEL_API_PHASE2.md` (complete spec)

## Files for next session

**Key docs:**
- `docs/NIGEL_API_ARCHITECTURE.md` — System overview, endpoints, deployment
- `docs/NIGEL_API_PHASE2.md` — Detailed Task 2.1 spec with implementation notes

**Code locations:**
- `nigel_api/main.py` — Add /nigel/ask endpoint here
- `nigel_api/audio.py` — Already has play_wav() + envelope detection
- `bin/ask-bird` — Source of truth for current bash pipeline (reference)

**Service info:**
- Service file: `~/.config/systemd/user/nigel-api.service` (enabled, auto-restart)
- Launcher: `~/nigel-ask-bird/bin/nigel-api` (shebang + path setup)
- Config: `~/.nigel_cache/nigel.conf`, `timeouts.conf`
- Logs: `journalctl --user -u nigel-api.service`

## How to verify

```bash
# SSH to Dell
ssh nigel.local

# Check service
systemctl --user status nigel-api    # Should show "active (running)"

# Test API
curl http://localhost:8500/nigel/status | jq .mode
nigelctl mode                         # Should return current mode
nigelctl motor '{"motor":2,"direction":"stop","speed":0}'

# Check logs
journalctl --user -u nigel-api.service --no-pager -n 20
```

## Context for next session

**Prerequisites for implementer:**
- Python 3.8+, FastAPI/uvicorn familiarity
- Async subprocess handling (asyncio.create_subprocess_exec)
- WAV file manipulation (audio envelope detection already written)

**Key gotchas:**
- Claude CLI (`/usr/bin/claude` or GitHub Copilot CLI) must be available
- TTS tools: `piper-tts` preferred, `espeak` fallback
- Subprocess stdout capture needs careful async handling
- Beak sync reuses envelope detection from audio.py (no new tuning needed)

**Testing approach:**
- Start with curl endpoint tests (5–10 questions)
- Verify audio plays and bird moves
- Check ask_history.log logging
- Test error cases (empty question, LLM timeout, TTS failure)

## Ready to hand off

✅ No blockers  
✅ All code tested live  
✅ No orphaned processes  
✅ Service stable (20+ minute uptime verified)  
✅ Documentation complete  
✅ Next task isolated and well-scoped  

Recommend using a larger model (Claude 3.5 Sonnet or better) for Phase 2 — the bash pipeline is complex and porting it correctly matters.
