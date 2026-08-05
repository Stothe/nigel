# shellcheck shell=bash
# pool.sh — Reusable pool cache library for Nigel
# Provides: pool_get, pool_refresh_bg
# Source this from ask-bird: source /home/steve/.local/bin/pool.sh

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
