#!/usr/bin/env python3
"""draft_stalling_bits.py — curation pipeline for Nigel's stalling bits.

Stalling bits (bin/stalling_bits.json) are hand-curated micro-stories played
while Nigel waits on the LLM. Nothing enters that file unreviewed (see
docs/superpowers/specs/2026-08-06-stalling-bits-design.md, "Refresh
pipeline"). This script is the workflow that keeps the pool fresh without
breaking that rule:

    draft   — ask a big model (the `claude` CLI) for N new candidate bits,
              validate them, and stash them in stalling_bits_candidates.json.
              Nothing is added to stalling_bits.json here.
    review  — print candidates for a human to read.
    approve — move specific candidate ids into stalling_bits.json's "bits".
    reject  — drop specific candidate ids from the candidates file.

Only `approve` ever writes stalling_bits.json. `draft`/`review`/`reject`
touch only the candidates file. Approving does not re-render audio —
render_cache_wavs.py picks up new bits on its next sweep; the deploy step
that runs it is a manual follow-up (this script says so on stdout).

This is a human-in-the-loop curation tool, not a hot-path component — unlike
stalling_bits.py it is fine for `draft`/`approve`/`reject` to exit non-zero
and print a clear stderr message on bad input. It must still never corrupt
either JSON file: a failure anywhere aborts before any write.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

MIN_FILLERS = 2
MAX_FILLERS = 4

PERSONA_BRIEF = """\
You are drafting spoken-audio "stalling bits" for Nigel, an animatronic tiki-\
bar parrot bartender at the Kapu Lounge on Kalapu Atoll. Nigel is dry,
slightly grumpy, and fond of the sound of his own voice. A stalling bit plays
while Nigel is "thinking" about a customer's drink question, before the real
answer is ready.

Each bit is a short, coherent micro-story that escalates: a setup line
(starts the bit), 2 to 4 filler lines (played in order, each one step further
into the bit than the last — things get more absurd or more complicated as
it goes), and a closer line (plays the instant the real answer arrives, so it
should work as a triumphant/relieved wrap-up, not a continuation of the
story).

Rules for every line:
- A short, single spoken sentence. This is text-to-speech, not prose on a
  page.
- No markdown, no asterisks, no quotation marks, no emoji, no stage
  directions.
- In Nigel's voice: dry, a little grumpy, a bit self-important, but never
  cruel. British-inflected tiki-bar bartender.
- Each bit should be its own self-contained runbit (e.g. consulting an
  oracle, digging through a back room, interrogating an object) distinct
  from the examples below.
"""


def manifest_path() -> Path:
    """Path to stalling_bits.json (override: NIGEL_STALLING_BITS)."""
    env = os.environ.get("NIGEL_STALLING_BITS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent / "stalling_bits.json"


def candidates_path() -> Path:
    """Candidates file always lives next to the manifest."""
    return manifest_path().parent / "stalling_bits_candidates.json"


def load_json(path: Path) -> dict:
    """Parsed dict from *path*, or {} if it doesn't exist.

    Raises ValueError with a human-readable message on a corrupt file — the
    caller decides whether that's fatal (it always is here: we never want to
    silently treat a corrupt manifest as empty and clobber it on write).
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"cannot read {path}: {e}")
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not contain a JSON object")
    return data


