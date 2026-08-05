# Nigel Routines Documentation

Routines are pre-scripted interaction patterns that handle specific trigger phrases and deliver scripted responses, often with audio payoffs.

## Architecture

Routines are **first in the dispatch chain** in `ask-bird`. When a question comes in:

1. **Check for routine match** → if match found, execute routine and return (no further processing)
2. Check Tier 1 drink cache
3. Check Tier 2 recommendation cache
4. Fall back to Tier 3 LLM

This means routines take absolute priority and can't be overridden by cache hits.

**Location in code:** `process_question()` function, line 337 in `bin/ask-bird`:

```bash
process_question() {
    local QUESTION="$*"
    handle_impersonation "$QUESTION" && return 0      # ← Routines checked first
    check_drink_cache "$QUESTION" && return 0
    check_rec_cache "$QUESTION" && return 0
    # ... rest of flow
}
```

---

## Current Routines

### Introduction Routine

**Handler:** `handle_introduction()` in `bin/ask-bird` (checked first in `process_question()`)

**Trigger phrases:**
- "introduce yourself" / "introduce himself"
- "tell us about yourself" / "tell me about yourself"

**Behavior:** Plays the full demo reel (`demo/demo_full.wav`, ~2:13) straight through via `beakplay`, with `body_anim` running for the duration. No reluctance/acquiescence phase — it's a direct payoff.

**Audio source:** `demo/demo_full.wav` in the repo (not `~/.nigel_cache/`) — the repo is checked out on the Dell too, so `git pull` alone keeps it in sync with no manual copy step.

### Impersonation Routine

**Handler:** `handle_impersonation()` (lines 234–281 in `bin/ask-bird`)

**Trigger phrases:**
- "do an impression" / "do an impersonation"
- "iago" / "josé" / "jose" (character-specific)
- "impression" + any other words
- "impersonation" + any other words

**Behavior flow:**

1. **Reluctance phase** — Nigel protests doing impressions
   - Randomly selects from `_impersonation_reluctance` pool in `recommend_cache.json` (7 phrases)
   - Examples: "I'm not a party trick, you know," "What do I look like, a cabaret act?," "You think I trot out impressions on command?"
   - Spoken via `speak-pi` (local TTS)

2. **Acquiescence phase** — Nigel gives in
   - Randomly selects from `_impersonation_acquiescence` pool in `recommend_cache.json` (6 phrases)
   - Examples: "Oh, fine. Here we go," "Alright, but I'm not making a habit of this," "Fine. If it'll shut you up."
   - Spoken via `speak-pi`

3. **Audio payoff** — Plays a pre-recorded character impression WAV file
   - Character detection:
     - If "iago" in query → plays random `imp_iago_*.wav`
     - If "josé" or "jose" in query → plays random `imp_jose_*.wav`
     - If just "impression" without character → plays random WAV from entire pool
   - Files stored in `~/.nigel_cache/impersonations/`
   - Played via `aplay` to audio device `plughw:0,0`

**Available impressions:**

Currently 5 WAV files available:
- `imp_iago_big_surprise.wav` (794 KB) — Iago surprised reaction
- `imp_iago_bozo.wav` (529 KB) — Iago calling someone a bozo
- `imp_iago_cant_take_anymore.wav` (881 KB) — Iago exasperated
- `imp_iago_drop_off_cliff.wav` (704 KB) — Iago threatening to drop someone off a cliff
- `imp_jose_buenos_dios.wav` (148 KB) — José greeting (Buenos Días)

All sourced from Disney's *Aladdin* (Iago) and Disney's *Saludos Amigos* (José).

**Example interaction:**

```
USER: "Do an Iago impression"

NIGEL (reluctance):
  "What do I look like, a cabaret act?"
  [0.3 second pause]

NIGEL (acquiescence):
  "Fine. If it'll shut you up."
  [0.3 second pause]

NIGEL (audio playoff):
  [Plays imp_iago_big_surprise.wav — Iago's voice: "AAAAHHH!"]
```

---

## Adding New Routines

To add a new routine:

1. **Create handler function** in `bin/ask-bird`:
   ```bash
   handle_my_routine() {
       local QUESTION="$1"
       # Trigger detection logic
       # Execute behavior
       # Return 0 on success, 1 on no-match
   }
   ```

