# Listening cue: silent visual ack replaces the wake chirp

**Date:** 2026-08-06
**Status:** approved (Steve, in session); revised same day after IRL test

## Revision (2026-08-06, after IRL test)

The freeze-and-stare v1 below didn't survive contact with the bird: all
daemons capable of body movement are inactive in awake mode, so there is no
ambient motion for a freeze to contrast against, and Steve observed no
visible cue at wake. Replaced with a **crisp double blink**
(`blink_eyes(255, count=2)`): a positive motion signal instead of an
absence-of-motion signal. Double, because idle blinks are singles — the
double reads as a deliberate "roger."

What stayed from v1 (the parts that fixed the transcripts): no sound
before capture, chirp moved to after capture closes, and the
`/nigel/listen/start` seam — the wake script signals "capture is
beginning," the API owns what the cue looks like, so future cue changes
never touch the wake service. The idle stop/restart machinery, the pose
seek, and `/nigel/listen/stop` were removed as unnecessary.

Second revision, same day: the post-capture "got it" chirp is gone too —
cache hits start speaking in ~0.4s and the chirp stepped on the answer.
Success is acknowledged by the answer itself; only an empty capture still
chirps (a "huh?", with nothing playing for it to step on).

## Problem

The wake acknowledgment chirp plays through the same Jieli puck that owns the
mic, so it bleeds into the first seconds of query capture and masks the
opening words ("How do you make" → "Let me make"; "Tell me a fact about" →
"In fact, about"). Live testing 2026-08-06 confirmed: pausing after the chirp
produces clean transcripts; talking over it garbles the utterance head.
Worse, real users don't pause at all — they say "hey Nigel what's your
favorite color" in one breath, so *any* pre-speech sound is structurally
wrong.

The chirp exists to signal "he heard you." That signal still needs to exist.

## Design

Replace the pre-capture sound with a **sustained visual attention state**,
and move the sound to **after** capture closes, where it can't pollute
anything.

### Wake fires (was: chirp + body/animate)

`handle_wake` fires one non-blocking `POST /nigel/listen/start`, then starts
Deepgram capture immediately. No sound. The endpoint:

1. Cancels any running wake-time body animation (`_body_anim_task`).
2. Stops the idle daemon (`stop_idle`) — no blinks, shifts, or beak twitches
   mid-listen. `pause_idle` is a documented no-op, so stop/start is the real
   mechanism.
3. All-stops the motors, then best-effort seeks the calibrated `home` pose
   ("upright, head straight" — the alert posture). If the seek can't run
   (phase unknown), skip it: stillness + eyes are the load-bearing cue.
4. Opens the eyes (`open_eyes` — idempotent seek to the open contact) and
   leaves them open.

Net effect: the ambient swaying bird abruptly goes **still, upright, and
wide-eyed**. The *contrast* is the signal, so pose-seek accuracy is garnish,
not structure.

### Capture ends with text

1. Play the chirp now — it means "got it" instead of "go ahead," and the
   capture socket is already closed so it can't mask anything.
2. `POST /nigel/listen/stop`: restart the idle daemon.
3. Dispatch to ask-bird unchanged. Thinking-time animation is already
   ask-bird's job on the slow path (`body_anim 120`), and cached answers
   start speaking (beak + talk-body) near-instantly, so the wake script no
   longer starts its own animation.

### Capture ends empty

Keep the existing "huh?" chirp, then `listen/stop`. Unchanged otherwise.

## Non-goals

- No pre-roll audio buffering (capture already starts within ms of wake and
  the queue buffers through the Deepgram connect; one-breath questions work
  once the chirp is gone).
- No change to the speech path's `pause_idle`/`resume_idle` no-ops.
- No new hardware, LEDs, or firmware changes.

## Testing

- API: `/nigel/listen/start` cancels the anim task, stops idle, opens eyes,
  survives a failed pose seek; `/nigel/listen/stop` restarts idle.
- Wake script: `handle_wake` makes no sound before capture; chirps after a
  successful capture and before dispatch; calls listen/start before
  transcribing and listen/stop on both outcomes.
- IRL: Steve re-runs the one-breath gauntlet and watches for the freeze.

## Risks

- Pose seek adds brief motor noise at capture start. Accepted: today a full
  gesture *loop* runs during the entire capture and transcription still
  works; one short seek then silence is strictly quieter.
- Idle stop/start churn per wake. The daemon restarts cheaply and holds no
  state worth preserving across a wake.
