# Archived Nigel API planning docs

These documents describe **superseded** stages of the Nigel API's design —
early planning, a phase handoff, and an optimization plan overtaken by a
different fix. They're kept because they record real decisions and
measurements, but none describes the system as it exists today.

**Current design:** see `docs/ARCHITECTURE.md` for the dispatch chain and API
server overview, `docs/BEAK_SYNC.md` for the beak-sync pipeline, and
`docs/WAKE_WORD.md` for the wake-word listener.

## Why these were archived

| Document | What it was | Why archived |
|---|---|---|
| `NIGEL_API_HANDOFF.md` | Session handoff summary after Nigel API Phase 1 (2026-07-09) | A point-in-time status snapshot from early development. The endpoints, deployment steps, and "current status" it describes have all moved on — `docs/ARCHITECTURE.md` and `AGENTS.md` are the living versions. |
| `NIGEL_API_PHASE2.md` | Task tracker for the ask-bird pipeline endpoint (`/nigel/ask`) | The work it tracked shipped and iterated well past what's described here. Superseded by the current `nigel_api/ask.py` and `docs/ARCHITECTURE.md`. |
| `NIGEL_API_ARCHITECTURE.md` | Full API architecture reference as of Phase 2 (mid-July 2026) | Described a 4-motor-command, WiFi-TCP-to-ESP32, SIGSTOP/SIGCONT-idle-daemon system. All three have since changed: motor control moved into `nigel_api/daemon_manager.py` as asyncio tasks, the ESP32 link moved to a USB serial bridge (`esp32-bridge.service`), and daemon pause/resume became in-process no-ops. Still-true endpoint and deployment content was folded into `docs/ARCHITECTURE.md` before archiving this file. |
| `ASYNC_TCP_WIFI_PLAN.md` | Plan to fix ESP32 command latency and single-client contention with AsyncTCP + concurrent WiFi clients | Marked superseded in its own header back in 2026-07-26: the beak-sync timeline (upload-ahead-of-time, run off the ESP32's own clock) made command latency irrelevant, and the single-client constraint stopped mattering once the API became the only thing that talks to the board. The 2026-08-02 move to a USB serial bridge closed out the WiFi angle entirely — nothing here applies to the current transport. |

## If you come back to these

`NIGEL_API_ARCHITECTURE.md`'s system diagram and endpoint list are a useful
shape reference even though many specifics are stale — just cross-check every
claim against the current code before trusting it. `ASYNC_TCP_WIFI_PLAN.md`'s
own header already does the superseding analysis in detail if AsyncTCP or
concurrent ESP32 clients ever come up again.