2. **Call in `process_question()`**:
   ```bash
   handle_my_routine "$QUESTION" && return 0
   ```
   (Insert at the top, before drink cache checks)

3. **Add phrases to `recommend_cache.json`** if needed:
   ```json
   "_my_routine_phrases": [
       "phrase 1",
       "phrase 2"
   ]
   ```

4. **Store audio files** in `~/.nigel_cache/my_routine/` (if WAV payoff is used)

5. **Test trigger phrase matching** before deployment

---

## Routine Limitations

- **No parameters** — Routines can't accept arguments from the user (e.g., "do an iago impression of a pirate" won't work)
- **Hard-coded file paths** — Routine audio must live in specific directories
- **No caching** — Routine responses aren't added to `recommend_cache.json` (they're pre-recorded)
- **Character-specific only** — Impersonation routine handles only Iago, José, and random

---

## API RoutineManager (Jul 10, 2026)

**Routines in the Python API** (`nigel_api/routines.py`) are a separate concept from bash routines in ask-bird. They're named async callables registered in a `RoutineManager` — callable from daemon tasks, API endpoints, or (via curl) from ask-bird.

### Architecture

```python
# nigel_api/routines.py
class RoutineManager:
    def register(self, name: str, func: RoutineFunc): ...
    async def call(self, name: str, **kwargs): ...
    def list(self) -> list[str]: ...
```

The `DaemonManager` owns a `RoutineManager` instance and registers internal methods as routines:

```python
# In DaemonManager.__init__():
self.routines = RoutineManager()
self.routines.register("squawk", self._play_random_squawk)
```

### API Endpoints

- `GET /nigel/routines` — List registered routines
- `POST /nigel/routine/{name}` — Trigger a routine by name (returns `{"routine": "squawk", "called": True}`)

### Calling from ask-bird

Bash routines can call API routines via curl:

```bash
curl -s -X POST http://localhost:8500/nigel/routine/squawk
```

This lets bash routines (ask-bird) and Python daemons (idle/annoying) share the same building blocks.

### API Routines vs Bash Routines

| Concept | API Routines | Bash Routines |
|---------|-------------|---------------|
| **Location** | `nigel_api/routines.py` + `DaemonManager` | `bin/ask-bird` (bash functions) |
| **Trigger** | Daemon loop, API endpoint, curl | Keyword match in user question |
| **Scope** | Motor actions, audio playback with beak sync | Scripted dialog, pre-recorded WAV, TTS |
| **ESP32 access** | Per-command TCP (open → send → close) | Via subprocess (`beakplay`, which hands the WAV to `nigel_api`'s `/nigel/audio/play`) |
| **Reusability** | Daemons + API + ask-bird all call same routine | Only ask-bird dispatch chain |

### Adding a New API Routine

1. Add the method to `DaemonManager` (or wherever it belongs)
2. Register it in `__init__()`: `self.routines.register("name", self._method)`
3. Call it from daemon loops: `await self.routines.call("name")`
4. Call it from ask-bird: `curl -s -X POST http://localhost:8500/nigel/routine/name`

### Calling Routines from Daemon Loops

Daemon tasks (idle, annoying) call routines through the RoutineManager instead of hardcoding method calls:

```python
# Instead of: await self._play_random_squawk()
# Daemon does:
await self.routines.call("squawk")
```

This decouples the trigger mechanism (mode timer) from the triggered behavior (routine). A mode becomes a schedule of routines to call at intervals, not a hardcoded loop.

---

## Future Routines (Backlog)

Potential routines could include:
- Song performance (pre-recorded clips)
- Jokes with punchlines
- Greetings (elaborate hello rituals)
- Emote responses (angry, confused, drunk)
- Interactive games (trivia, riddles)

---

## Implementation Notes

- Routines **must return 0** to signal success and prevent further processing
- Routines **must return 1** to signal no-match and allow fall-through to next handler
- Reluctance/acquiescence phrases stored in `recommend_cache.json` as special `_routine_name_*` keys
- Audio files should be WAV format, mono or stereo, 16-bit PCM
- Device routing to `plughw:0,0` (speaker output on Dell)
