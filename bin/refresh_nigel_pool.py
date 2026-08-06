#!/usr/bin/env python3
"""refresh_nigel_pool.py — Data-driven cache pool refresher for Nigel.
Reads pool config from pool_config.json and drives all dynamic pools.
No more if/elif chains — add a pool to pool_config.json and it works.
File-locked to prevent concurrent write races.

Pools with "output_format": "wav" in pool_config.json will have entries
pre-rendered to WAV via nigel-voice (edge-tts + shrill chain). The pool
stores WAV file paths instead of raw text. Stalling banter no longer lives
here — it moved to curated bits in stalling_bits.json (see stalling_bits.py).
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

CACHE_FILE = os.path.expanduser("~/.nigel_cache/recommend_cache.json")
CONFIG_FILE = os.path.expanduser("~/.local/bin/pool_config.json")
WAV_CACHE_DIR = os.path.expanduser("~/.nigel_cache/wav_cache")
LOCK_FILE = CACHE_FILE + ".lock"
LOG_FILE = os.path.expanduser("~/.nigel_cache/refresh_nigel_pool.log")

# Ensure hermes and nigel-voice are findable from the background refresh
_BASE_PATH = os.path.expanduser("~/.hermes-venv/bin:~/.local/bin:")
os.environ["PATH"] = _BASE_PATH + os.environ.get("PATH", "/usr/bin:/bin")


def lock() -> int:
    """Acquire exclusive lock on the cache file. Returns fd, caller must unlock()."""
    fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def unlock(fd: int):
    """Release lock and close fd. Safe to call even if lock wasn't acquired."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    except Exception:
        pass


def _log_fatal(message: str):
    """Best-effort append of a fatal-startup message to LOG_FILE.

    main() runs detached via `nohup ... >/dev/null 2>&1 &`, so a print() or
    an uncaught exception here vanishes without a trace. This is the only
    way a corrupt pool_config.json becomes visible instead of just silently
    draining the pools over days.
    """
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} {message}\n")
    except OSError:
        pass  # logging is best-effort; it must not mask the real exit


def load_config():
    """Load pool configuration from pool_config.json.

    Returns:
        dict with 'pools' and optional 'shitlist_config' keys.

    Exits the process (after logging to LOG_FILE) on a missing or corrupt
    config file, rather than letting json.load raise into a bare traceback
    that nohup discards silently.
    """
    try:
        with open(CONFIG_FILE) as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        _log_fatal(f"load_config failed: {CONFIG_FILE}: {exc}")
        sys.exit(f"refresh_nigel_pool: cannot load {CONFIG_FILE}: {exc}")


def load_cache():
    """Load the recommend cache from disk.

    Returns:
        dict (empty dict if file doesn't exist or is corrupt).
    """
    if not os.path.exists(CACHE_FILE):
        return {}
    with open(CACHE_FILE) as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {}


def save_cache(cache):
    """Atomically write the cache dict to disk (write to temp file, then rename)."""
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f, indent=2)
    os.replace(tmp, CACHE_FILE)


def _cleanup_stale_wav(entry):
    """Delete the WAV file and its beak-envelope sidecar (<wav>.env.json)
    if entry is a WAV path. No-op for text entries.

    Pool filenames are timestamped and never reused, so a sidecar left
    behind here would be litter forever — nothing else ever deletes it.
    """
    if isinstance(entry, str) and entry.startswith(WAV_CACHE_DIR):
        for path in (entry, entry + ".env.json"):
            try:
                os.remove(path)
            except OSError:
                pass


def prune_stale_wav_entries(cache):
    """Drop pool entries that point at WAV files which no longer exist.

    A refresher killed mid-cycle (e.g. host reboot) can leave entries
    referencing deleted files under wav_cache/. Consumers already skip such
    entries at playback (speak_pool_entry in ask-bird), but they linger in the
    cache and shrink the usable pool. Runs on every invocation, inside the
    lock, so the cache heals itself at the data source; dropped slots refill
    through the normal LLM/fallback path on later refreshes.

    Only absolute paths ending in .wav are candidates — text entries are
    never touched. A dropped entry's beak-envelope sidecar (<wav>.env.json)
    is deleted too: the WAV is already gone, so the sidecar is orphaned and
    the timestamped filename will never be reused. Returns the number of
    entries dropped.
    """
    def is_stale(entry):
        return (
            isinstance(entry, str)
            and entry.endswith(".wav")
            and os.path.isabs(entry)
            and not os.path.exists(entry)
        )

    def drop_stale(pool):
        kept = []
        for e in pool:
            if is_stale(e):
                try:
                    os.remove(e + ".env.json")
                except OSError:
                    pass
            else:
                kept.append(e)
        return kept

    dropped = 0
    for key, pool in cache.items():
        if key == "_shitlist" or not isinstance(pool, list):
            continue
        kept = drop_stale(pool)
        dropped += len(pool) - len(kept)
        cache[key] = kept

    shitlist = cache.get("_shitlist")
    if isinstance(shitlist, dict):
        for drink, pool in shitlist.items():
            if isinstance(pool, list):
                kept = drop_stale(pool)
                dropped += len(pool) - len(kept)
                shitlist[drink] = kept

    return dropped


