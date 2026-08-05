#!/usr/bin/env python3
"""One-time transcription of the demo WAVs, with word-level timestamps.

The demo set is fixed, so transcribing once and saving the result beats doing it
at playback: no per-play latency, no network dependency while performing, and
the same line gestures identically every time. Deterministic performance is the
point — a showcase that moves differently on each run is a demo of randomness.

Word timings are what make this worth doing at all. An RMS envelope can tell you
where the emphasis is, but only a transcript can tell you that "welcome" is a
greeting, and only word timings can put the bow ON it.

Idempotent: existing transcripts are skipped unless --force.

    ./bin/transcribe_demos.py            # transcribe anything missing
    ./bin/transcribe_demos.py --force    # redo everything
    ./bin/transcribe_demos.py --list     # show what exists

Key resolution: DEEPGRAM_API_KEY from the environment, then ~/.hermes/.env.
"""

import argparse
import json
import os
import sys
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_DIR = os.path.join(REPO, "demo")
OUT_DIR = os.path.join(DEMO_DIR, "transcripts")
DG_URL = ("https://api.deepgram.com/v1/listen"
          "?model=nova-3&punctuate=true&smart_format=true")


def load_key():
    key = os.environ.get("DEEPGRAM_API_KEY")
    if key:
        return key
    env = os.path.expanduser("~/.hermes/.env")
    if os.path.exists(env):
        with open(env) as f:
            for line in f:
                if line.startswith("DEEPGRAM_API_KEY="):
                    return line.split("=", 1)[1].strip()
    return None


def demo_wavs():
    """Demo WAVs, preferring the base name over its _44100 twin.

    Both encode the same line, so transcribing each would double the API calls
    and produce two transcripts that later have to be kept in step.
    """
    if not os.path.isdir(DEMO_DIR):
        return []
    names = [f for f in os.listdir(DEMO_DIR) if f.lower().endswith(".wav")]
    bases = {n for n in names if not n.endswith("_44100.wav")}
    out = sorted(bases)
    # Keep a _44100 only when it has no base twin.
    for n in sorted(names):
        if n.endswith("_44100.wav") and n.replace("_44100.wav", ".wav") not in bases:
            out.append(n)
    return out


def transcribe(path, key):
    with open(path, "rb") as f:
        audio = f.read()
    req = urllib.request.Request(
        DG_URL, data=audio, method="POST",
        headers={"Authorization": f"Token {key}", "Content-Type": "audio/wav"},
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode())


def extract(raw):
    """Pull just what the planner needs: full text plus (word, start, end)."""
    alt = raw["results"]["channels"][0]["alternatives"][0]
    words = [
        {"word": w["word"], "start": round(w["start"], 3), "end": round(w["end"], 3),
         "confidence": round(w.get("confidence", 0.0), 3)}
        for w in alt.get("words", [])
    ]
    return {"text": alt.get("transcript", ""), "words": words,
            "duration": raw.get("metadata", {}).get("duration")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="retranscribe existing")
    ap.add_argument("--list", action="store_true", help="show status and exit")
    args = ap.parse_args()

    wavs = demo_wavs()
    if not wavs:
        print(f"No demo WAVs in {DEMO_DIR}", file=sys.stderr)
        return 1

    if args.list:
        for n in wavs:
            out = os.path.join(OUT_DIR, n.replace(".wav", ".json"))
            mark = "ok " if os.path.exists(out) else "-- "
            print(f"  {mark} {n}")
        return 0

    key = load_key()
    if not key:
        print("No DEEPGRAM_API_KEY in the environment or ~/.hermes/.env",
              file=sys.stderr)
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    done = skipped = failed = 0
    for name in wavs:
        out = os.path.join(OUT_DIR, name.replace(".wav", ".json"))
        if os.path.exists(out) and not args.force:
            print(f"  skip  {name}")
            skipped += 1
            continue
        try:
            data = extract(transcribe(os.path.join(DEMO_DIR, name), key))
        except Exception as e:
            print(f"  FAIL  {name}: {e}", file=sys.stderr)
            failed += 1
            continue
        with open(out, "w") as f:
            json.dump(data, f, indent=1)
        n = len(data["words"])
        preview = data["text"][:58] + ("…" if len(data["text"]) > 58 else "")
        print(f"  ok    {name}  {n:4d} words  {preview}")
        done += 1

    print(f"\n{done} transcribed, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
