# Docs — where to start

Reading order depends on what you came for.

**"How does this whole thing work?"**
→ [../HOW-IT-WORKS.md](../HOW-IT-WORKS.md) — the end-to-end technical deep
dive. Read this first; everything below is detail behind it.
→ [../FAQ.md](../FAQ.md) — short answers to the common questions.

**"I want to build/wire something like this."**
→ [HARDWARE.md](HARDWARE.md) — parts, ESP32 pin map, motor driver hookup.
→ [electronics/](electronics/) — the measurement and reverse-engineering
notes behind it: switch timing, cam calibration, donor-toy internals.

**"How does subsystem X work?"**
→ [ARCHITECTURE.md](ARCHITECTURE.md) — dispatch chain and pipeline overview.
→ [BEAK_SYNC.md](BEAK_SYNC.md) — the audio→beak timeline design and calibration.
→ [WAKE_WORD.md](WAKE_WORD.md) — wake-word listener, model layout, tuning.
→ [EYE_PRIMITIVES.md](EYE_PRIMITIVES.md) — the switch-referenced eyelid contract.
→ [ROUTINES.md](ROUTINES.md) — scripted trigger-phrase handlers.
→ [HOME_ASSISTANT.md](HOME_ASSISTANT.md) — the smart-home integration.

**"How is this developed and deployed?"**
→ [../AGENTS.md](../AGENTS.md) — dev setup, env vars, the dev-test-deploy loop.
→ [GIT_WORKFLOW.md](GIT_WORKFLOW.md) — branch and deployment conventions.
→ [../CHANGELOG.md](../CHANGELOG.md) — dated engineering notes on what changed and why.

**Archives** (`archive/`, `electronics/archive/`) hold superseded designs,
kept for their reasoning — each has a README explaining what replaced it.
