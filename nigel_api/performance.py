"""Scripted body gestures timed to speech.

Builds a SCHEDULE from a saved transcript, then executes it against a clock —
the same shape as the beak timeline, and for the same reason. Deciding what to
do while performing means every decision competes with the deadline it is trying
to hit; deciding beforehand leaves only the timing.

PRE-POSITIONING is the idea this module exists for. A gesture needs the cam at a
particular phase, and reaching it costs real travel — measured over an idle run,
70% of all motion time was commute. Firing a gesture on a word therefore means
either a late gesture or a long unexplained approach.

So the approach is moved EARLIER, into the preceding speech:

    travel_ms = travel(phase_after_previous_gesture -> entry_phase)
    start_at  = cue_time - travel_ms - margin

The commute happens while he is still talking, and the gesture itself lands
clean on the word.

Two consequences follow, both deliberate:

* The approach runs SLOW (low PWM) and the gesture runs FAST (high PWM). In idle
  the approach is part of the visible event, so both share a speed; here the
  approach is hidden setup and the gesture is the point, so they differ.
* When two cues sit too close to reposition between them, the second is DROPPED
  rather than delayed. A gesture on the wrong word reads as malfunction; a
  missing gesture reads as nothing at all, which is far cheaper.
"""

import json
import os
from typing import Dict, List, Optional, Tuple

from .bodycam import (
    GESTURES,
    gesture_entry_phase,
    gesture_span_phase,
    phase_distance,
    phase_to_ms,
)

TRANSCRIPT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "demo", "transcripts",
)

TRAVEL_PWM = 200
"""Approach speed — FAST, which is the opposite of what this originally was.

The first version used 100 on the reasoning that a slow approach would be
unobtrusive under speech. Measured across five demos that was wrong on both
axes, because slow also means LONG:

    travel_pwm   kept  dropped   approach   gesture
           100     11       12      50.1s      7.5s
           200     16        7      32.7s     11.3s
           255     18        5      28.4s     13.0s

A 6.5s crawl is not hidden, it is merely early — and it eats the gap to the next
cue, forcing that gesture to be dropped. Fast approaches keep far more gestures
AND spend far less total time moving.

200 rather than 255 so the approach is no louder than the gesture it sets up;
running the motor flat out under speech trades visual subtlety for audible
whine, and the gain over 200 is two gestures across five demos."""

GESTURE_PWM = 200
"""Gesture speed. Fast enough to read as decisive and to land inside a word
rather than smearing across the next one."""

MARGIN_S = 0.35
"""Slack between the approach finishing and the cue firing. Absorbs command
round-trip and motor spin-up (~40ms measured) without leaving a visible pause."""

# Cue words, matched case-insensitively against the transcript. Chosen from what
# the demos actually say rather than from generic categories — "cheers" and
# "shiver" appear because Nigel says them, not because a taxonomy suggested them.
CUE_WORDS: Dict[str, Tuple[str, ...]] = {
    "bow": ("nigel", "cheers", "alright", "right", "welcome", "bartender"),
    "flourish": ("squawk", "shiver", "timbers", "annoying", "anything", "questions"),
    "look_around": ("tiki", "cocktails", "banter", "pacific", "atoll", "lounge"),
    "duck": ("quiet", "watching", "sit", "forget"),
}


