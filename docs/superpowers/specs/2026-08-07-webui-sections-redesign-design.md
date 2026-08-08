# Web UI Redesign: Three Collapsible Sections, Reorderable Cards

**Date:** 2026-08-07
**Status:** Approved (Steve, in-session)

## Goal

Reorganize the single-page WebUI (`nigel_api/static/index.html`) from one flat
card grid into three collapsible sections with responsive, collapsible,
drag-reorderable cards. This is a re-layout: every existing card keeps its
markup, element IDs, and JS functions.

## Decisions (confirmed with Steve)

- Three sections: **Status & General**, **Testing**, **Settings**.
- Card drag-reorder works **within a section only**.
- Layout state persists in **localStorage** (per browser; laptop and iPad can
  differ). No backend changes.
- The four dense cards (Ask Nigel, Speak n Spell, Daemon Tuning, Auto Modes)
  stay **full-width** rows but still collapse and reorder.
- Drag implementation: **vendored SortableJS** (`static/vendor/Sortable.min.js`,
  ~44 KB, pinned release, served locally — no CDN at runtime). Chosen for
  reliable iPad touch drag; everything else stays vanilla JS.

## Section → card mapping (default order)

| Status & General | Testing     | Settings      |
|------------------|-------------|---------------|
| Status           | Eyes        | Config        |
| Mode             | Gestures    | Talking Body  |
| Ask Nigel (wide) | Motor Test  | Daemon Tuning (wide) |
| Run Routine      | Switch Test | Auto Modes (wide) |
| Demo             | Beak Sync   |               |
| Audio            |             |               |
| Speak n Spell (wide) |         |               |

(Audio moved from Testing to Status & General on Steve's request, 2026-08-07.)

## Structure

- Each section: `<section class="ui-section" data-section-id="...">` with a
  header row (title, card count, chevron) and a grid body. Clicking the header
  toggles the body; chevron rotates.
- Grid: CSS grid — `repeat(3, 1fr)` at ≥1100px, `repeat(2, 1fr)` at
  700–1099px (iPad), single column <700px. Wide cards use
  `grid-column: 1 / -1`.
- Each card gains a header bar: drag handle (`⠿`), existing `<h2>` title
  (inline extras like the Status refresh link stay in the title), collapse
  chevron. Clicking the header toggles the card body; the header stays
  visible when collapsed. Buttons/links inside the header do not trigger
  collapse (stopPropagation).
- Every card gets a stable `data-card-id` (kebab-case, e.g. `beak-sync`).

## Reorder + persistence

- One SortableJS instance per section grid: `handle` = card header,
  `animation: 150`, no cross-section group.
- State key `nigel-ui-layout-v1`:
  ```json
  {
    "order": {"general": ["status", "mode", ...], "testing": [...], "settings": [...]},
    "collapsedCards": ["beak-sync"],
    "collapsedSections": ["settings"]
  }
  ```
- Saved on every drag end and collapse toggle.
- On load: reorder DOM nodes per saved order; card IDs present in code but
  missing from the saved order append at their default position; saved IDs
  that no longer exist are dropped silently.
- "Reset layout" link in the footer clears the key and reloads.

## Error handling

- localStorage unavailable/corrupt (JSON parse failure): render default
  layout, skip persistence; controls always work.
- SortableJS failing to load: page works minus dragging (init wrapped in a
  guard).

## Testing / verification

- Python test suite must stay green (no backend changes expected; static file
  serving untouched).
- Browser verification against the dev API at 1280px, 800px, and 375px:
  sections collapse, cards collapse, drag reorder persists across reload,
  reset link restores defaults, and a functional smoke test (status refresh,
  mode display, config load) confirms the existing JS still binds correctly.
