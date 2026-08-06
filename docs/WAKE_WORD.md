# Wake Word — how it works

Nigel listens for "hey Nigel" continuously and answers without a button
press. This describes the current design — verified against
`bin/nigel_wake.py` (`nigel-wake.service`) as of the 2026-08 audit fixes.

## Architecture

```
   arecord (one process, owns the mic)
        │
        ▼
   MicStream ──► queue ──► detection_loop
                               │
                               ├── SherpaDetector.process(frame)
                               │     (sherpa-onnx KeywordSpotter, "hey nigel")
                               │
                               │  detected, not speaking, not busy
                               ▼
                           handle_wake()
                               │
                               ├── play_chirp()            non-speech ack, <1s
                               ├── start_body_animation()   fills the dead air
                               ├── ensure_awake()            idle -> awake if needed
                               ├── transcribe_stream()       Deepgram STT over the
                               │                             SAME mic stream
                               └── AnswerWorker.start(text)
                                       │
                                       ▼ (daemon thread, detection resumes immediately)
                                   dispatch_ask_bird(text)
                                       │
                                       ▼
                                   bin/ask-bird  →  nigel_api  →  serial bridge  →  ESP32
```

Detection, capture, and the answer dispatch are three different concerns
that used to be tangled together (and briefly two competing mic owners —
see "Single-owner mic" below). The current design keeps exactly one process
reading the mic, and moves the slow part (the answer) off the thread that
has to keep listening.

## Single-owner-mic rule

`MicStream` spawns exactly one `arecord` process for the life of the service
and fans its output out through a bounded queue. **Nothing else may open the
audio device while the service runs.** An earlier attempt (Rustpotter) died
on two processes fighting over the USB mic; detection and query capture now
read from the same stream instead of stopping and restarting it, which also
closed a race that fed Deepgram silence during the handoff.

If `arecord` dies (USB hiccup, device re-enumeration), the reader thread
respawns it with exponential backoff (1s → 10s cap) and keeps counting
`restarts`.

Wake is now the only mic client — push-to-talk was removed 2026-08-03, so
the single-owner rule is structural rather than a convention two programs
had to cooperate on.

## Detection: sherpa-onnx KWS

`SherpaDetector` wraps `sherpa_onnx.KeywordSpotter` behind the same
`process(frame) -> int` / `delete()` contract the previous (retired)
livekit-wakeword / Porcupine-shaped detectors used, so `detection_loop`
doesn't know or care which engine is behind it.

- **Model dir:** `~/.nigel_cache/sherpa-kws/` by default, overridable with
  `SHERPA_KWS_DIR`. Expects `encoder.onnx`, `decoder.onnx`, `joiner.onnx`,
  `tokens.txt`, `keywords.txt` — the free pre-trained
  `sherpa-onnx-kws-zipformer-gigaspeech-3.3M` model from the sherpa-onnx
  releases. No account or access key required. `main()` refuses to start if
  any of those five files is missing.
- **Threshold:** `keywords_threshold`, set via `SHERPA_KWS_THRESHOLD`. Code
  default is `0.20`; **the live value on the Dell is `0.15`**, set via an
  env drop-in (not the code default) after tap-forensics on 2026-08-02 showed
  zero ambience false-fires down to 0.05, while mid-distance attempts on the
  lavalier mic sat right at the 0.15-0.20 margin. Lower = more sensitive.
- **Threads:** pinned to `num_threads=1`. onnxruntime's intra-op pool
  busy-spins between inferences; at 31 inferences/sec that burned a steady
  45% CPU "idle" on the Dell with more threads. Single-threaded decode still
  measures RTF 0.043 (~20x faster than realtime).
- Each detection resets the spotter's internal stream (`reset_stream`) so one
  utterance can't double-fire, and `SherpaDetector.reset()` is called
  whenever Nigel stops talking (see SpeechGate below) to drop acoustic
  context accumulated from his own voice.

## SpeechGate: don't wake on your own voice

`SpeechGate` polls `GET /nigel/speech/state` (TTL-cached, 0.2s) to answer
"is Nigel speaking right now?" cheaply. It's **fail-open**: if the API is
unreachable, it assumes quiet — a missed suppression is at worst a false
wake, whereas fail-closed would make the bird permanently deaf whenever the
API hiccups.

`detection_loop` checks the gate twice:
- Before honoring a detection (`gate.speaking()`) — a keyword recognized
  while Nigel is mid-sentence is ignored and logged.
- On the speaking→quiet transition (`poll_transition()`) — buffers are
  flushed (`slicer.flush()`, `stream.flush()`) and the detector's context is
  reset, because it just finished decoding Nigel's own answer.

## Chirp ack: a real-time "I heard you" cue

`play_chirp()` plays a random wav from `~/.nigel_cache/annoying/` directly
via `paplay` — **not** through the API's `/nigel/audio/play` beak pipeline,
which uploads a beak timeline to the ESP32 first and has been observed to
take multiple seconds (once a 10s timeout) before any sound comes out. An
ack that lands a second late isn't an ack. The tradeoff: the chirp doesn't
move the beak; full beak sync resumes for the actual answer.

The pool is filtered to plain chirps/whistles, not full bird calls, which
can contain word-like syllables that would pollute the Deepgram transcript
that follows:

