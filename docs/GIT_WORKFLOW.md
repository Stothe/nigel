# Nigel Ask-Bird: Git Workflow

## Repository Location
/home/steve/nigel-ask-bird (on nigel.local)

## Source of Truth
- Code lives in bin/ and git history
- Architecture documented in docs/ARCHITECTURE.md
- Status tracked via git log and branches

## Dev-Test-Deploy Loop (Mac → Dell)

Development happens on the Mac. The dev server runs locally for fast iteration,
then changes are deployed to the Dell.

```bash
# 1. Edit code on Mac, run dev server with --reload
NIGEL_ESP32_HOST=10.0.0.42 ./bin/nigel-api-dev
# Dashboard at http://localhost:8501/nigel/ui/
```

For step 2 (deploying to the Dell), use AGENTS.md's "Dev-Test-Deploy Loop"
procedure, not a bare `rsync -avz --delete` — an unqualified `--delete` rsync
of the whole repo wipes `.venv-dev/`, `__pycache__/`, and other dev-only
directories on the Dell, and misses the `~/.local/bin/` copy step and the
service restart. See AGENTS.md "Mac Dev Setup" > "Dev-Test-Deploy Loop" for
the full rsync exclusion list, which scripts need re-copying to
`~/.local/bin/`, and which service to restart for which change.

## Making Changes

### 1. Branch for Feature Work
```
git checkout -b feature/phase-2a-local-hermes
git checkout -b bugfix/cache-timeout
```

### 2. Add or Update Unit Tests (MANDATORY for Python changes)

**Established Jul 9, 2026.** When the change touches Python backend code (config, API, models, utilities),
add or update unit tests in `tests/`. Run them before committing:
```
python3 -m pytest tests/ -v
```

All tests must pass. This is non-negotiable — it's the safety net that catches regressions when working fast.

Test coverage should grow organically:
- New config model → 10+ test cases (defaults, round-trip, partial files, unknown keys)
- New API endpoint → test cases for success, error cases, validation
- Logic changes → regression tests for the changed behavior
- Bug fixes → regression test proving the bug is fixed

See `references/config-model-pattern.md` for test templates.

### 3. Test on Dell
Make changes, test via ask-bird or debug script.

### 4. Commit with Clear Messages
```
git add bin/ask-bird docs/ARCHITECTURE.md
git commit -m "Phase 2a: Move ask_mac() calls to local hermes

- Remove SSH calls to Mac for Tier 3
- Add local hermes chat integration
- Test with novel queries (nonsense input)
- Verify cache_pool refreshes after each hit
"
```

### 5. Merge to Master
When tested and stable:
```
git checkout master
git merge feature/phase-2a-local-hermes
```

## EXCEPTION: Backlog and Documentation-Only Changes

**Established Jul 9, 2026.** Backlog items and documentation-only edits skip the full git workflow.

**Backlog edits** — updates to `docs/NIGEL_BACKLOG.md`:
- Commit directly to master
- No branch, no review, no approval gate
- Example: `git add docs/NIGEL_BACKLOG.md && git commit -m "Backlog: add ESP32 flapping diagnostics"`

**Documentation-only edits** — updates to README, docs/, or comments that don't affect runtime behavior:
- Commit directly to master
- Test: "Would a running Nigel system behave differently if this change were reverted?"
  - Yes → needs the full branch flow
  - No (it's a README update, backlog entry, or comment fix) → commit to master

This exception does NOT extend to code changes, config changes, or anything that affects how Nigel runs.

## Important Notes

- Cache files (cache_index.json, recommend_cache.json) are NOT tracked.
  They live at /home/steve/.nigel_cache/ and grow at runtime.

- To snapshot cache state (optional):
  cp ~/.nigel_cache/recommend_cache.json docs/recommend_cache.example.json
  git add docs/recommend_cache.example.json
  git commit -m "Document example cache state"

- Before pulling latest from another session, always read docs/ARCHITECTURE.md.
  It tracks what's implemented vs. planned.

## Branches

- master — Stable, production version of ask-bird
- feature/* — New features (e.g., Phase 2a, Phase 2c)
- bugfix/* — Bug fixes

## Checking Status

```
# See what's changed since last commit
git status

# See commit history
git log --oneline

# See changes in a specific file
git diff bin/ask-bird

# See a specific commit
git show <commit-hash>
```

## Revert a Change

If something breaks:
```
git revert <commit-hash>  # Create new commit undoing changes
# OR
git reset --hard <commit-hash>  # Go back in time (lose recent work)
```
