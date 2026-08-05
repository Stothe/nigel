# How Did You Do That? — Nigel, the Talking Animatronic Bartender Bird

*The technical deep dive, for the people who saw the videos and asked.*

Nigel is a Hasbro animatronic parrot (Squawkers McCaw family — the classic
two-motor cam-stack design) that I gutted and rebuilt into a voice-activated
tiki bartender. You say "hey Nigel," ask him a question, and he answers out
loud in a shrill British accent with his beak moving in sync with the words,
his eyes blinking, and his body shifting around like he's thinking about it.

He knows drink recipes. He has opinions. He runs a bar.

Here's the whole pipeline, end to end:

```
mic ──"hey Nigel" (sherpa-onnx KWS)──► wake service ──Deepgram STT──►
  dispatcher ──routine / drink cache / recipe DB / local LLM──►
    edge-tts + ffmpeg "shrill chain" ──► playback API
      (computes beak envelope, uploads motor timeline)
        ──USB serial──► ESP32 ──► beak, eyes, body motors
```

Everything below is how each stage actually works, including the parts that
fought back.

## The hardware

- **The bird:** a donor Hasbro animatronic parrot. Two DC motors drive
  everything through cam stacks: **motor1** moves the body (lean/sway),
  **motor2** drives the head — run it forward and the beak opens, run it
  backward and the eyelids cycle. That's it. Two motors, no servos, and every
  expressive thing Nigel does is choreography on top of that constraint.
- **The beak is spring-loaded.** The motor opens it; a spring closes it. This
  turns out to be a gift (more in the beak-sync section).
- **The eyelids report position.** The lid cam closes real switch contacts at
  known points in its travel, so blinks can be measured rather than guessed.
- **The controller:** an ESP32 DevKit v1 driving both motors through a
  TB6612FNG dual H-bridge, running ~2,000 lines of custom Arduino firmware —
  a motor controller with a command protocol, a beak animation scheduler,
  and an eyelid state machine. (Full pin map and wiring in
  `docs/HARDWARE.md`.)
- **The host:** a Dell thin client running Linux. It runs the wake-word
  listener, the speech pipeline, a FastAPI daemon, and a local LLM. There is
  no Raspberry Pi and no cloud server; the only network calls are speech
  APIs.

## The transport war story

The ESP32 originally hung off WiFi as a little TCP server on port 5000. It
worked — except the board's WiFi power management (modem-sleep) introduced
brutal latency spikes, and even after tuning that away I was left with an 18%
packet-loss floor to that corner of the room. You cannot lip-sync a beak over
a link that eats one in five packets.

The fix was to stop using WiFi entirely: the ESP32 now plugs into the host
over USB. A udev rule pins the CH340 serial adapter to a stable
`/dev/nigel-esp32` device name, and a small bridge daemon owns that port and
re-exposes it as a TCP↔serial bridge on `127.0.0.1:5000`. The rest of the
stack never changed — it still "talks TCP to port 5000," it just doesn't know
the radio is gone.

## Wake word: "hey Nigel"

The wake listener is a Python service built on **sherpa-onnx open-vocabulary
keyword spotting** (the free pre-trained zipformer "gigaspeech 3.3M" model —
no account, no API key, no per-wake fees). I got here the scenic route: a
custom-trained wake model was hopelessly data-starved, and a commercial
option's free tier died before I could deploy it.

Details that mattered:

- **One process owns the microphone.** A single `arecord` runs for the life
  of the service and fans audio out through a queue. An earlier design had
  the detector and the query recorder opening the mic separately, and the
  stop/start handoff was a race that occasionally fed the transcriber pure
  silence. Now detection and query capture read the *same stream* — the
  handoff is just "start paying attention."
- **Inference is pinned to one thread.** onnxruntime's thread pool busy-spins
  between inferences; at ~31 inferences/second that burned a steady 45% CPU
  while "idle." Single-threaded, the detector still runs about 20× faster
  than realtime.
- **The detection threshold is tuned from forensics, not vibes.** I replay
  captured taps of real misses/false-fires through the detector offline and
  pick the threshold from data (ambient noise produced zero false fires even
  at very sensitive settings; the limiting factor is mic distance).

On detection Nigel chirps (a fast, non-speech acknowledgment), body animation
starts filling the dead air, and the same mic stream is handed to
**Deepgram's streaming STT** for the actual question. The answer is
dispatched on a separate worker thread so the detector goes right back to
listening — you can interrupt him.

## The brain: a dispatch chain, not just an LLM

The obvious build is "wire the mic to an LLM." The problem is that a bar
conversation dies during a 20-second model response. So questions fall
through a chain of handlers, fastest first, and the first match wins:

1. **Routines** — hard-coded trigger phrases for set pieces (impressions,
   greetings, taunts). Instant, scripted, reliable — showman stuff.
2. **Drink cache** — exact-match recipes served from a local JSON index.
   Instant.
3. **Recommendation cache** — fuzzy-matched Q&A and pre-generated banter
   pools that a background job keeps topped up (used entries get popped, a
   local LLM refills the pool offline). Instant, but feels generative.
4. **Recipe database** — structured drink lookups against a local database
   (~200 ms), formatted into speakable text.
5. **Local LLM** — novel questions go to a locally-hosted model
   (5–45 seconds). While it thinks, Nigel plays stalling banter from the
   pools and moves around, so the latency reads as *personality* instead of
   *buffering*.

That last trick is the load-bearing design decision of the whole project:
pre-generated content pools + a stalling layer make a slow local model feel
alive. The expensive path is the rare path.

