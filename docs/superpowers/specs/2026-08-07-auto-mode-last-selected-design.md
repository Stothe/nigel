# Auto Mode: Remember the Last Selected Schema

**Date:** 2026-08-07
**Status:** Approved (Steve, in-session)

## Problem

Clicking **Auto** in the Mode card frequently alerts "No active auto schema
configured" even though a schema was used moments ago. The UI and backend both
erase the memory of which schema was last active:

- `stop_auto()` nulls `active_schema` in `auto_modes.json`
  (`nigel_api/daemon_manager.py:940-945`), so leaving auto mode forgets the
  choice.
- The frontend writes `active_schema: null` on every schema save and delete
  (`nigel_api/static/index.html`, `saveSchema()` / `deleteSchema()`).

## Design

Redefine `active_schema` as **"last selected schema"** rather than "schema of
the currently running auto daemon". Whether auto is *running* is already
answered by `daemon_mgr.auto_running` (task liveness), not config — the
`current_schema` property and status endpoint gate on `auto_running`, and
startup resume gates on the persisted mode being `auto`. So keeping
`active_schema` set while auto is off changes no behavior except remembering.

### Changes

1. **`daemon_manager.stop_auto()`** — stop clearing `active_schema`. The
   config keeps the last selected name.
2. **Frontend `saveSchema()` / `deleteSchema()`** — preserve the current
   `active_schema` when writing the config. Track it in a `_activeSchema`
   variable loaded by `loadAutoModes()`. On delete, null it only when the
   deleted schema *is* the active one.
3. **Mode card Auto button** (`setMode('auto')`) — resolution order:
   1. `active_schema` set and valid → activate it.
   2. Not set, but exactly one schema exists → activate that one.
   3. Otherwise → keep the current alert directing to the Auto Modes card.

No API surface changes. `POST /nigel/config/auto-modes/activate` already
persists `active_schema` via `start_auto()`.

## Error handling

- `active_schema` naming a schema that no longer exists: the activate endpoint
  404s; the Auto button falls through to cases 2/3 by validating against the
  fetched schema map before calling activate.
- Startup with mode=auto and a stale `active_schema`: existing guard already
  falls back to awake.

## Testing

- New API-level tests (pytest, existing FastAPI test client patterns):
  - activate then deactivate → `active_schema` still set.
  - `stop_auto()` leaves `active_schema` intact.
  - startup guard behavior unchanged (existing tests keep passing).
- Frontend logic is exercised manually in the browser during the web UI
  redesign verification pass.