- **Gate:** clips at or under `CHIRP_MAX_SECONDS` (1.2s) qualify.
- **Fallback:** if nothing passes the gate, use the `FALLBACK_POOL_SIZE`
  (3) shortest successfully-measured clips — never the full (speechy) pool,
  which would recreate the exact pollution the gate exists to prevent.
- Computed once per process and cached (`_chirp_pool_cache`) — the directory
  doesn't change while the service runs.

## Capture: Deepgram STT over the live mic stream

`transcribe_stream()` opens a Deepgram streaming WebSocket
(`nova-3`, `linear16`, 16kHz, `interim_results=true`, `endpointing=2000`,
`utterance_end_ms=2000`) and feeds it 200ms chunks read from the same
`MicStream` the detector uses — there is no separate "stop detecting, start
recording" handoff.

- **`interim_results=true` is load-bearing twice over:** Deepgram
  400-rejects `utterance_end_ms` without it, and a live capture used to run
  the full 20s (`MAX_REC`) because `speech_final` never arrived without it.
  Only finals are collected into the result; interims just keep the session
  alive.
- **Bounded session (`DG_SESSION_GRACE`):** the whole exchange is wrapped in
  `asyncio.wait_for(..., timeout=max_rec + DG_SESSION_GRACE)` — `MAX_REC`
  (20s) plus 10s of grace for a stalled-but-alive socket. Without this bound,
  a connection that accepts audio but never replies would deafen the bird
  indefinitely, since this runs on the thread handling detection. On timeout
  this is logged explicitly (`str(TimeoutError())` is `""`, so a bare
  `[dg err: ]` would otherwise be the only trace) and the capture is dropped.
- Either `speech_final` on a `Results` message or a separate `UtteranceEnd`
  message ends capture — whichever arrives first.

## Answer dispatch: threaded, not inline

`AnswerWorker` runs `dispatch_ask_bird()` — which blocks until `ask-bird`
exits, i.e. until the whole reply has played — on a daemon thread instead of
the detection thread. This closed the historical "post-answer deafness" bug:
running the dispatch inline meant the wake detector was deaf for the entire
reply (30-60s on a long answer), and any "hey Nigel" said in that window was
silently discarded.

- `busy()` reports whether an answer is currently in flight;
  `detection_loop` swallows fresh detections while `busy()` is true (logged,
  not queued) rather than starting a second overlapping answer.
- The moment `ask-bird` exits, `busy()` drops and the next wake is live —
  no fixed recovery window.
- The worker tracks the live `ask-bird` child `Popen` handle
  (`on_start`/`_set_child`) specifically so `terminate_child()` can kill it
  on `SIGTERM`/`SIGINT` cleanup — otherwise a service stop would leave the
  spawned `ask-bird` process (and its playback) running as an orphan.
- `stop_body_animation()` always runs in the worker's `finally`, so the
  wake-time body animation doesn't keep running out its clock if `ask-bird`
  errors.

## Body animation during the dead air

While *listening*, the bird deliberately holds still — the capture cue is
the silent double blink (`start_listening_cue()` → `/nigel/listen/start`),
not body motion. Movement during the *thinking* wait is `ask-bird`'s job:
on a cache miss it fires `/nigel/body/think`, whose loop gestures through
the whole LLM wait (including the gaps between stalling fillers) and yields
motor1 whenever a clip is actually playing.

`stop_body_animation()` (→ `/nigel/body/stop`) survives as the worker's
`finally` backstop: it reaps any body task still running when `ask-bird`
exits — including an orphaned thinking loop if `ask-bird` died mid-wait —
so an errored dispatch can't leave the bird running out a 120s clock.

## Debugging: `NIGEL_WAKE_TAP`

Set `NIGEL_WAKE_TAP=/path/to/file` and `detection_loop` appends every raw
audio chunk it consumes to that file (flushed each write) — ground truth for
"what did the detector actually hear," independent of what the detector
decided. Used for tap-replay forensics when tuning `SHERPA_KWS_THRESHOLD`
(this is how the 0.15 live value was chosen — see above).

## Service notes

- Runs as a systemd **user** unit, `nigel-wake.service` — `systemctl --user`,
  not `sudo systemctl`. `ExecStart` is `~/.local/bin/nigel_wake`, a thin
  wrapper that execs `~/.local/bin/nigel_wake.py` under the `wake_venv`
  Python (`pip install sherpa-onnx numpy websockets`, absent from the
  Mac dev venv — `sherpa_onnx`/`websockets` import guarded at module load so
  the rest of the file stays importable for tests).
- Deploying a change to `bin/nigel_wake.py` requires re-copying it (and
  `bin/nigel_wake`) into `~/.local/bin/` — see AGENTS.md's Dev-Test-Deploy
  Loop. A plain repo rsync does not touch `~/.local/bin/`.
- The Deepgram key is read from the environment first
  (`DEEPGRAM_KEY`/`DEEPGRAM_API_KEY`), then `~/.hermes/.env` as a fallback —
  deliberately not baked into the committed unit file. Set it via a drop-in
  (`systemctl --user edit nigel-wake`) if you'd rather pin it per-unit.
- A legacy **system-level** `nigel-wake.service` was found still enabled on
  the Dell alongside the user unit — it duplicated the user unit and raced
  it for the single-owner mic after USB re-enumerations (root cause of one
  "no response to hey nigel" incident). Disabled 2026-08-03. If wake stops
  responding after a reboot, check `systemctl status nigel-wake` (system,
  no `--user`) isn't back.
