#!/usr/bin/env python3
"""stalling_bits.py — pick a coherent stalling plan for one LLM wait.

Reads stalling_bits.json (next to this script; override: NIGEL_STALLING_BITS)
and emits a tab-separated plan on stdout for bin/ask-bird's play_thinking:

    CLOSER<TAB>text     transition line for when the answer arrives
    OPENER<TAB>text     category acknowledgment line
    LINE<TAB>text       setup, then fillers, IN PLAY ORDER

CLOSER comes first so the shell can wire the transition file before any
playback starts — the stall loop is SIGKILLed the moment the LLM returns,
so anything written late is lost.

Bit choice rotates: the last-played bit id is stored in
~/.nigel_cache/last_stalling_bit (override: NIGEL_BITS_STATE) and is never
picked twice in a row (when more than one bit exists).

This runs on the hot path of every LLM stall. It must never crash: any
problem (missing/corrupt manifest, empty pools, unwritable state) degrades
to printing nothing — ask-bird then falls back to its hardcoded lines.
"""

import json
import os
import random
import re
import sys
from pathlib import Path

GENERAL = "general"


def manifest_path() -> Path:
    env = os.environ.get("NIGEL_STALLING_BITS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent / "stalling_bits.json"


def state_path() -> Path:
    env = os.environ.get("NIGEL_BITS_STATE")
    if env:
        return Path(env)
    return Path(os.path.expanduser("~/.nigel_cache")) / "last_stalling_bit"


def load_manifest() -> dict:
    """Parsed manifest, or {} on any problem."""
    path = manifest_path()
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"stalling_bits: unreadable manifest {path}: {e}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _clean_lines(value) -> list:
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v.strip()]


def match_category(question: str, manifest: dict) -> str:
    """First category whose keyword appears (word-bounded) in the question.

    Iterates in manifest order so more specific categories can be listed
    first. Unknown/no-match falls back to "general".
    """
    keywords = manifest.get("category_keywords")
    if not isinstance(keywords, dict):
        return GENERAL
    q = question.lower()
    for category, words in keywords.items():
        for word in _clean_lines(words):
            if re.search(r"\b" + re.escape(word.lower()) + r"\b", q):
                return category
    return GENERAL


def pick_opener(category: str, manifest: dict, rng: random.Random) -> str:
    openers = manifest.get("category_openers")
    if not isinstance(openers, dict):
        return ""
    pool = _clean_lines(openers.get(category)) or _clean_lines(openers.get(GENERAL))
    return rng.choice(pool) if pool else ""


def pick_bit(manifest: dict, rng: random.Random) -> tuple:
    """(bit_id, bit_dict) avoiding the last-played bit; ("", {}) if none."""
    bits = manifest.get("bits")
    if not isinstance(bits, dict):
        return "", {}
    valid = {
        bit_id: bit for bit_id, bit in bits.items()
        if isinstance(bit, dict) and isinstance(bit.get("setup"), str) and bit["setup"].strip()
    }
    if not valid:
        return "", {}

    last = ""
    try:
        last = state_path().read_text().strip()
    except OSError:
        pass

    candidates = [b for b in valid if b != last] or list(valid)
    bit_id = rng.choice(candidates)

    try:
        sp = state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(bit_id)
    except OSError as e:
        # Rotation state is best-effort; a repeat beats a crash.
        print(f"stalling_bits: cannot persist rotation state: {e}", file=sys.stderr)

    return bit_id, valid[bit_id]


def build_plan(question: str, rng=None) -> list:
    """List of (tag, text) tuples; empty on any degradation."""
    rng = rng or random.Random()
    manifest = load_manifest()
    if not manifest:
        return []

    bit_id, bit = pick_bit(manifest, rng)
    if not bit_id:
        return []

    plan = []
    closer = bit.get("closer")
    if isinstance(closer, str) and closer.strip():
        plan.append(("CLOSER", closer))

    category = match_category(question, manifest)
    opener = pick_opener(category, manifest, rng)
    if opener:
        plan.append(("OPENER", opener))

    plan.append(("LINE", bit["setup"]))
    for filler in _clean_lines(bit.get("fillers")):
        plan.append(("LINE", filler))
    return plan


def collect_texts() -> set:
    """Every renderable line in the manifest (for render_cache_wavs.py):
    category openers, setups, fillers, closers. Never raises.
    """
    manifest = load_manifest()
    texts = set()

    openers = manifest.get("category_openers")
    if isinstance(openers, dict):
        for pool in openers.values():
            texts.update(_clean_lines(pool))

    bits = manifest.get("bits")
    if isinstance(bits, dict):
        for bit in bits.values():
            if not isinstance(bit, dict):
                continue
            setup = bit.get("setup")
            if isinstance(setup, str) and setup.strip():
                texts.add(setup)
            closer = bit.get("closer")
            if isinstance(closer, str) and closer.strip():
                texts.add(closer)
            texts.update(_clean_lines(bit.get("fillers")))

    return texts


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "plan":
        print("usage: stalling_bits.py plan <question...>", file=sys.stderr)
        return 2
    question = " ".join(argv[1:])
    for tag, text in build_plan(question):
        print(f"{tag}\t{text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