def load_transcript(name: str) -> dict:
    """Load a saved transcript by WAV name or bare stem."""
    stem = os.path.basename(name)
    for suffix in (".wav", ".WAV"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    path = os.path.join(TRANSCRIPT_DIR, stem + ".json")
    if not os.path.exists(path):
        raise FileNotFoundError(f"No transcript for {name}: {path}")
    with open(path) as f:
        return json.load(f)


def find_cues(transcript: dict, max_cues: int = 12) -> List[Tuple[float, str]]:
    """(time, gesture) candidates from cue words, earliest first.

    Spaced by at least 2.5s so a dense sentence cannot produce a stream of
    gestures — the pre-position planner would drop most of them anyway, and
    thinning here keeps the reasoning in one place.
    """
    out: List[Tuple[float, str]] = []
    last_t = -99.0
    for w in transcript.get("words", []):
        word = w["word"].lower().strip(".,!?'\"")
        for gesture, cues in CUE_WORDS.items():
            if word in cues:
                if w["start"] - last_t >= 2.5:
                    out.append((float(w["start"]), gesture))
                    last_t = w["start"]
                break
        if len(out) >= max_cues:
            break
    return out


def plan(
    cues: List[Tuple[float, str]],
    start_phase: float,
    travel_pwm: int = TRAVEL_PWM,
    gesture_pwm: int = GESTURE_PWM,
    margin_s: float = MARGIN_S,
) -> Tuple[List[dict], List[dict]]:
    """Turn cues into a timed schedule. Returns (schedule, dropped).

    Each kept cue contributes two entries: an approach that starts early enough
    to arrive before the cue, and the gesture itself at the cue time.

    A cue is dropped when its approach would have to begin before the previous
    gesture has finished — there is simply no time to be in two places. Dropping
    rather than delaying is the deliberate choice described in the module
    docstring.
    """
    schedule: List[dict] = []
    dropped: List[dict] = []
    phase = start_phase % 1.0
    busy_until = 0.0

    for cue_time, name in cues:
        if name not in GESTURES:
            dropped.append({"time": cue_time, "gesture": name, "why": "unknown"})
            continue
        entry = gesture_entry_phase(name)
        travel = phase_to_ms(phase_distance(phase, entry), "forward", travel_pwm)
        approach_at = cue_time - travel / 1000.0 - margin_s

        if approach_at < busy_until:
            dropped.append({
                "time": cue_time, "gesture": name,
                # Margin is included explicitly: without it the message reads
                # "needs 2.4s, only 2.6s free" next to a drop, which looks like
                # a bug rather than a 0.35s shortfall.
                "why": f"needs {travel/1000:.1f}s approach + {margin_s:.2f}s "
                       f"margin = {travel/1000 + margin_s:.1f}s, only "
                       f"{max(0.0, cue_time - busy_until):.1f}s free",
            })
            continue

        direction = GESTURES[name][0]
        span_ms = phase_to_ms(gesture_span_phase(name), direction, gesture_pwm)

        if travel > 0:
            schedule.append({"at": round(approach_at, 3), "kind": "approach",
                             "gesture": name, "pwm": travel_pwm,
                             "cmd": f"body:run:forward:{travel_pwm}:{travel}"})
        schedule.append({"at": round(cue_time, 3), "kind": "gesture",
                         "gesture": name, "pwm": gesture_pwm,
                         "cmd": f"body:run:{direction}:{gesture_pwm}:{span_ms}"})

        sign = 1 if direction == "forward" else -1
        phase = (entry + sign * gesture_span_phase(name)) % 1.0
        busy_until = cue_time + span_ms / 1000.0

    schedule.sort(key=lambda e: e["at"])
    return schedule, dropped


def plan_for(name: str, start_phase: Optional[float], **kw):
    """Convenience: transcript name -> (schedule, dropped, cues).

    A None start_phase means the cam has never crossed the index, so nothing can
    be planned — the caller must home first. Assuming 0.0 would send every
    approach to the wrong place with full confidence.
    """
    if start_phase is None:
        return [], [], []
    t = load_transcript(name)
    cues = find_cues(t)
    schedule, dropped = plan(cues, start_phase, **kw)
    return schedule, dropped, cues


def describe(schedule: List[dict], dropped: List[dict]) -> str:
    lines = []
    for e in schedule:
        lines.append(f"  {e['at']:7.2f}s {e['kind']:8s} {e['gesture']:12s} "
                     f"pwm={e['pwm']:3d}  {e['cmd']}")
    for d in dropped:
        lines.append(f"  {d['time']:7.2f}s DROPPED  {d['gesture']:12s} ({d['why']})")
    return "\n".join(lines)


async def run_schedule(esp32, schedule: List[dict], logger=None):
    """Execute a schedule against a monotonic clock, alongside audio playback.

    Times are relative to the moment this is awaited, so the caller starts it at
    the same instant playback begins. Sleeps to each entry rather than polling,
    and computes each delay from the ORIGINAL start — accumulating sleeps would
    let per-command latency drift the whole schedule late, which is exactly the
    failure the beak timeline was built to avoid.

    Uses per-command connections, not the beak's persistent socket: two writers
    on one line-framed socket hand replies to the wrong caller.
    """
    import asyncio
    t0 = asyncio.get_event_loop().time()
    for entry in schedule:
        delay = entry["at"] - (asyncio.get_event_loop().time() - t0)
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await esp32.send_cmd(entry["cmd"])
        except Exception:
            # A dropped command loses one gesture; raising would abandon the
            # rest of the performance for the sake of it.
            if logger:
                logger.warning("Performance: %s failed", entry["cmd"])
            continue
        if logger:
            logger.info("Performance %6.2fs %-8s %s",
                        entry["at"], entry["kind"], entry["gesture"])


def total_travel_ms(schedule: List[dict]) -> Tuple[int, int]:
    """(approach_ms, gesture_ms) — how much motion is setup versus payload."""
    a = g = 0
    for e in schedule:
        ms = int(e["cmd"].rsplit(":", 1)[1])
        if e["kind"] == "approach":
            a += ms
        else:
            g += ms
    return a, g
