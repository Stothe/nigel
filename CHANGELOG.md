# Changelog

> Dates below are UTC.

## 2026-08-08 — WebUI: three collapsible sections, reorderable cards

The dashboard's flat 16-card grid is now three collapsible sections —
Status & General, Testing, Settings — with cards in a responsive grid
(3 columns desktop, 2 on iPad, 1 on phones; the dense cards still span the
full row). Every card has a header row with a drag handle and collapse
chevron; reordering works within a section via vendored SortableJS 1.15.6
(served locally, picked for reliable iPad touch drag). Card order and
collapse state persist per browser in localStorage with a footer "reset
layout" link. All card internals, element IDs, and JS handlers are
unchanged.

Also: the Mode card's Auto button now remembers the last selected schema.
`active_schema` means "last selected" — `stop_auto()` no longer clears it,
the schema editor no longer nulls it on save/delete, and with exactly one
schema the button just uses it. The "No active auto schema" alert only
appears when there are several schemas and none was ever picked.

## 2026-08-06 — Stalling banter: curated bits replace random pools

The stalling phase made Nigel sound unhinged: `play_thinking` pulled every
line independently from Hermes-generated pools, so a long wait produced a
string of unrelated tiki metaphors — no thread between lines, no
acknowledgment of the question, and unsupervised small-model output going
straight into rotation. On prod the opener pool was empty and the filler
pool held three stale entries, so what little he said also repeated.

Stalling is now scripted. `bin/stalling_bits.json` holds ~9 curated "bits" —
escalating micro-stories (setup → fillers in order → closer) — plus
category openers that acknowledge the question (rum/gin/whiskey/tequila/
vodka/tropical/food/general via keyword match). `bin/stalling_bits.py`
plans each stall: closer first (wired into the transition file before any
playback, since the loop is SIGKILLed when the LLM returns), rotation state
so the same bit never plays twice in a row, and never-crash degradation to
the old hardcoded lines. When a bit runs out, Nigel goes quiet — the
thinking-phase body loop keeps him alive — instead of reciting an eighth
metaphor. `play_transition_phrase` now plays closers via the render cache
(`speak_cached`), so the payoff line is instant instead of paying live TTS
right when the answer is ready.

The `_stalling_*` pools are gone from `pool_config.json` (Hermes is out of
the stalling business). All bit lines are pre-rendered and prune-protected
via `render_cache_wavs.py`'s new `collect_stalling_bits()`. New bits come
from `bin/draft_stalling_bits.py` (drafts via claude CLI with approved bits
as few-shot; `review`/`approve`/`reject` gate entry into the manifest).
Tests: `test_stalling_bits.py`, `test_draft_stalling_bits.py`, and
stalling-bit coverage in `test_render_cache_wavs.py`.

## 2026-08-06 — Body keeps moving through the whole LLM wait

The stalling routine hid the LLM's latency with banter, but the body only
moved while a clip was actually out of the beak: `talking_body_loop` runs
during playback only, `ask-bird`'s `body_anim` fallback no-ops when the API
is up, and `/nigel/body/animate` — built for exactly this and never called —
hands off at the *first* clip, i.e. the stalling opener. Net effect: Nigel
dead-stopped through every 7–19s gap between fillers and the tail wait for
the answer, which read as him having simply quit.

New `animate_while_thinking()` (`nigel_api/audio.py`) gestures across the
whole thinking window and pauses whenever playback's own body loop owns
motor1, exposed as `POST /nigel/body/think` (300s cap, replace-on-recall,
reaped by `/nigel/body/stop`). `ask-bird` starts it before dispatching the
LLM and stops it after the answer plays; the wake worker's existing
`finally` → `/nigel/body/stop` doubles as the backstop for an `ask-bird`
that dies mid-wait. Cadence rides the same `talk_body_*` knobs as talking.

---

## 2026-08-03 — Per-call beak threshold_pct override (infra, unused)

`/nigel/audio/play` and `beakplay` now accept an optional `threshold_pct` that
overrides `nigel.conf`'s `beak_threshold_pct` for one playback, instead of only
globally. Added while chasing beak sync on a long routine clip — tried a
lower per-call threshold there, made it worse (long open-mouth holds AND still
missed small syllables, which pointed at the smoothing logic in
`smooth_open_states()` bridging/dropping windows, not at sensitivity), so the
routine itself was reverted to the global default. Keeping the override as
general infra since it's tested and harmless when unused; not wired into any
routine right now.

---

## 2026-08-03 — Push-to-talk removed

Deleted `bin/nigel_listen`, `bin/nigel_button`, and `deploy/nigel-listen.service` —
wake word (`nigel-wake` / `bin/nigel_wake.py`) is now the sole voice input.
The nigel-listen mic-ownership guard (scoped kills, exit-75 refusal while
nigel-wake is active) landed earlier today in the audit follow-ups wave and
became moot within the same day: the single-owner-mic rule is now structural
— there's only one mic client left to own it — rather than a guard two
programs had to cooperate on. Makefile's `lint-py` gate removed with it
(nigel_listen was its only member); docs (AGENTS.md, README.md,
docs/ARCHITECTURE.md, docs/WAKE_WORD.md, docs/NIGEL_BACKLOG.md) updated to
drop PTT references.