## The voice

Text answers become audio through a two-stage pipeline:

1. **edge-tts** with a British male neural voice (`en-GB-RyanNeural`)
   renders clean speech.
2. An **ffmpeg "shrill chain"** turns a polite newsreader into a parrot:

```
asetrate=24000*2^(4/12), aresample=24000, atempo=1/2^(4/12),  # +4 semitones, tempo-corrected
equalizer=f=3150:t=q:w=0.5:g=20,                              # +20 dB squawk resonance
equalizer=f=6000:t=q:w=1:g=12,                                # +12 dB brightness
acrusher=bits=6:mode=log:aa=1,                                # 6-bit crush = cheap-toy-speaker grit
loudnorm=I=-14:LRA=7:TP=-1.5                                  # consistent loudness
```

Pitch it up a major third, boost the resonances where a parrot screech lives,
bit-crush it so it sounds like it's coming out of a toy, and normalize so
every clip hits the same level. The bitcrusher is doing more characterization
work than it has any right to.

## Beak sync: the hard part

This is the question I get most: *how does the beak match the words?*

**Step 1 — turn audio into an envelope.** When a WAV is submitted for
playback, the API computes RMS loudness over 50 ms windows in one pass
(cached by file path + mtime, so replays are free).

**Step 2 — turn the envelope into motor events.** The envelope becomes a
list of `(time_ms, level)` events. Raw thresholding looks terrible — real
speech has 30 ms consonant gaps no physical beak can articulate — so the
event stream is smoothed with three mechanical-reality constraints:
minimum open time, minimum closed time, and a minimum *guaranteed* gap
(which will shorten a preceding open, or drop a flap outright, to ensure the
spring actually has time to shut the beak). I learned that last one
empirically: commanding 61 opens with 50 ms gaps produced only 30 physical
opens and a beak that just hung there.

**Step 3 — upload the whole timeline, then say "go."** Here's the design
that actually fixed lip sync. The first version streamed motor commands in
real time during playback, and it drifted: any command round-trip that
outlasted the gap to the next transition put the loop behind schedule, and
it *compounded* — ending in bursts of catch-up flapping. Now the host
uploads the entire timeline to the ESP32 before audio starts (`beak:clear`,
then batched `beak:add` commands into a 2048-event array — zero timing
pressure), and sends exactly **one** timing-critical message: `beak:play`.
The firmware runs the schedule off its own `millis()` clock. If a loop
iteration lands late it fast-forwards to the correct state instead of
replaying stale commands. Drift is structurally impossible.

**Step 4 — proportional drive, courtesy of the spring.** Because the beak
returns on a spring, PWM duty isn't speed — it's *position*. Motor torque
versus spring force settles at an equilibrium gape, so quiet syllables can
open the beak a little and loud ones all the way. The envelope is quantized
to a handful of amplitude levels (which also keeps event counts well inside
the firmware array), each event carries its own PWM value, and there's a
calibrated PWM floor below which this particular motor can't overcome the
spring at all. That floor is per-bird — it's the motor's deadband, measured
by walking the drive down until movement stops.

There's also a configurable lead-in offset to compensate for the host's
audio-output latency, and a bench tool that measures sync error from a
phone video of the bird talking. Yes, I calibrate the parrot with video
analysis.

## The eyes

Eyelids share motor2 with the beak (backward = lids), and a full lid cycle
is only ~150 ms with switch closures shorter than 3 ms. Host-side timing over
a jittery link can't see events that fast — so it doesn't try. The firmware
owns all lid motion as **switch-referenced primitives**: a blink runs until
the lid's own contact fires, not until a timer expires. The host's only knob
is speed. (At low PWM, counted multi-blinks are switch-exact; at full speed,
cam momentum coasts past the stop and the lids settle half-closed. Ask me how
I know.)

Beak and lids sharing one motor means arbitration: the firmware keeps
advancing the beak timeline during an eye movement but suppresses the drive,
then re-asserts the correct beak level when the eyes release the motor. The
bug where an in-speech blink froze the beak for a whole syllable was a fun
one to find.

## Idle life

A mode system (idle / awake / annoying, with auto-timeouts) runs animation
daemons that give Nigel a resting presence: body shifts every 15–45 seconds,
occasional blinks, rare double-blinks, a lingering squint now and then. The
daemons yield the motors the instant speech starts and resume after. During
speech, a separate talking-body loop adds gestures between phrases.

All of it is tunable live from a single-page web dashboard served by the
API — modes, timers, beak calibration, blink behavior, pool management —
so recalibrating the bird doesn't mean redeploying it.

## By the numbers

- ~20,000 lines of Python (FastAPI daemon, wake service, tools) + a
  ~2,000-line ESP32 firmware + a ~2,000-line single-file dashboard
- 680+ unit tests (yes, the parrot has CI-grade test coverage; motor
  hardware is faked in tests)
- 3 systemd services: the API, the wake listener, and the serial bridge
- 2 DC motors doing all of it
- Latency: instant for cached answers, ~200 ms for database lookups,
  5–45 s for novel LLM questions (hidden behind stalling banter)
- Cloud dependencies: STT and TTS only. Wake word and the LLM run locally.

## Can I build one?

The repo isn't public yet — I'm working through the cleanup to open-source
it (genericizing my bar-specific config, documenting the hardware interface
so other bird mechanisms can adapt). The plan is the software stack plus a
hardware/firmware interface contract first; a full "build the bird" guide is
its own future project. If you're the kind of person who read this far, you
are exactly who I'm cleaning it up for.