def write_json(path: Path, data: dict):
    """Write *data* as indent=2 JSON, preserving key order (dicts in Python
    3.7+ preserve insertion order; callers build these in the order they
    want on disk)."""
    path.write_text(json.dumps(data, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Pure functions: prompt building, extraction, validation, merge. Kept free
# of I/O and subprocess calls so they're unit-testable without invoking the
# real `claude` CLI.
# ---------------------------------------------------------------------------

def build_prompt(approved_bits: dict, count: int) -> str:
    """The full prompt sent to `claude -p`: persona brief + every approved
    bit as a few-shot example + the ask for N new ones as a JSON object."""
    examples = json.dumps(approved_bits, indent=2) if approved_bits else "{}"
    return (
        f"{PERSONA_BRIEF}\n"
        f"Here are the currently approved bits, as examples of tone, length, "
        f"and shape (do not repeat these ideas or reuse their bit_ids):\n\n"
        f"{examples}\n\n"
        f"Write {count} NEW bits, each with a novel bit_id (lowercase, "
        f"underscore-separated, not among the ids above). Respond with ONLY "
        f"a single JSON object of this exact shape, no other text:\n\n"
        f'{{"bit_id": {{"setup": "...", "fillers": ["...", "..."], '
        f'"closer": "..."}}, ...}}\n'
    )


def extract_json_object(text: str) -> dict:
    """Pull the first JSON object out of *text*, tolerating a ```json ...```
    fence around it (models routinely wrap output that way even when asked
    not to). Raises ValueError with a clear message if none is found or it
    doesn't parse.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty output")

    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else None

    if candidate is None:
        # Fall back to the first balanced-looking {...} span: from the
        # first '{' to the matching last '}' in the text.
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end < start:
            raise ValueError("no JSON object found in output")
        candidate = text[start:end + 1]

    try:
        data = json.loads(candidate)
    except json.JSONDecodeError as e:
        raise ValueError(f"could not parse JSON object: {e}")

    if not isinstance(data, dict):
        raise ValueError("top-level JSON value is not an object")

    return data


def validate_bit(bit_id: str, bit, existing_ids: set) -> str:
    """Empty string if *bit* is a valid bit under *bit_id*, else a
    human-readable reason it was rejected."""
    if not isinstance(bit_id, str) or not bit_id.strip():
        return "empty or non-string bit_id"
    if bit_id in existing_ids:
        return f"id {bit_id!r} already exists in stalling_bits.json"
    if not isinstance(bit, dict):
        return f"{bit_id}: value is not an object"

    setup = bit.get("setup")
    if not isinstance(setup, str) or not setup.strip():
        return f"{bit_id}: missing or empty setup"

    fillers = bit.get("fillers")
    if not isinstance(fillers, list):
        return f"{bit_id}: fillers is not a list"
    clean_fillers = [f for f in fillers if isinstance(f, str) and f.strip()]
    if len(clean_fillers) != len(fillers):
        return f"{bit_id}: fillers contains a non-string or empty entry"
    if not (MIN_FILLERS <= len(clean_fillers) <= MAX_FILLERS):
        return (
            f"{bit_id}: expected {MIN_FILLERS}-{MAX_FILLERS} fillers, "
            f"got {len(clean_fillers)}"
        )

    closer = bit.get("closer")
    if not isinstance(closer, str) or not closer.strip():
        return f"{bit_id}: missing or empty closer"

    return ""


def validate_candidates(raw: dict, existing_ids: set) -> tuple:
    """(valid: dict[id, bit], rejected: list[(id, reason)])."""
    valid = {}
    rejected = []
    for bit_id, bit in raw.items():
        reason = validate_bit(bit_id, bit, existing_ids)
        if reason:
            rejected.append((bit_id, reason))
        else:
            valid[bit_id] = bit
    return valid, rejected


def merge_candidates(existing: dict, new: dict) -> tuple:
    """Merge *new* bits into *existing* candidates; existing entries win on
    id collision. Returns (merged, added_ids, skipped_ids)."""
    merged = dict(existing)
    added = []
    skipped = []
    for bit_id, bit in new.items():
        if bit_id in merged:
            skipped.append(bit_id)
            continue
        merged[bit_id] = bit
        added.append(bit_id)
    return merged, added, skipped


# ---------------------------------------------------------------------------
# I/O-touching helpers.
# ---------------------------------------------------------------------------

def invoke_claude_cli(prompt: str, timeout: int = 120) -> str:
    """Run `claude -p <prompt> --output-format text` and return stdout.

    Raises RuntimeError with a clear message on any failure: CLI missing,
    non-zero exit, or timeout. Never touches the filesystem.
    """
    try:
        result = subprocess.run(
            ["claude", "-p", prompt, "--output-format", "text"],
            timeout=timeout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        raise RuntimeError("claude CLI not found on PATH")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"claude CLI timed out after {timeout}s")

    if result.returncode != 0:
        stderr_tail = result.stderr.decode("utf-8", errors="replace")[-500:] if result.stderr else ""
        raise RuntimeError(f"claude CLI exited {result.returncode}: {stderr_tail}")

    return result.stdout.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Subcommands.
# ---------------------------------------------------------------------------

def cmd_draft(args) -> int:
    m_path = manifest_path()
    c_path = candidates_path()

    try:
        manifest = load_json(m_path)
    except ValueError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    approved_bits = manifest.get("bits")
    if not isinstance(approved_bits, dict):
        approved_bits = {}
    existing_ids = set(approved_bits.keys())

    prompt = build_prompt(approved_bits, args.count)

    try:
        output = invoke_claude_cli(prompt)
    except RuntimeError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    try:
        raw = extract_json_object(output)
    except ValueError as e:
        print(f"draft_stalling_bits: could not parse claude output: {e}", file=sys.stderr)
        return 1

    valid, rejected = validate_candidates(raw, existing_ids)
    for bit_id, reason in rejected:
        print(f"draft_stalling_bits: rejecting candidate: {reason}", file=sys.stderr)

    if not valid:
        print("draft_stalling_bits: no valid candidates drafted", file=sys.stderr)
        return 1

    try:
        existing_candidates = load_json(c_path)
    except ValueError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    merged, added, skipped = merge_candidates(existing_candidates, valid)

    try:
        write_json(c_path, merged)
    except OSError as e:
        print(f"draft_stalling_bits: failed to write {c_path}: {e}", file=sys.stderr)
        return 1

    print(f"draft_stalling_bits: drafted {len(added)} new candidate(s) into {c_path}:")
    for bit_id in added:
        print(f"  + {bit_id}")
    for bit_id in skipped:
        print(f"  (skipped {bit_id}: already in candidates)")
    return 0


def cmd_review(args) -> int:
    c_path = candidates_path()
    try:
        candidates = load_json(c_path)
    except ValueError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    if not candidates:
        print(f"draft_stalling_bits: no candidates in {c_path}")
        return 0

    for bit_id, bit in candidates.items():
        print(f"--- {bit_id} ---")
        if not isinstance(bit, dict):
            print(f"  (malformed entry: {bit!r})")
            continue
        print(f"  setup:  {bit.get('setup', '')}")
        for i, filler in enumerate(bit.get("fillers") or [], 1):
            print(f"  filler {i}: {filler}")
        print(f"  closer: {bit.get('closer', '')}")
        print()
    return 0


def cmd_approve(args) -> int:
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    if not ids:
        print("draft_stalling_bits: no ids given", file=sys.stderr)
        return 2

    m_path = manifest_path()
    c_path = candidates_path()

    try:
        manifest = load_json(m_path)
        candidates = load_json(c_path)
    except ValueError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    if not isinstance(manifest.get("bits"), dict):
        manifest["bits"] = {}
    bits = manifest["bits"]

    missing = [i for i in ids if i not in candidates]
    if missing:
        print(f"draft_stalling_bits: not in candidates: {', '.join(missing)}", file=sys.stderr)
        return 1

    collisions = [i for i in ids if i in bits]
    if collisions:
        print(f"draft_stalling_bits: refusing collision with existing bits: {', '.join(collisions)}", file=sys.stderr)
        return 1

    for bit_id in ids:
        bits[bit_id] = candidates.pop(bit_id)

    try:
        write_json(m_path, manifest)
        write_json(c_path, candidates)
    except OSError as e:
        print(f"draft_stalling_bits: failed to write: {e}", file=sys.stderr)
        return 1

    print(f"draft_stalling_bits: approved {', '.join(ids)} into {m_path}")
    print("draft_stalling_bits: re-render on deploy (render_cache_wavs.py) to get WAVs for the new lines.")
    return 0


def cmd_reject(args) -> int:
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    if not ids:
        print("draft_stalling_bits: no ids given", file=sys.stderr)
        return 2

    c_path = candidates_path()
    try:
        candidates = load_json(c_path)
    except ValueError as e:
        print(f"draft_stalling_bits: {e}", file=sys.stderr)
        return 1

    missing = [i for i in ids if i not in candidates]
    if missing:
        print(f"draft_stalling_bits: not in candidates (ignoring): {', '.join(missing)}", file=sys.stderr)

    removed = []
    for bit_id in ids:
        if bit_id in candidates:
            del candidates[bit_id]
            removed.append(bit_id)

    try:
        write_json(c_path, candidates)
    except OSError as e:
        print(f"draft_stalling_bits: failed to write {c_path}: {e}", file=sys.stderr)
        return 1

    print(f"draft_stalling_bits: rejected {', '.join(removed)}" if removed else "draft_stalling_bits: nothing to reject")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_draft = sub.add_parser("draft", help="ask claude for N new candidate bits")
    p_draft.add_argument("--count", type=int, default=5, help="number of new bits to request (default: 5)")
    p_draft.set_defaults(func=cmd_draft)

    p_review = sub.add_parser("review", help="print candidate bits for reading")
    p_review.set_defaults(func=cmd_review)

    p_approve = sub.add_parser("approve", help="move candidate bit(s) into stalling_bits.json")
    p_approve.add_argument("ids", help="comma-separated bit_id(s) to approve")
    p_approve.set_defaults(func=cmd_approve)

    p_reject = sub.add_parser("reject", help="drop candidate bit(s)")
    p_reject.add_argument("ids", help="comma-separated bit_id(s) to reject")
    p_reject.set_defaults(func=cmd_reject)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