---

## 2026-08-03 — Audit follow-ups wave (17 commits)

Closed everything the audit-fix wave deferred: nigel-listen mic-ownership guard
(scoped kills, exit-75 refusal while nigel-wake is active — PTT is now deliberate
opt-in), bridge health check scoped to attributable replies (firmware echoes no
longer mask a wedged handler) + write-failure counting, esp32 client _closed
race closed on the executor path, speak-pi TERM→grace→KILL group kill (EXIT trap
now runs; timeout 60→200s to respect beakplay's 180s budget), discriminating LRU
regression test, pool.sh's last python3 -c interpolation site hardened, MtimeCache
made Generic[T]. Suite 669 → 684.

---

## 2026-08-03 — Audit-fix wave (overnight, 41 commits)

Full-repo audit (docs/AUDIT-2026-08-02.md) worked through end-to-end: serial-bridge
hardening (fatal startup link check w/ retries, consecutive-timeout self-check,
stale-reply expiry, deferred client accept), client socket poisoning after timeouts,
ask.py/routines kill-on-timeout everywhere, ask-bird anchored mode commands +
argv-safe python snippets + per-invocation output WAV, wake chirp fallback to
3-shortest + bounded Deepgram session + child cleanup, auto-mode dual-motor1
conflict removed, shared HA http client, config kv-parser dedup with corruption
guards + mtime caches, envelope LRU cache + paplay -v fix + odd-truncation close,
identity-based pool eviction, dead scripts deleted (nigel-ctl, esp32_link_test,
seed_wavs, capture_squint, ask-bird.debug, eye-switches firmware), deploy unit
committed to the bridge transport, docs overhauled (AGENTS.md rewrite, WAKE_WORD.md,
archive/), test suite 528 → 669 (and faster). Git history rewritten with filter-repo
to strip ~94MB of firmware build artifacts (repo 48MB → 11.5MB); backup bundle at
~/nigel-ask-bird-pre-rewrite-20260803.bundle.

---

## 2026-08-03 — Introduction Routine: Plays the Full Demo Reel

New `handle_introduction()` routine in `ask-bird`, checked first in `process_question()`. Trigger phrases: "introduce yourself/himself", "tell us/me about yourself". Plays `demo/demo_full.wav` (~2:13) straight through via `beakplay` with `body_anim` running for the duration — a direct payoff, no reluctance/acquiescence phase. Sources the wav from the repo checkout rather than `~/.nigel_cache/`, so `git pull` alone keeps it in sync. Verified live on the Dell end to end (text-only dispatch match + full audio/beak-sync playback).

## 2026-08-03 — Pool Refresher: Self-Pruning Stale WAV Entries

The consumer-side guard (`speak_pool_entry`, 11f68da) stops stale wav paths from being read aloud, but the entries themselves lingered in `recommend_cache.json`, silently shrinking pools — and index-based refresh can't reliably target them because the refresher reorders lists. `refresh_nigel_pool.py` now runs `prune_stale_wav_entries()` on every invocation, inside the existing read-modify-write lock: any absolute `*.wav` entry whose file is missing is dropped (regular pools and `_shitlist` alike), and the slot refills through the normal LLM/fallback path on later refreshes. Pruning runs *after* the index-based pop so the caller's `used_index` still targets the entry it saw. Verified live on the Dell: a stale entry that had accumulated since tonight's manual regen was pruned on first run.

## 2026-08-03 — Ask: Never Read a Stale WAV Path Aloud; Wake Threshold 0.15

Nigel spoke literal filenames ("home slash steve slash dot nigel underscore cache…") when a pool entry pointed at an evicted wav: every play-or-speak fallback in `ask-bird` assumed a non-existent file meant the entry was text and handed it to TTS. Pool indices go stale when a refresher dies mid-cycle (tonight: two Dell reboots left 5 stale entries in `_stalling_openers`/`_stalling_transitions`). New `speak_pool_entry()` helper replaces all seven fallback sites plus `speak_cached`: a `*.wav` value whose file is missing is skipped with a stderr log, never spoken. Stale entries regenerated via `refresh_nigel_pool.py`. Separately, tap replay of a live test session showed missed wakes scoring in the 0.15–0.20 band with zero false fires even at 0.05, so `SHERPA_KWS_THRESHOLD` dropped 0.20 → 0.15 (env drop-in on the Dell; code default unchanged).

## 2026-08-03 — Wake: Threaded Answer Dispatch (No More Post-Answer Deafness)

`handle_wake` used to run the whole interaction inline in the detection loop — including `ask-bird`, which blocks until the answer finishes playing — so the wake detector was deaf for the entire reply (30–60s on a long answer) and any "hey Nigel" in that window was silently discarded. New `AnswerWorker` runs the dispatch on a daemon thread: capture/transcription stays synchronous (it needs exclusive use of the mic stream), then detection resumes immediately while the answer plays. `SpeechGate` already suppresses self-triggering during playback; a new `busy` check in `detection_loop` swallows fresh wakes while an answer is in flight (logged, not queued), and the moment ask-bird exits the next wake is live. `SherpaDetector.reset()` (optional on the detector contract) drops accumulated acoustic context at the speech→quiet transition, since the detector now hears Nigel's own answer. Also disabled the legacy *system-level* `nigel-wake.service` on the Dell — it duplicated the user unit and raced it for the single-owner mic after USB re-enumerations (root cause of the post-recable "no response to hey nigel").

---

## 2026-08-02 — ESP32 Transport: WiFi → USB Serial Bridge

The lingering command dropouts were the WiFi link itself: an A/B test from the Dell measured 18% command loss with p95 latency of 2.8s over WiFi (esp-1 RSSI −69dBm), versus 0 loss and 12.6ms worst-case over USB serial. The firmware already accepted the same newline protocol over USB, so the fix is host-side only: `bin/esp32_serial_bridge.py` (stdlib-only) owns `/dev/nigel-esp32` (CH340, udev rule `deploy/99-nigel-esp32.rules`) and re-exposes the firmware's TCP protocol on `127.0.0.1:5000` — banner included, one command in flight at a time, firmware log chatter filtered from responses. Every existing TCP client works unchanged; production switched via a `NIGEL_ESP32_HOST=127.0.0.1` drop-in on `nigel-api.service`. Bridge runs as user unit `esp32-bridge.service` (`deploy/`), `Restart=always`. `bin/esp32_link_test.py` is the dropout/latency harness used for the A/B. WiFi stays live on the board as a fallback transport — revert is deleting the drop-in.

---

## 2026-08-02 — Ask Flow: Wake-Time Body Animation & Polite Stall Cutover

Two fixes from the first live wake-word sessions. (1) Nigel stood statue-still from the ack chirp until the first clip played — the whole capture + dispatch window. New `POST /nigel/body/animate` (backed by `animate_until_speaking()` in `nigel_api/audio.py`) runs the talking-body gesture loop from the moment the wake word lands and yields motor1 the instant any playback starts; `bin/nigel_wake.py` fires it right after the chirp and reaps it via `POST /nigel/body/stop` when the interaction ends. (2) The LLM answer chopped in-progress stalling talk mid-word: ask-bird's answer path called `/nigel/audio/stop`, which kills the playing clip as well as draining the queue. New `POST /nigel/audio/drain` (`drain_pending()`) drops only what is queued — the playing filler finishes naturally and the answer queues in behind it. ask-bird now freezes the stall loop and kills its children before draining so an orphaned `speak-pi` can't leak a filler after the drain. `/nigel/audio/stop` remains the hard cut for Ctrl+C.

---

## 2026-08-02 — Wake Word: Porcupine Free Tier Sunset & Sherpa-onnx Swap

Porcupine free-tier models became unobtainable after 2026-08-01 (Picovoice account restrictions). Replaced with sherpa-onnx open-vocabulary KWS (Apache-2.0, no account/key/training required). `SherpaDetector` adapter implements the same contract as Porcupine (`process(pcm_int16) -> int`, `.delete()`); model lives at `~/.nigel_cache/sherpa-kws/` with env override `SHERPA_KWS_DIR`. Full integration test (`tests/test_sherpa_integration.py`) passes on the Mac using the tuned `keywords.txt`.

---

## 2026-08-02 — Wake Word: Porcupine

Custom-trained wake-word detectors (livekit-wakeword verifier, Rustpotter DTW model) replaced by a console-generated Porcupine model running in `bin/nigel_wake.py`. Single persistent microphone stream fixes the 2026-07-17 mic-contention race documented in the Wake-Word Research section. Non-speech chirp acknowledgement replaces the spoken greeting. Wake-word detection active in all modes with speech-state suppression via the new `GET /nigel/speech/state` endpoint. Rustpotter script (`bin/nigel_wake_rustpotter.py`) deleted. Full design and spec at `docs/superpowers/specs/2026-08-02-porcupine-wake-word-design.md`.

---

## 2026-07-31 — Body Motion Repeatability

### Branch: `feature/body-repeatability`

**Goal:** The body movements looked "a bit off" and there was no way to tell whether they were. The eyes had a measurement harness; the body's numbers all came from one manual frame-extraction session and could not be re-checked without repeating it by hand.

**The measurement that motivated it.** Nothing — that was the problem. So the harness came first, and then it found something.

**Completed:**
- `bin/bodycheck` + `nigel_api/bodycheck.py` — headless repeatability harness, ~2 min quick pass. Everything is timed by the ESP32's own clock (`home_ms`), so no result depends on network jitter. Layer 1 automates the §1/§2/§4 methods; Layer 2 drives the **real** `_run_gesture` and measures where the cam actually lands.
- Two things the analysis layer has to get right, both tested without hardware: `limit:trace` is a **raw ISR ring**, so bounce and motor-brush EMI land in it and intervals must be taken between contact *groups* — a bounce burst read as several revolutions would halve every measured period. And phases are compared **in error space** against a target; averaging raw phases puts a cluster straddling the wrap point at sd ~0.5 instead of ~0.002.
- Gesture sampling is **round-major** — every start phase, then again. A single ordered sweep confounds commute distance with elapsed time, and those are different faults with different fixes. The first version of the harness swept once, and could not tell them apart; it produced a confident wrong hypothesis (thermal drift) that the round-major run then killed outright (time drift 0.0008 against commute spread 0.0345).

**What it found.** `bodycam`'s period table is a cold-bird snapshot from 2026-07-26. On 2026-07-31, forward at PWM 120 measured **~5.96 s against the table's 6.146 — 3% fast** — with a further ~1.5% of warm-up drift inside a session. `_run_gesture` used the table for both its phase estimate *and* its travel times, so that error multiplied by commute distance, which forward-only repositioning takes up to a full revolution. Three percent of a revolution is 0.03 phase, which is exactly the spread measured.

**The fix.** A home issued while the cam is **already on the index** travels exactly one revolution, so the firmware's own `home_ms` *is* the period — the same cross-check §1 ran against video and `limit:trace`, where all three agreed to 0.9%. The daemon measures this once at startup and carries the ratio as a scale through `period_for` / `phase_to_ms` / `travel_ms_to` / `phase_from_odo`. The table stays the published cold reference; the scale carries today's condition. Do **not** edit 6.146 to 5.96 — the next session would be wrong in the other direction.

Calibration hangs off **daemon start, not `_ensure_homed`**: homing only runs when phase is unknown, which is once per ESP32 boot, so on a board up for days it would never have fired. Attempted once per daemon lifetime either way, and a ratio outside 0.8–1.25 is rejected rather than applied, since it means the cam was not on the index.

**Measured on esp-1, same harness, before and after:**

| | before | after |
|---|---|---|
| commute spread (same gesture, 3 starts) | 0.0345 | **0.0049** |
| max landing error | 0.0373 | **0.0176** |
| park sd | 0.0027 | 0.0020 (§2 measured 0.0020) |
| homing | 5/5, ±25 ms | 5/5, ±22 ms (§4: ±157) |

**Known blind spot, stated in the driver:** homing measures where a gesture *ended*, not the path it took. A gesture can traverse wrongly and still land correctly. Closing that needs the video phase — the `capture_squint.py` / `measure_squint.py` pattern applied to the body.

**Not covered:** the open-loop path (`_body_shift`, `_body_double_shift`, `_body_burst`, `bin/nigel_body_anim.py`), used by annoying mode, talk-time body motion, and the auto-stall filler. Those fire random PWM and host-timed sleeps with no reference to cam phase — random by construction, with no reproducibility to measure. If motion looks wrong during *talking* or *annoying* mode specifically, the answer there is migration to the phase-referenced path, not measurement.

---

## 2026-07-31 — In-Speech Blinks

### Branch: `feature/in-speech-blinks`

**Goal:** Make Nigel blink while he talks. Phase 2 of the squints-and-blinks design; Phase 1 (squint beats) shipped earlier the same day and is not in scope here.

**The measurement that motivated it.** The animation daemons hold off entirely during speech (`_await_quiet`), and the demo is 275 s of speech. Across `demo/*.wav` there are 93 interior silences long enough to carry a blink — and before this change, every one of them passed with the eyes frozen. A bird that never blinks through a 133-second demo reads as dead.

**Completed:**
- `nigel_api/eye_schedule.py` — `plan_blink_schedule(states, window_ms, ...)`, a pure function: smoothed beak-open states in, blink offsets in seconds out. No clock, no hardware, no import from `audio.py`. Placement accuracy is the whole feature, so it is the part worth testing exhaustively without a bird. Interior closed runs over a floor, spaced apart, taken with a probability so the rhythm is not metronomic.
- Spacing is measured from the last **accepted** blink, not the last eligible gap. Measuring from the gap would let a chance-rejected gap suppress its neighbour too, pulling the real rate below the configured chance.
- `_play_wav_inner` derives the schedule from the *same* smoothed states that build the beak timeline — not the raw envelope, whose "silences" smoothing has already bridged into open runs, where a blink would land on a word. It runs as one task beside the existing body task, with offsets relative to the instant `beak:play` is sent, so blinks and beak share a clock origin.
- **The runner takes `esp32`, not the persistent `conn`.** Two tasks writing to one socket interleave and the line-framed reader hands replies to the wrong caller (`audio.py:523-526`); `talking_body_loop` is the precedent. A test greps `_play_wav_inner`'s source for the launch line and fails if `conn` appears on it.
- Fire-and-forget: no status polling. A poll would serialise against the next gap, and the firmware stops the motor on its own switch count regardless. A refused blink is logged at debug and the rest of the schedule continues.
- Five knobs on `NigelConfig` — not a mode config, since the speech path runs in every mode and `_play_wav_inner` already reads `nigel.conf`: `blink_in_speech=True`, `blink_gap_min_ms=600`, `blink_gap_spacing_ms=1500`, `blink_in_speech_chance=0.7`, `blink_in_speech_pwm=150`.
- `blink_in_speech=False` restores exactly the pre-Phase-2 behaviour. That is the rollback path if the bench disagrees with the measurement.
- Dashboard: the five controls on the beak card, with the placement knobs greyed out when the switch is off. The chance field saves a deliberate `0` instead of falling back to the default — the same trap Phase 1 hit with `squint_chance`.
- Measured test against real audio: 133 s of `demo_full.wav` yields 49 eligible slots, one blink every 2.72 s — the natural human rate. Bounds in the test are deliberately loose (20+ blinks, one every 2–6 s) so it guards against "no blinks at all" and "a blink every half second" rather than against a small change in the smoothing constants.

**Why the numbers are what they are.** A counted blink at PWM 150 is ~100–150 ms of lid motion, so the 600 ms gap floor leaves ~450 ms of slack against WiFi jitter of tens of ms — a 3× margin. Firmware `beakExternalHold` holds the beak when an eye command lands mid-timeline and resumes it on the original clock, so the sync cannot drift; and since the blinks sit in silences, the beak has nothing to do during the hold anyway.

**Checked: timeline coarsening cannot misplace a blink.** `_fit_to_capacity` scales `min_gap_ms` up when a timeline overflows the firmware array, and `min_gap_ms` is the run-bridging parameter — so in principle a coarsened beak could be open across a silence the schedule had picked. It does not bite: `demo_full.wav` needs 528 events against a capacity of 2048 and never coarsens at all, and forcing the coarsened states anyway puts 0 of 37 blinks on a word, because bridging only merges runs far shorter than the 600 ms floor. Only past ~8× coarsening (min_gap 1200 ms, i.e. several times the demo's length) could the two overlap.

**Why squints are not in this phase.** Measured: the longest interior silence in a real Nigel utterance is 1450 ms, and a squint beat needs 1.5–4 s of hold. Squints do not fit inside speech at any threshold. If utterance style changes, re-measure before revisiting.

**Corrected while implementing:** the planned config test monkeypatched `CACHE_DIR`, but `read_nigel_conf()` reads `CONF_FILE`, which is bound at import time — so the test was reading the developer's real `~/.nigel_cache/nigel.conf` instead of a temp file. It now redirects both. The bool coercion it was written to guard was already correct.

**Firmware fix — the beak froze mid-utterance (found on the bench).** The first bench run showed the beak staying shut through syllables. Root cause was a pre-existing asymmetry in `nigel_esp32_production.ino` that this feature is the first code ever to exercise: three paths release `beakExternalHold`, and only two of them restored the beak. `motor2:stop` and the `BEAK_HOLD_MAX_MS` reclaim both call `beakDriveLevel(beakCurLevel)`; the eye state machine's five release sites did not. Since `beakTask()` advances the timeline through a hold *without* driving the motor, a beak event landing inside a blink was silently swallowed — `beakCurLevel` recorded "open" while the motor sat at zero, and because the next event is compared against that already-updated level, the beak stayed shut until the transition after it. The `motor2:stop` path's own comment names the symptom exactly: "rather than leaving it shut until the next scheduled transition."

Nothing had exercised this before because nothing else sends an eye command while a beak timeline plays — the animation daemons hold off during speech (`_await_quiet`) and Phase 1 squints never run inside speech. All five eye-side releases now go through `eyeReleaseBeakHold()`, which re-asserts unconditionally when a timeline is live: `eyeDrive(0)` shares motor2's pins with `beakDriveLevel`, so a finishing blink also wipes any level the 1500 ms reclaim had restored while the lids were still moving. Recorded as an invariant in `docs/EYE_PRIMITIVES.md`. **Requires flashing esp-1** — the host-side rollback (`blink_in_speech=false`) avoids the bug without a flash.

**Bench-verified on esp-1** with the firmware fix flashed: blinks fire during the demo and the beak no longer freezes. Read as "so-so but acceptable" — the mechanism works; whether the *rate* is right is still open. `blink_gap_spacing_ms` (raise = calmer) and `blink_in_speech_chance` (lower = rarer) are the taste knobs; `blink_gap_min_ms` is a mechanical safety margin and should be left alone.
 The tests prove the placement arithmetic; only the bird can say whether it reads right. Settled knob values to be recorded here after that pass.

## 2026-07-31 — Squint Beats

### Branch: `feature/squint-beats`

**Goal:** Give idle/annoying/auto eyes an occasional held squint instead of only plain and double blinks, plus reflexive squints on a few reaction triggers.

**Completed:**
- `_do_squint(cfg)`: squint, hold, blink out; `_hold_unless_speech(seconds)` slices the hold and abandons the exit blink if speech starts mid-hold, so a squint never steals a beat from the beak sync. Public wrapper: `squint_beat(cfg=None)`.
- `_eye_beat(cfg)`: the single scheduled-eye-event entry point for all three loops (idle, annoying, auto) — rolls double blink, else squint beat, else plain blink. The double-blink and squint rolls are independent, so the effective squint rate is `(1 - double_blink_chance) * squint_chance`. Replaces `_do_blink_auto` and `_do_double_blink_auto`, deleted as pure pass-throughs now that `_eye_beat` owns the branch.
- All three loops recompute `next_blink` from a clock read taken *after* `_eye_beat` returns, not the stale pre-beat timestamp — otherwise a squint's hold time would get silently subtracted from the following interval.
- Three reaction squints: an unconditional glare on annoying-mode entry (fired before the squawk task starts), a chance-gated squint after an auto routine's line finishes playing, and a chance-gated squint after `/nigel/ask` answers.
- New config knobs on `IdleConfig`/`AnnoyingConfig`/`AutoModeSchema`: `squint_pwm=120`, `squint_chance` (idle 0.15, annoying 0.25, auto 0.15), `squint_hold_min`/`squint_hold_max` (idle & auto 1.5–4.0s, annoying 1.0–2.5s). Plus `AutoModeSchema.squint_after_routine_chance=0.30` and `NigelConfig.squint_after_answer_chance=0.30`.
- Dashboard: Squint PWM/chance/hold added to the daemon-tuning Advanced section (idle + annoying); squint chance/hold/after-routine added to the auto-modes card, whose "Blink" heading is now "Eyes". Both chance fields save a deliberate `0` rather than falling back to a default, so turning squinting off on a schema sticks instead of silently reviving on the next save.
- `docs/EYE_PRIMITIVES.md`: added the Squint beat row to the vocabulary table and two invariants — the beat occupies the blink slot rather than running on its own timer, and a hold yields to speech.

**Found by the whole-branch review, after the tasks were done:**
- **A cancelled squint left the bird physically squinting.** Cancel mid-hold (a mode change, a daemon stop) unwinds `_do_squint` without its exit blink, and the three loop `finally` blocks sent only `motor1:stop`/`motor2:stop`, never `eye:open`. The firmware has no auto-park and awake mode runs no daemon, so Nigel sat squinting until someone clicked Open. All three `finally` blocks now `_park_eyes_open()` (idempotent seek, not coordination machinery), and the annoying-mode entry glare moved inside its `try:` — it had been outside, so a cancel during the glare skipped the `finally` entirely. Regression test verified by reverting the fix and confirming failure.
- **The post-answer squint blocked the HTTP response.** `/nigel/ask` awaited the beat before returning, so 30% of asks left the dashboard on "Thinking…" for 1.5–4.5 s after Nigel had already finished speaking. Now fire-and-forget via `asyncio.create_task`, held in a module-level set so it can't be GC'd mid-flight and discarded on completion, with exceptions logged rather than surfacing as "exception was never retrieved".
- **`test_idle_loop_blinks` was flaky at ~7%** — it pinned every interval and `double_blink_chance` but not `squint_chance`, so a rolled squint's 1.5–4.0 s hold outlasted the test's 0.8 s window. Root-caused and pinned; two other timing tests swapped fixed observation windows for poll-until-condition.
- After an auto routine's line, `next_blink` is now rescheduled from beat end — the loop blocks in `routines.call()` for up to 35 s, so it came out heavily overdue and fired a second beat 0.2 s behind the reaction squint.
- Auto-modes form gained `squint_pwm`, the one `AutoModeSchema` field it didn't cover — a hand-edited value was silently reset to 120 on the next dashboard save.

**Pending:** bench verification on esp-1 (squint reads as a beat not a fault, hold-range tuning, ask-mid-hold behaviour) — see the plan's bench-verification checklist.

## 2026-07-31 — Counted Eye Blinks, Park-Closed Primitive, PWM Sweep

### Branch: `eye-blink-primitives`

**Goal:** Move eye blinks onto the ESP32's cycle-counted primitives and add a park-closed ("close eyes") primitive.

**Completed:**
- Idle/annoying/auto daemon blinks now use firmware `eye:blink:1:{pwm}` (ISR-counted, self-stopping) instead of host-timed blind `motor2:backward` runs; host polls `eye:status` to sequence
- Post-reboot PWM-cap priming via `eye:blink:1:180` → `eye:open` (`eye:close` is refused while `closed_sw=unseen` — spec corrected accordingly)
- New `POST /nigel/eyes/close` / `POST /nigel/eyes/open` endpoints; `eyes_closed` guard inside `_do_blink`/`_do_double_blink` suppresses blinks from all daemons while parked closed
- Default `blink_pwm` settled at **150** — counted blinks at 255 are switch-exact but momentum leaves the lids half closed; 150 is the visually-reliable full blink (dev `~/.nigel_cache` confs updated to match)
- "Fully closed" ruled out by measurement: the closed leaf switch fires at max lid travel (single ~6 ms burst, traced via new firmware `eye:ctrace`); firmware `eye:close` overdrive (`:overdrive_ms` arg, 0–400) was built, bench-tested, and left unused — extra drive past the contact only runs toward reopening. Close = the max-travel squint pose.
- `bin/blink_pwm_sweep.py`: measures lid cycle_ms per PWM with honest rejected/timeout accounting
- Sweep on esp-1: PWM modulates lid speed ~2× (≈200 ms/cycle at PWM 80 → ≈100 ms at 180–200, no stall at 80; erratic above 140 from cam coast). Slow/sleepy blinks live in the 80–140 band; results table in the design spec
- Live smoke test on esp-1: eyes/close parks closed (`result=closed`), eyes/open re-references to rest (`result=rest`)

- Bench iteration settled the final vocabulary (all switch-referenced, documented in `docs/EYE_PRIMITIVES.md`): **blink** (`eye:blink:1:150`, closed→open→stop), **squint** (`eye:squint`, closed triggered then not detected, held; soft — any blink resets it), **open** (idempotent — no-op when already on the contact, which fixed the post-blink half-close). Closed primitive and the `eyes_closed` lock removed.
- New firmware instrumentation kept: `eye:ctrace` (closed-pin raw edge trace); `eye:close` overdrive arg inert but present.

**Legacy sweep — complete.** Every lid movement in routines, modes, and the web UI now goes through the primitives:
- Ask-pipeline "thinking" gesture: `motor2:backward:190` + host sleep → `daemon_mgr.blink_eyes(read_idle_conf().blink_pwm)`, so it follows dashboard tuning instead of a hardcoded 190
- `POST /nigel/auto/test-blink` removed (with `BlinkTestRequest`) — the blind-timed A/B baseline is settled. The dashboard's Test Blink button now posts `/nigel/eyes/blink`, so what it previews is what the auto daemon actually runs
- `blink_dur` deleted from `IdleConfig`/`AnnoyingConfig`/`AutoModeSchema` and both dashboard "Dur" inputs — dead since blinks became firmware-timed. Stale keys in existing conf files and `auto_modes.json` are ignored, so no prod migration step
- Auto-schema `blink_pwm` default 190 → 150 (seed schema and both UI fallbacks), matching the bench-settled value already in the config dataclasses
- Deleted `bin/nigel_idle`, `bin/nigel_annoying`, `bin/nigel_beak_blink.py` (superseded by `daemon_manager.py` / `audio.py`); `bin/ask-bird`'s two `nigel_beak_blink.py` call sites now use `beakplay` like the rest of the script
- `bin/capture_squint.py` marked HISTORICAL — it sends the old `eye:squint:<ms>:<pwm>` form, which now parses the first arg as PWM
- Dashboard squint status text corrected: "blinks paused" → "the next blink resets it" (the `eyes_closed` lock is gone; squint is soft)
- `tests/test_eye_blinks.py::TestLegacyBlindPathsAreGone` locks the gate: the removed endpoint 404s and no `send_cmd` in `nigel_api/main.py` carries `motor2:backward`

**Pending:** prod deploy (Dell conf files may pin old `blink_pwm` — `grep blink_pwm ~/.nigel_cache/*.conf`)

## 2026-07-17 — Wake-Word Research (Rustpotter DTW, WIP)

### Research branch: `feature/wake-word`

**Goal:** Add Rustpotter-based wake-word detection for hands-free "hey nigel" activation.

**Completed:**
- Recorded 50 clean "hey nigel" samples (quiet room, no background noise)
- Recorded ~33 quiet-room baseline samples + 63 ambient samples with music/clinking
- Built Rustpotter DTW model using 8 sample templates
- Tested configuration: threshold 0.50, min_scores 6, band-pass filter (150-1200 Hz)
- Achieved clean detection of "hey nigel" without false positives on ambient noise
- Created `nigel_wake_rustpotter.py` listener script (Rustpotter → Deepgram → ask-bird pipeline)

**Known Issues:**
- **Mic contention race condition:** After Rustpotter detects wake word and exits, arecord struggles to grab the mic from PulseAudio before Deepgram timeout
  - Result: Deepgram receives silence instead of user's query
  - Root cause: Two competing processes (Rustpotter spot, arecord) fighting for same USB audio device
  - Solution needed: Single persistent audio stream feeding both detection and recording
- **Greeting interference:** Playing greeting WAV during detection interferes with query capture (confirmed from shutter button reference implementation)
  - Plan: Use short chirp/beep instead of greeting for wake confirmation

**To Resume:**
1. Replace greeting playback with short bird noise from `~/.nigel_cache/annoying/*.wav` (non-speech)
2. Redesign pipeline: Consider single persistent stream (e.g., `parec` into named pipe) vs persistent Deepgram connection
3. Test full workflow: "hey nigel" → chirp → capture query → Deepgram → ask-bird response
4. Integrate with mode system (interactive mode only)

**Files:**
- `bin/nigel_wake_rustpotter.py` — Listener script (WIP, audio capture issue)
- `~/.nigel_cache/rustpotter/hey_nigel_dtw.rpw` — Trained DTW model
- `~/.nigel_cache/rustpotter/samples/` — 113 training samples (50 positive, 63 negative)

---

## 2026-07-09 — Daemon Config System (Phase 2 Complete)

### Added (5 merged feature branches)

**Branch 1: IdleConfig Model + Tests**
- `IdleConfig` pydantic model (19 fields: timing, PWM, weights, probabilities)
- `read_idle_conf()` / `write_idle_conf()` INI-style config parsers with defaults fallback
- 10 unit tests covering defaults, round-trip, partial files, unknown keys
- Test infrastructure: `tests/__init__.py`, `tests/test_config.py`

**Branch 2: AnnoyingConfig Model + Tests**
- `AnnoyingConfig` pydantic model (24 fields: timing, burst, weights, probabilities)
- `read_annoying_conf()` / `write_annoying_conf()` INI-style config parsers with defaults fallback
- 10 unit tests (20/20 tests passing across both config modules)
- `.pytest_cache/` added to `.gitignore`

**Branch 3: Daemon Config Wiring**
- Removed 44 lines of module-level hardcoded constants from `daemon_manager.py`
- `_run_idle()` and `_run_annoying()` now call `read_idle_conf()` / `read_annoying_conf()` at task start
- All daemon helper methods accept `cfg` parameter and use `cfg.*` instead of constants
- Config → constant mapping verified (all 19 idle + 24 annoying params match old defaults exactly)
- Gentle path hardcoded values (80-150 PWM, 0.5-1.5s dur) preserved as intended

**Branch 4: Config REST Endpoints + Daemon Restart**
- `GET /nigel/config/idle` — returns idle config from disk as JSON
- `PUT /nigel/config/idle` — accepts IdleConfig JSON, writes to idle.conf, returns updated config
- `GET /nigel/config/annoying` — returns annoying config from disk as JSON
- `PUT /nigel/config/annoying` — accepts AnnoyingConfig JSON, writes to annoying.conf, returns updated config
- `POST /nigel/daemon/restart` — restarts active daemon, reloads config from disk
- Updated `GET /nigel/config` to include idle + annoying in response

**Branch 5: Daemon Tuning UI Card**
- New dashboard card in `nigel_api/static/index.html` — "Daemon Tuning"
- Mode selector tabs: [Idle] [Annoying] — live config switching
- Basic pane: timing intervals (blink, body shift, squawk/twitch, beak twitch for idle)
- Advanced pane (collapsible): PWM ranges, durations, probability weights
- Annoying mode extras: burst config, aggressive weight, sub-weights
- [Save] button → PUTs to config endpoint
- [Restart Daemon] button → POSTs to restart endpoint, re-reads config from disk
- CSS: tabs, card layout, responsive design (matches Kapu Tracker light theme)
- JavaScript: mode switching, load on page open, save/restart workflows

### Changed
- GIT_WORKFLOW.md: Unit tests now **MANDATORY** for Python changes (not optional)
- GIT_WORKFLOW.md: Added EXCEPTION section for backlog/doc-only edits (skip git workflow)
- README.md: Removed silent mode from mode table (killed Jul 2026); updated motor tuning reference
- NIGEL_API_ARCHITECTURE.md: Phase 2 complete; added new config endpoints; updated data files section
- CHANGELOG.md: Added this entry (Phase 2 summary)

### Testing
- All 20 unit tests passing (10 IdleConfig + 10 AnnoyingConfig)
- Manual testing: save → restart daemon → observe new values in motor behavior
- Security scans: clean (no hardcoded secrets, shell injection, eval/exec, pickle vulnerabilities)
- Code review: 5 branches reviewed, 0 issues found

### Known issues
- Gentle path PWM/duration hardcoded (not configurable via UI) — backlogged as "gentle config model"

## 2026-07-08 — Modes System + Pause/Resume Idle Daemon

### Added
- `bin/nigelctl` — New CLI tool for mode management (`mode [name]`, `status`, `menu`)
- Mode system: **interactive**, **idle**, **silent** — one at a time, persisted at `~/.nigel_cache/mode`
- Voice-controlled mode switching via `handle_mode_command()` in ask-bird (highest dispatch priority)
- Auto-wake: silent → interactive on non-mode question. Idle stays idle.
- `deploy/nigel-listen.service` — Systemd service file tracked in repo
- `CHANGELOG.md` — This file

### Changed
- `ask-bird`: Idle daemon lifecycle uses **SIGSTOP/SIGCONT** (pause/resume) instead of kill/restart
- `ask-bird`: `start_idle()` checks `kill -0` PID before spawning — handles orphaned daemons
- Idle daemon tracked via PID file at `/tmp/nigel_idle.pid` (no more `pkill -f` self-destruct)
- `ask-bird` set_mode() delegates to `nigelctl` for daemon management
- `nigel_listen`: Reads mode file, skips greeting/chirp in non-interactive modes
- `ping` → `nc -q 1` in nigelctl status (avoids hangs)

### Fixed
- `nigel-listen.service`: Added `Environment=PATH=/home/steve/.local/bin:/...` — `beakplay` was crashing
  under systemd because `~/.local/bin/` wasn't in PATH (restart counter hit 9).
- `handle_mode_command`: Widen pattern matching from exact strings to globs (`*"wake"*` catches
  "wake up nigel", "nigel wake up", etc.)
- Double audio on wake-up: `set_mode("interactive")` already speaks, removed redundant `speak-pi`
- One-shot mode: Resume idle daemon before exit (previously left daemon in T state permanently)
- `set -u` crash: `local idle_pid=""` required, `local idle_pid` causes "unbound variable"

### Removed
- Old `pkill -f` in daemon management — self-destructs via SSH (pkill matches the calling shell)
- Old `start_idle` / `kill_idle` cycle — replaced with `pause_idle` (SIGSTOP) / `resume_idle` (SIGCONT)

## 2026-07-08 — Annoying Mode + Mode Timeouts

### Added
-  — Background annoying mode daemon: aggressive body motion (PWM 120-255, longer bursts, jitter sequences) + random audio playback at 30-90s intervals
-  — 39 pirate-bird squawk WAV files (6.4MB)
-  — Per-mode timeout configuration (, )
-  — Epoch timestamp refreshed on interaction
-  — Refresh mode activity timestamp
-  — Check if current mode has timed out, auto-switch to fallback
- Mode timeout background thread in  — Checks every 30s
- Activity timestamp refreshed after each ask-bird interaction
-  as a valid mode throughout the system
-  now shows remaining timeout for current mode

### Changed
-  — Added annoying daemon lifecycle management (start/kill on mode switch)
-  — Added annoying as option 3
- Idle/annoying daemons are mutually exclusive (only one runs at a time)
