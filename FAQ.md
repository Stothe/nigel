# FAQ — the questions people actually ask

*Collected from video comments, bar patrons, and the occasionally alarmed
houseguest.*

### Is it responding in real time?

Depends on the question. Drink recipes and anything he's answered before are
**instant** — they come from local caches, not a model. Structured recipe
lookups take ~200 ms. Only genuinely novel questions hit the local LLM,
which takes 5–45 seconds — and that's when Nigel starts stalling: muttering,
shifting around, insulting your patience. The stall *is* the loading bar.
See the dispatch chain in [HOW-IT-WORKS.md](HOW-IT-WORKS.md).

### What's the AI stack?

- **Wake word:** sherpa-onnx keyword spotting, running locally. Free,
  no API key.
- **Speech-to-text:** Deepgram (cloud, streaming).
- **The brain:** mostly *not* AI — hard-coded routines and curated caches
  answer first. A locally-hosted LLM only catches what falls through.
- **Text-to-speech:** edge-tts, then an ffmpeg effects chain that turns a
  polite British newsreader into a parrot.

### Is it listening to everything I say?

The always-on part is the local wake-word detector — audio stays on the
machine until "hey Nigel" fires. Only after that does the question audio
stream to Deepgram for transcription. There's no cloud assistant platform
underneath; the pipeline is scripts on a thin client you can read in this
repo.

### What's the bird?

A Hasbro **Squawkers McCaw** — the animatronic parrot from the FurReal
line. The original mechanics (two DC motors, cam stacks, position switches)
are all still doing the work; the original electronics are replaced by an
ESP32 and a motor driver. Wiring in [docs/HARDWARE.md](docs/HARDWARE.md),
reverse-engineering notes in `docs/electronics/`.

### How does the beak stay in sync with the voice?

The host computes a loudness envelope from the audio, converts it into a
timeline of beak events, uploads the *whole timeline* to the ESP32 before
playback starts, then sends one "go" message. The ESP32 runs the schedule
on its own clock, so network/serial jitter can't cause drift. The beak's
return spring turns motor PWM into position control, so loud syllables open
wider than quiet ones. Full design in [docs/BEAK_SYNC.md](docs/BEAK_SYNC.md)
— including why the obvious streaming approach failed.

### Was this expensive?

The electronics are commodity: an ESP32 dev board and a TB6612 motor driver
are a few dollars each, and used Squawkers McCaws float around online. The
real costs are a small always-on Linux box, Deepgram's per-minute STT
pricing (pennies at house-party volume), and an unreasonable number of
evenings.

### Why not just wire up Alexa?

Because Alexa won't run a beak. The point was a *character* — one that
answers instantly from its own knowledge, has opinions baked in, keeps
working when the internet doesn't, and physically performs every answer.
Half the engineering here (dispatch tiers, stalling banter, motor
choreography) exists specifically to make it feel like a creature instead
of a speaker with feathers.

### Can I change the voice / name / personality?

In this snapshot: the TTS voice is one line in `bin/nigel-voice`, the
personality lives in prompts and pool config (`bin/pool_config.json`), and
the drink knowledge is local cache files. The wake word is the hard one —
"hey Nigel" is baked into the trained keyword model, so a new name means a
new model. Making all of this cleanly swappable is the genericization work
in progress.

### Can I build one from this repo?

You can read everything — code, firmware, wiring, calibration docs — and
plenty is directly reusable. What you can't do yet is `git clone && make
bird`: paths and config assume my machines. That's the current project.
Star/watch the repo if you want the buildable version; open an issue if
you're attempting a build and hit a wall — those reports directly shape
what gets genericized first.

### Why is there so much test coverage for a toy parrot?

684 tests, because the failure mode of "hobby project" is that it breaks
mid-party and you debug it with an audience. Motors are faked in tests, so
the suite runs anywhere. The parrot is a production system; it just doesn't
know it.