def render_wav(text, pool_name):
    """Render text to WAV via nigel-voice (edge-tts + ffmpeg shrill chain).

    Renders to a private scratch path, NOT nigel-voice's default
    /tmp/bird_out.wav. This runs in the background while the bird may be
    speaking, and /tmp/bird_out.wav is the file ask-bird plays answers from —
    nigel-voice wipes its output before writing, so sharing it would delete the
    answer mid-sentence.

    Args:
        text: The text to render.
        pool_name: Pool name for the filename prefix.

    Returns:
        Absolute path to the rendered WAV, or None on failure.
    """
    os.makedirs(WAV_CACHE_DIR, exist_ok=True)
    ts = int(time.time() * 1000)
    wav_path = os.path.join(WAV_CACHE_DIR, f"{pool_name}_{ts}.wav")
    # Scratch lives outside WAV_CACHE_DIR: nigel-voice puts intermediates
    # alongside its output, and a stray .tts.wav in the cache would be picked up
    # by the pool's *.wav glob.
    scratch = f"/tmp/nigel_voice_{os.getpid()}_{ts}.wav"

    try:
        env = dict(os.environ, NIGEL_VOICE_OUT=scratch)
        result = subprocess.run(
            ["nigel-voice", text],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if result.returncode == 0 and os.path.exists(scratch):
            shutil.copy(scratch, wav_path)
            return wav_path
    except Exception:
        pass
    finally:
        for leftover in (scratch, f"/tmp/nigel_voice_{os.getpid()}_{ts}.tts.wav",
                         f"/tmp/nigel_voice_{os.getpid()}_{ts}.prompt.txt"):
            try:
                os.remove(leftover)
            except OSError:
                pass
    return None


def generate_response(prompt, skills=None):
    """Generate a response from the local Hermes LLM.

    Args:
        prompt: The question/prompt to send.
        skills: Optional comma-separated skill string to load.

    Returns:
        Cleaned response text (markdown stripped), or None on failure.
    """
    cmd = ["hermes", "chat"]
    if skills:
        cmd.extend(["-s", skills])
    cmd.extend(["-q", prompt, "-Q"])
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        out = result.stdout.strip()
        # Strip session_id line if present
        lines = [l for l in out.split("\n") if not l.startswith("session_id:")]
        answer = "\n".join(lines).strip()
        # Strip markdown formatting
        answer = re.sub(r'\*\*([^*]+)\*\*', r'\1', answer)  # **bold**
        answer = re.sub(r'\*([^*]+)\*', r'\1', answer)      # *italic*
        answer = re.sub(r'__([^_]+)__', r'\1', answer)       # __underline__
        answer = re.sub(r'##+\s*', '', answer)                # ## headings
        # Strip numbered lists
        answer = re.sub(r'^\d+\.\s*', '', answer, flags=re.MULTILINE)
        answer = answer.strip()
        if answer and "ERR_" not in answer:
            return answer
    except Exception:
        pass
    return None


def evict_used_entry(pool, used_entry, used_index=-1):
    """Remove the entry the caller just consumed. Mutates pool in place.

    Identity form (used_entry, preferred): find-and-pop the FIRST entry equal
    to used_entry. If no entry matches — a concurrent refresher already
    evicted it, or the prune pass dropped it — silently do nothing. This is
    what makes overlapping refreshers safe: an index captured at read time
    goes stale the moment another refresher pops an earlier entry, and the
    positional pop then evicts the WRONG entry (the used line repeats and an
    unused entry's WAV gets deleted).

    Index form (used_index, deprecated): pop by position. Kept only for old
    callers — the refresher runs detached from ~/.local/bin and can be
    invoked by a not-yet-redeployed caller during a mixed deploy. Ignored
    when used_entry is given.
    """
    if used_entry is not None:
        try:
            i = pool.index(used_entry)
        except ValueError:
            return
        _cleanup_stale_wav(pool[i])
        pool.pop(i)
    elif 0 <= used_index < len(pool):
        _cleanup_stale_wav(pool[used_index])
        pool.pop(used_index)


def refresh_pool(pool_name, pool_config, cache, used_entry=None, used_index=-1):
    """Refresh a single pool - remove used entry, generate fresh one, cap size.

    The used entry is identified by value (used_entry, the exact string the
    caller read from the pool) or — deprecated — by position (used_index).
    See evict_used_entry for why identity won.

    Handles both regular pools and shitlist pools (prefixed with 'shitlist:').
    Static pools (config['static']=True) are skipped — they are never refreshed.
    Falls back to config['fallbacks'] if the pool drops below 2 entries.

    Pools with config['output_format'] == 'wav' will have entries rendered
    to WAV via nigel-voice and store file paths instead of raw text.
    """
    is_shitlist = pool_name.startswith("shitlist:")
    config = pool_config["shitlist_config"] if is_shitlist else pool_config["pools"].get(pool_name)

    if not config:
        print(f"{pool_name}: no config found, skipping")
        return

    if config.get("static"):
        print(f"{pool_name}: static pool, skipping refresh")
        return

    use_wav = config.get("output_format") == "wav"
    max_size = config.get("max_size", 5)
    prompt_template = config.get("prompt", "")
    skills = config.get("skills", "")
    fallbacks = config.get("fallbacks", [])

    if is_shitlist:
        drink_name = pool_name[9:]  # strip "shitlist:" prefix
        shitlist = cache.get("_shitlist", {})
        pool = shitlist.get(drink_name, [])
        if not isinstance(pool, list):
            pool = [pool] if pool else []
        orig_size = len(pool)

        evict_used_entry(pool, used_entry, used_index)

        if prompt_template:
            prompt = prompt_template.replace("{question}", drink_name)
            new_resp = generate_response(prompt, skills)
            if new_resp:
                if use_wav:
                    wav_path = render_wav(new_resp, pool_name)
                    pool.append(wav_path if wav_path else new_resp)
                else:
                    pool.append(new_resp)

        if orig_size <= 1 and len(pool) < 2 and fallbacks:
            for fb in fallbacks:
                if len(pool) < max_size:
                    if use_wav:
                        wav_path = render_wav(fb, pool_name)
                        pool.append(wav_path if wav_path else fb)
                    else:
                        pool.append(fb)

        while len(pool) > max_size:
            _cleanup_stale_wav(pool[0])
            pool.pop(0)

        shitlist[drink_name] = pool
        cache["_shitlist"] = shitlist
        print(f"Shitlist '{drink_name}': {orig_size} -> {len(pool)} insults")

    else:
        pool = cache.get(pool_name, [])
        if not isinstance(pool, list):
            pool = [pool] if pool else []
        orig_size = len(pool)

        evict_used_entry(pool, used_entry, used_index)

        if prompt_template:
            new_resp = generate_response(prompt_template, skills)
            if new_resp:
                if use_wav:
                    wav_path = render_wav(new_resp, pool_name)
                    pool.append(wav_path if wav_path else new_resp)
                else:
                    pool.append(new_resp)

        if orig_size <= 1 and len(pool) < 2 and fallbacks:
            for fb in fallbacks:
                if len(pool) < max_size:
                    if use_wav:
                        wav_path = render_wav(fb, pool_name)
                        pool.append(wav_path if wav_path else fb)
                    else:
                        pool.append(fb)

        while len(pool) > max_size:
            _cleanup_stale_wav(pool[0])
            pool.pop(0)

        cache[pool_name] = pool
        print(f"{pool_name}: {orig_size} -> {len(pool)} responses")

    save_cache(cache)


def parse_used_arg(argv):
    """Parse the optional 'which entry was used' CLI argument.

    argv is sys.argv[1:] minus nothing — i.e. [pool_name, ...rest].
    Returns (used_entry, used_index); exactly one of them is meaningful.

    New callers pass the entry's exact value (identity form):
        refresh_nigel_pool.py <pool> --used-entry <entry value>
    Old callers pass a bare integer index (deprecated; kept for the mixed
    deploy window — the detached refresher at ~/.local/bin can be invoked
    by a not-yet-redeployed caller):
        refresh_nigel_pool.py <pool> <index>
    A bare non-integer second argument is treated as an entry identity:
    it cannot be a legacy index, and real entries (wav paths, banter
    lines) are never pure integers.
    """
    used_entry = None
    used_index = -1
    if len(argv) >= 3 and argv[1] == "--used-entry":
        used_entry = argv[2]
    elif len(argv) >= 2 and argv[1] != "--used-entry":
        try:
            used_index = int(argv[1])
        except ValueError:
            used_entry = argv[1]
    return used_entry, used_index


def main():
    """CLI entry point: refresh a single pool entry.

    Usage: refresh_nigel_pool.py <pool_name> [--used-entry <value> | used_index]

    Reads pool_config.json for the pool definition, then:
      1. Locks the cache file
      2. Loads current cache
      3. Pops the used entry (by identity; by position for legacy callers)
      4. Generates a fresh entry via LLM (or uses fallbacks)
      5. Caps the pool to max_size
      6. Saves and unlocks
    """
    if len(sys.argv) < 2:
        return

    pool_name = sys.argv[1].strip()
    used_entry, used_index = parse_used_arg(sys.argv[1:])

    time.sleep(0.5)  # Brief delay so caller finishes audio

    pool_config = load_config()

    # Lock entire read-modify-write cycle so concurrent refreshers serialize
    fd = lock()
    try:
        cache = load_cache()
        refresh_pool(pool_name, pool_config, cache,
                     used_entry=used_entry, used_index=used_index)
        # Prune AFTER refresh_pool: identity eviction is immune to the
        # shifting, but the deprecated index form still pops by position and
        # pruning first would shift indices under it.
        pruned = prune_stale_wav_entries(cache)
        if pruned:
            print(f"pruned {pruned} stale wav entr{'y' if pruned == 1 else 'ies'}")
            save_cache(cache)
    finally:
        unlock(fd)


if __name__ == "__main__":
    main()
