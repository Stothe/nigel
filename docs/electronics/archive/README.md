# Archived hardware beak-sync approaches

These documents describe **abandoned** approaches to beak/audio synchronization.
They're kept because both got substantially working and the notes are hard-won —
but neither is the current design.

**Current design:** beak sync is done in software, with the ESP32 running an
uploaded transition timeline off its own clock. See `nigel_api/audio.py`
(`envelope_to_transitions`, `upload_beak_timeline`, `play_wav`) and the
`beak:*` commands in `nigel_firmware/nigel_esp32_production/`.

## Why these were abandoned

Both existed to work around the same problem: the old code sent one motor
command per envelope transition *during* playback, each waiting for a TCP
round trip, so timing drifted and compounded over long utterances. The
assumption was that hardware had to derive beak motion from the audio signal
itself to stay in sync.

That assumption was wrong. The real fix was to stop streaming timing-critical
commands: upload the whole schedule ahead of time and send one "start now"
message. No extra hardware needed.

| Document | Approach | Status when abandoned |
|---|---|---|
| `NIGEL_ENVELOPE_REVIEW.md` | Analog LM358 envelope follower → ESP32 ADC | Design reviewed and corrected (3 real bugs found in the original schematic) |
| `ENVELOPE_BUILD_WALKTHROUGH.md` | Beginner build guide for the above | **Stages 1–4 verified working** — clean 0.90 V envelope tracking audio, calibration T ≈ 0.64 V. Stalled on Stage 5 (gain stage reading unity instead of 2×, suspected open resistor between pin 6 and ground) |
| `envelope-breadboard-diagram.html` | Visual wiring reference for the above | Current as of the main-board layout, rows 25+ |
| `RELAY_WIRING.md` | SPDT relay to share the head motor between the Squawker Talker and the ESP32 | Control path verified working — module is ACTIVE-HIGH, terminals 1=NC, 2=COM, 3=NO. Motor leads never wired |

## If you come back to these

The walkthrough has a "⏸ RESUME HERE" section at the top with the exact
pass/fail state of every stage and the next measurement to take. The relay doc
records the module's verified polarity and terminal map, plus two
test-procedure traps that cost hours (bare screw terminals read open; the
firmware's own 30-second safety timeout auto-released the relay faster than
probes could be repositioned).

Note that the relay firmware (`relay:*` commands, GPIO27) and the analog
envelope firmware (`env`/`beak:on` ADC commands, GPIO32) were **removed** from
the sketch when the timeline design landed. Recover them from git history if
either approach is revived.

`GRAB_BAG_IDENTIFICATION_GUIDE.md` stays in the parent directory — it's a
general-purpose parts-identification reference, not tied to either approach.
