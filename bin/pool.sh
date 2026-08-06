# shellcheck shell=bash
# pool.sh — Reusable pool cache library for Nigel
# Provides: pool_get, pool_refresh_bg, cached_wav_for, stash_cached_wav
# Source this from ask-bird: source /home/steve/.local/bin/pool.sh

# --- Content-addressed TTS render cache ---
# Cache entries store TEXT as the source of truth; the audio for a given text
# lives at a path derived from sha256(text), so an edited entry automatically
# points at a new (missing) wav and re-renders, while unchanged text keeps its
# pre-rendered audio forever. render_cache_wavs.py pre-populates these same
# paths in the background; the speak path below only renders on a miss.
CACHED_TTS_DIR="${CACHED_TTS_DIR:-$HOME/.nigel_cache/tts_cache}"

# Print the render-cache wav path for a piece of answer text.
# Hash contract shared with render_cache_wavs.py: first 16 hex chars of
# sha256 over the exact utf-8 text — no trimming or normalization, or the
# pre-renderer and the speak path would disagree on the filename.
cached_wav_for() {
    local HASH
    HASH=$(printf '%s' "$1" | sha256sum | cut -c1-16)
    echo "$CACHED_TTS_DIR/tts_${HASH}.wav"
}

# Copy a freshly rendered wav into the render cache (miss self-healing).
# Usage: stash_cached_wav <rendered_wav> <text>
# Copy+rename, not mv: the source is the invocation's private answer wav in
# /tmp, which the caller still needs to play and its EXIT trap will remove.
# The rename makes the cached file appear atomically — a concurrent reader
# sees a whole wav or none.
stash_cached_wav() {
    local SRC="$1" TEXT="$2"
    local DEST
    DEST=$(cached_wav_for "$TEXT")
    mkdir -p "$CACHED_TTS_DIR" 2>/dev/null
    cp "$SRC" "$DEST.partial.$$" 2>/dev/null || return 1
    mv -f "$DEST.partial.$$" "$DEST" 2>/dev/null || return 1
    printf '%s' "$TEXT" > "${DEST%.wav}.txt" 2>/dev/null
    return 0
}

# Read a random entry from a named pool in recommend_cache.json
# Usage: pool_get <pool_name> [RECOMMEND_CACHE_PATH]
# Returns: prints the entry value to stdout, exit 0 on success, 1 on failure
# The caller hands that exact value back to pool_refresh_bg so the refresher
# can evict it by identity. The old "VALUE|INDEX" contract is gone: an index
# captured at read time goes stale the moment a concurrent refresher pops an
# earlier entry (the positional pop then evicts the wrong entry), and the
# '|' delimiter truncated any entry containing a pipe.
pool_get() {
    local POOL_NAME="$1"
    local CACHE_PATH="${2:-${RECOMMEND_CACHE:-$HOME/.nigel_cache/recommend_cache.json}}"
    local RESULT
    # User text and paths ride in as argv, never interpolated into the code
    # string: an apostrophe in either value used to become a SyntaxError
    # silently discarded to /dev/null.
    RESULT=$(python3 - "$CACHE_PATH" "$POOL_NAME" <<'PY' 2>/dev/null
import json, sys, random
path = sys.argv[1]
try:
    with open(path) as f: cache = json.load(f)
except:
    sys.exit(1)
pool = cache.get(sys.argv[2], [])
if not isinstance(pool, list) or len(pool) == 0:
    sys.exit(1)
print(random.choice(pool))
sys.exit(0)
PY
)
    [ -z "$RESULT" ] && return 1
    echo "$RESULT"
    return 0
}

# Fire background refresh for a pool entry that was just used
# Usage: pool_refresh_bg <pool_name> [used_entry]
# used_entry is the exact value pool_get printed; the refresher find-and-pops
# the matching entry under its lock (silent no-op if a concurrent refresher
# already evicted it). Omit it to refresh without evicting anything.
pool_refresh_bg() {
    local POOL_NAME="$1"
    local USED_ENTRY="$2"
    if [ -n "$USED_ENTRY" ]; then
        nohup python3 /home/steve/.local/bin/refresh_nigel_pool.py "$POOL_NAME" --used-entry "$USED_ENTRY" >/dev/null 2>&1 &
    else
        nohup python3 /home/steve/.local/bin/refresh_nigel_pool.py "$POOL_NAME" >/dev/null 2>&1 &
    fi
}
