"""Tests for beak sync: envelope→timeline conversion, and the speech gate.

The timeline replaced streaming one motor command per transition during
playback. Several of these are regression tests for real, measured bugs — see
docs/BEAK_SYNC.md.
"""

import os
import time
import wave

import pytest

from nigel_api.audio import envelope_to_transitions
from nigel_api import audio
from nigel_api import speech_state


def _write_wav(path, seconds, sr=16000):
    """A real, readable 16kHz mono int16 WAV of the given duration."""
    n_frames = int(seconds * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


def env(pattern, window_ms=50):
    """Build an envelope from a string: '#'=speaking, '.'=silent, 1 char/window.

    Timestamps mimic compute_envelope_binary (window END), since
    envelope_to_transitions indexes by position and must not depend on them.
    """
    return [((i + 1) * window_ms / 1000.0, c == "#") for i, c in enumerate(pattern)]


# ── Basic conversion ──


class TestBasicConversion:
    def test_silence_yields_no_transitions(self):
        assert envelope_to_transitions(env("........")) == []

    def test_empty_envelope_is_safe(self):
        assert envelope_to_transitions([]) == []

    def test_single_burst_gives_open_then_close(self):
        # 4 windows open = 200ms, comfortably above min_open
        tr = envelope_to_transitions(env("..####.."), min_open_ms=90,
                                     min_closed_ms=50, min_gap_ms=0)
        assert len(tr) == 2, tr
        assert tr[0] == 100        # window 2 starts at 100ms
        assert tr[1] == 300        # closes after 4 windows

    def test_transitions_are_sorted_and_strictly_increasing(self):
        tr = envelope_to_transitions(env("..##..##..##..###..#####.."))
        assert tr == sorted(tr)
        assert all(b > a for a, b in zip(tr, tr[1:])), tr

    def test_transition_count_is_even_so_beak_always_closes(self):
        # An odd count would leave the beak stuck open at the end.
        for pat in ("..####", "####", "..##..##", "#", "..#.#.#.#"):
            tr = envelope_to_transitions(env(pat), min_open_ms=50,
                                         min_closed_ms=50, min_gap_ms=0)
            assert len(tr) % 2 == 0, (pat, tr)

    def test_uses_window_start_not_end(self):
        # Regression: timestamping at the window END introduced a systematic
        # one-window (50ms) lateness across the whole timeline.
        tr = envelope_to_transitions(env(".###....."), min_open_ms=50,
                                     min_closed_ms=50, min_gap_ms=0)
        assert tr[0] == 50, f"expected window 1 to start at 50ms, got {tr[0]}"


# ── Smoothing ──


class TestSmoothing:
    def test_short_blip_is_dropped(self):
        # one 50ms window, below a 150ms min_open
        tr = envelope_to_transitions(env("...#...."), min_open_ms=150,
                                     min_closed_ms=50, min_gap_ms=0)
        assert tr == []

    def test_long_enough_open_is_kept(self):
        tr = envelope_to_transitions(env("...###.."), min_open_ms=150,
                                     min_closed_ms=50, min_gap_ms=0)
        assert len(tr) == 2

    def test_short_internal_gap_is_bridged(self):
        # '##.##' — the 1-window dip inside the word should be filled,
        # yielding ONE movement rather than two.
        tr = envelope_to_transitions(env("..##.##.."), min_open_ms=50,
                                     min_closed_ms=100, min_gap_ms=0)
        assert len(tr) == 2, f"expected one merged movement, got {tr}"

    def test_leading_gap_is_never_bridged(self):
        # Bridging a leading gap would open the beak before speech starts.
        tr = envelope_to_transitions(env(".###...."), min_open_ms=50,
                                     min_closed_ms=500, min_gap_ms=0)
        assert tr[0] >= 50, f"beak opened at {tr[0]}ms, before speech"

    def test_trailing_gap_is_never_bridged(self):
        # Bridging a trailing gap would hang the beak open after speech.
        tr = envelope_to_transitions(env("...###."), min_open_ms=50,
                                     min_closed_ms=500, min_gap_ms=0)
        assert tr[-1] <= 350, f"beak still open at {tr[-1]}ms after speech ended"


# ── min_gap: the hang-open fix ──


class TestMinGap:
    """Measured bug: commanding opens with 50ms gaps produced a 54% duty cycle
    because the spring-loaded beak cannot shut that fast, so movements merged.
    min_gap_ms guarantees closed time instead."""

    def _gaps(self, tr):
        return [tr[i + 2] - tr[i + 1] for i in range(0, len(tr) - 2, 2)]

    def test_gap_floor_is_enforced(self):
        pat = "#.#.#.#.#.#.#.#."          # 50ms opens, 50ms gaps
        tr = envelope_to_transitions(env(pat), min_open_ms=50,
                                     min_closed_ms=50, min_gap_ms=200)
        gaps = self._gaps(tr)
        assert gaps, "expected at least one gap to check"
        assert min(gaps) >= 200, f"gap floor violated: {gaps}"

    def test_disabled_by_zero(self):
        pat = "#.#.#.#."
        a = envelope_to_transitions(env(pat), min_open_ms=50, min_closed_ms=50,
                                    min_gap_ms=0)
        b = envelope_to_transitions(env(pat), min_open_ms=50, min_closed_ms=50,
                                    min_gap_ms=300)
        assert len(a) > len(b), "min_gap=0 should keep more movements"

    def test_never_trims_an_open_out_of_existence(self):
        tr = envelope_to_transitions(env("#.#.#.#.#."), min_open_ms=50,
                                     min_closed_ms=50, min_gap_ms=400)
        opens = [tr[i + 1] - tr[i] for i in range(0, len(tr) - 1, 2)]
        assert all(o > 0 for o in opens), f"zero-length open produced: {tr}"

    def test_reduces_duty_cycle(self):
        pat = "##.##.##.##.##.##."
        total = len(pat) * 50
        def duty(mg):
            tr = envelope_to_transitions(env(pat), min_open_ms=50,
                                         min_closed_ms=50, min_gap_ms=mg)
            return sum(tr[i + 1] - tr[i] for i in range(0, len(tr) - 1, 2)) / total
        assert duty(250) < duty(0), "min_gap should lower the duty cycle"


# ── Offset and capacity ──


class TestOffsetAndCapacity:
    def test_negative_offset_shifts_earlier(self):
        base = envelope_to_transitions(env("....####...."), min_gap_ms=0)
        shifted = envelope_to_transitions(env("....####...."), offset_ms=-100,
                                          min_gap_ms=0)
        assert shifted[0] == base[0] - 100

    def test_offset_never_produces_negative_times(self):
        # The firmware treats event times as unsigned ms from playback start.
        tr = envelope_to_transitions(env(".####...."), offset_ms=-5000,
                                     min_gap_ms=0)
        assert all(t >= 0 for t in tr), tr

    def test_capacity_is_respected(self):
        pat = "#." * 400                       # far more than 512 transitions
        tr = envelope_to_transitions(env(pat), min_open_ms=50, min_closed_ms=50,
                                     min_gap_ms=0, max_events=512)
        assert len(tr) <= 512


# ── Speech gate ──


class TestSpeechGate:
    def setup_method(self):
        speech_state.reset()

    def teardown_method(self):
        speech_state.reset()

    def test_not_speaking_by_default(self):
        assert not speech_state.is_speaking()

    def test_raised_inside_the_block(self):
        with speech_state.speaking():
            assert speech_state.is_speaking()
        assert not speech_state.is_speaking()

    def test_nesting_does_not_clear_early(self):
        # Regression: a bool would let an inner playback clear the flag while
        # the outer one was still talking, releasing the animation daemons.
        with speech_state.speaking():
            with speech_state.speaking():
                pass
            assert speech_state.is_speaking(), "inner exit cleared the flag"
        assert not speech_state.is_speaking()

    def test_exception_still_clears(self):
        try:
            with speech_state.speaking():
                raise RuntimeError("playback blew up")
        except RuntimeError:
            pass
        assert not speech_state.is_speaking(), "a crash left the gate stuck"

    def test_reset_recovers_a_stuck_counter(self):
        speech_state._depth = 5
        speech_state.reset()
        assert not speech_state.is_speaking()

    def test_counter_never_goes_negative(self):
        speech_state.reset()
        with speech_state.speaking():
            pass
        assert speech_state._depth == 0


# ── Proportional drive ──


from nigel_api.audio import envelope_to_levels, smooth_open_states


def rms(pattern, loud=3000.0, quiet=100.0):
    """RMS values matching an env() pattern: '#'=loud, '.'=quiet."""
    return [loud if c == "#" else quiet for c in pattern]


class TestProportionalLevels:
    def test_silence_yields_nothing(self):
        assert envelope_to_levels(env("......"), rms("......")) == []

    def test_events_are_time_level_pairs(self):
        ev = envelope_to_levels(env("..####.."), rms("..####.."),
                                min_open_ms=50, min_gap_ms=0)
        assert ev and all(isinstance(e, tuple) and len(e) == 2 for e in ev)

    def test_always_ends_closed(self):
        # A timeline ending on a driven level would leave the motor powered.
        for pat in ("..####", "####", "..##..##..", "#"):
            ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                    min_gap_ms=0)
            if ev:
                assert ev[-1][1] == 0, (pat, ev)

    def test_levels_respect_the_pwm_floor(self):
        # Below the deadband the motor doesn't move at all, so no open event
        # may be emitted under pwm_min.
        pat = "..####..##.."
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                min_gap_ms=0, pwm_min=140, pwm_max=255)
        for _, p in ev:
            assert p == 0 or 140 <= p <= 255, ev

    def test_never_exceeds_pwm_max(self):
        pat = "..######.."
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                min_gap_ms=0, pwm_min=100, pwm_max=200)
        assert all(p <= 200 for _, p in ev), ev

    def test_louder_audio_gives_a_higher_level(self):
        # Same open window, different magnitudes -> quiet must not exceed loud.
        pat = "..####.."
        soft = envelope_to_levels(env(pat), [100, 100, 400, 400, 400, 400, 100, 100],
                                  min_open_ms=50, min_gap_ms=0, levels=4)
        loud = envelope_to_levels(env(pat), [100, 100, 4000, 4000, 4000, 4000, 100, 100],
                                  min_open_ms=50, min_gap_ms=0, levels=4)
        # Both scale to their own utterance, so compare against a mixed clip
        mixed_rms = [100, 100, 400, 400, 4000, 4000, 100, 100]
        mixed = envelope_to_levels(env(pat), mixed_rms, min_open_ms=50,
                                   min_gap_ms=0, levels=4)
        opens = [p for _, p in mixed if p > 0]
        assert opens == sorted(opens), f"level should rise with amplitude: {mixed}"

    def test_single_level_collapses_to_full_gape(self):
        pat = "..####.."
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                min_gap_ms=0, levels=1, pwm_max=255)
        assert {p for _, p in ev if p} == {255}

    def test_times_are_ascending(self):
        pat = "..##..####..##..###.."
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50, min_gap_ms=0)
        ts = [t for t, _ in ev]
        assert ts == sorted(ts), ev

    def test_no_negative_times_with_offset(self):
        pat = ".####...."
        ev = envelope_to_levels(env(pat), rms(pat), offset_ms=-5000,
                                min_open_ms=50, min_gap_ms=0)
        assert all(t >= 0 for t, _ in ev), ev

    def test_capacity_truncation_still_ends_closed(self):
        pat = "#." * 400
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                min_closed_ms=50, min_gap_ms=0, max_events=64)
        assert len(ev) <= 64
        assert ev[-1][1] == 0, "truncation must not leave the motor driven"

    def test_quantising_keeps_events_well_under_capacity(self):
        # The reason for levels rather than a value per window: a 22s utterance
        # at 50ms would be ~440 events against a 512 array.
        pat = ("#" * 6 + "." * 3) * 50          # 450 windows = 22.5s
        ev = envelope_to_levels(env(pat), rms(pat), min_open_ms=50,
                                min_closed_ms=50, min_gap_ms=150, levels=4)
        assert len(ev) < 300, f"{len(ev)} events — too close to the 512 limit"

    def test_shares_when_with_binary_mode(self):
        # Both modes must agree on WHEN the beak is open; they differ only in
        # how far. Guards against the two drifting apart.
        pat = "..###..#..#####...##.."
        kw = dict(min_open_ms=90, min_closed_ms=70, min_gap_ms=150)
        tr = envelope_to_transitions(env(pat), **kw)
        ev = envelope_to_levels(env(pat), rms(pat), **kw)
        opens_binary = tr[0::2]
        opens_prop = [t for t, p in ev if p > 0]
        assert opens_binary == opens_prop, f"binary {opens_binary} vs prop {opens_prop}"


class TestSmoothingHelperIsShared:
    def test_returns_per_window_booleans(self):
        st = smooth_open_states([False, True, True, False], window_ms=50,
                                min_open_ms=50, min_closed_ms=50, min_gap_ms=0)
        assert st == [False, True, True, False]

    def test_empty_input(self):
        assert smooth_open_states([]) == []


# ── Capacity overflow: the "beak stopped 2/3 through" bug ──


from nigel_api.audio import _fit_to_capacity, BEAK_CAPACITY


class TestCapacityFitting:
    """Regression: a 133s script needed 727 events against a 512 capacity, so
    the beak went still at ~70% while the body kept moving. Truncating is the
    worst response; coarsening keeps him animated throughout."""

    def _build_factory(self, pattern):
        """A build() whose event count falls as the smoothing coarsens."""
        def build(mo, mc, mg, cap):
            return envelope_to_transitions(env(pattern), min_open_ms=mo,
                                           min_closed_ms=mc, min_gap_ms=mg,
                                           max_events=cap)
        return build

    def test_capacity_matches_the_firmware(self):
        # BEAK_MAX_EVENTS in nigel_esp32_production.ino must agree, or the host
        # happily builds a timeline the ESP32 silently drops the tail of.
        import re, pathlib
        ino = pathlib.Path("nigel_firmware/nigel_esp32_production/"
                           "nigel_esp32_production.ino").read_text()
        m = re.search(r"#define BEAK_MAX_EVENTS\s+(\d+)", ino)
        assert m, "BEAK_MAX_EVENTS not found in the firmware"
        assert int(m.group(1)) == BEAK_CAPACITY, (
            f"firmware says {m.group(1)}, audio.py says {BEAK_CAPACITY}")

    def test_capacity_is_big_enough_for_the_long_demo(self):
        # The actual file that failed. Guards against regressing the capacity.
        import os
        f = "demo/demo_full.wav"
        if not os.path.exists(f):
            return
        from nigel_api.audio import compute_envelope, envelope_to_levels
        envelope, dur, rms = compute_envelope(f, pct=70)
        ev = envelope_to_levels(envelope, rms, min_open_ms=70, min_closed_ms=50,
                                min_gap_ms=150, levels=4, pwm_min=155,
                                pwm_max=255, max_events=10**9)
        assert len(ev) <= BEAK_CAPACITY, (
            f"{f} ({dur:.0f}s) needs {len(ev)} events, capacity {BEAK_CAPACITY}")

    def test_under_capacity_is_returned_unchanged(self):
        build = self._build_factory("..####..##..###..")
        got = _fit_to_capacity(build, 70, 50, 150, capacity=1000)
        expected = build(70, 50, 150, 10**9)
        assert got == expected, "a fitting timeline must not be altered"

    def test_over_capacity_coarsens_instead_of_truncating(self):
        pat = "#." * 300                      # many tiny movements
        build = self._build_factory(pat)
        full = build(50, 50, 0, 10**9)
        got = _fit_to_capacity(build, 50, 50, 50, capacity=100)
        assert len(got) <= 100
        # The give-away for truncation is the timeline ending early; coarsening
        # keeps events spread across the whole utterance.
        assert got[-1] > full[-1] * 0.7, (
            f"timeline ends at {got[-1]}ms but audio runs to {full[-1]}ms — "
            "looks truncated rather than coarsened")

    def test_coarsened_result_still_ends_closed(self):
        # "#."*N alternates 1-window opens and closes, which the first 1.5x
        # coarsening pass drops entirely as blips (open/closed runs shorter
        # than the scaled min_open/min_closed_ms) — collapsing to ~0 events
        # before capacity ever matters, so the assertion below would pass
        # vacuously even on broken truncation code. 20-window runs survive
        # every coarsening scale up to 8x, so this genuinely exercises
        # truncation at the given capacity.
        pat = ("#" * 20 + "." * 20) * 300
        build = self._build_factory(pat)
        got = _fit_to_capacity(build, 50, 50, 50, capacity=100)
        assert len(got) % 2 == 0, "odd count would leave the beak open"

    def test_pathological_input_still_returns_within_capacity(self):
        # Even when coarsening can't get under the cap, never exceed it.
        # See test_coarsened_result_still_ends_closed for why the pattern
        # needs 20-window runs rather than 1-window toggles: a pattern that
        # coarsens away to near-zero events never reaches real truncation,
        # so "never exceed 20" would hold trivially either way.
        pat = ("#" * 20 + "." * 20) * 300
        build = self._build_factory(pat)
        got = _fit_to_capacity(build, 50, 50, 50, capacity=20)
        assert len(got) <= 20


# ── Odd truncation: the "beak stuck open" bug (audit 8c) ──


class TestOddTruncation:
    """Transitions alternate open/close starting from closed. Slicing to an
    odd max_events cuts off right after an opening transition with no
    matching close, which would leave the beak commanded OPEN forever."""

    def test_truncated_result_is_always_even(self):
        pat = "#." * 60          # toggles every window -> plenty of transitions
        full = envelope_to_transitions(env(pat), min_open_ms=50,
                                       min_closed_ms=50, min_gap_ms=0)
        assert len(full) > 10, "need enough transitions to slice through a pair"

        for cap in range(3, 12):
            tr = envelope_to_transitions(env(pat), min_open_ms=50,
                                         min_closed_ms=50, min_gap_ms=0,
                                         max_events=cap)
            assert len(tr) % 2 == 0, (cap, tr)
            assert len(tr) <= cap

    def test_odd_cap_drops_the_dangling_open_not_a_closed_pair(self):
        pat = "#." * 60
        full = envelope_to_transitions(env(pat), min_open_ms=50,
                                       min_closed_ms=50, min_gap_ms=0)
        tr = envelope_to_transitions(env(pat), min_open_ms=50, min_closed_ms=50,
                                     min_gap_ms=0, max_events=7)
        assert tr == full[:6], tr

    def test_fit_to_capacity_last_resort_never_leaves_the_beak_open(self):
        # _fit_to_capacity's final fallback truncates to `capacity` directly
        # (the last-resort branch in nigel_api/audio.py _fit_to_capacity)
        # rather than going through the normal max_events default — same
        # truncation path, same obligation to end closed.
        #
        # "#."*2000 (1-window opens/closes) is the WRONG pattern here: the
        # very first 1.5x coarsening pass drops those as blips and collapses
        # to ~2 events, so the last-resort branch this test claims to cover
        # is never actually reached — it passes on pre-fix code too. 20-window
        # runs survive every coarsening scale, so capacity=21 genuinely drives
        # this into the hard-truncate fallback (verified: 20 events, even,
        # post-fix; 21, odd, pre-fix).
        pat = ("#" * 20 + "." * 20) * 300

        def build(mo, mc, mg, cap):
            return envelope_to_transitions(env(pat), min_open_ms=mo,
                                           min_closed_ms=mc, min_gap_ms=mg,
                                           max_events=cap)

        got = _fit_to_capacity(build, 50, 50, 50, capacity=21)  # odd capacity
        assert len(got) % 2 == 0, got


# ── wav_duration helper (audit 8g) ──


class TestWavDuration:
    def test_matches_frame_count_over_rate(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=1.5, sr=8000)
        assert audio.wav_duration(str(wav_path)) == pytest.approx(1.5, abs=0.01)

    def test_matches_compute_envelope_duration(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.77, sr=16000)
        _, dur, _ = audio.compute_envelope(str(wav_path))
        assert audio.wav_duration(str(wav_path)) == pytest.approx(dur, abs=0.06)


# ── Envelope cache (audit 8f) ──


class TestEnvelopeCache:
    def setup_method(self):
        audio._envelope_cache.clear()

    def test_second_call_is_a_cache_hit(self, tmp_path, monkeypatch):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)

        calls = {"n": 0}
        real_open = audio.wave.open

        def counting_open(*a, **kw):
            calls["n"] += 1
            return real_open(*a, **kw)

        monkeypatch.setattr(audio.wave, "open", counting_open)

        first = audio.compute_envelope(str(wav_path))
        second = audio.compute_envelope(str(wav_path))

        assert calls["n"] == 1, "the second call should have hit the cache"
        assert second == first

    def test_different_threshold_pct_is_a_cache_miss(self, tmp_path, monkeypatch):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)

        calls = {"n": 0}
        real_open = audio.wave.open

        def counting_open(*a, **kw):
            calls["n"] += 1
            return real_open(*a, **kw)

        monkeypatch.setattr(audio.wave, "open", counting_open)

        audio.compute_envelope(str(wav_path), pct=75)
        audio.compute_envelope(str(wav_path), pct=70)

        assert calls["n"] == 2, "a different threshold_pct must not hit the cache"

    def test_mtime_change_invalidates_cache(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.3)
        first = audio.compute_envelope(str(wav_path))

        _write_wav(wav_path, seconds=0.6)
        now_ns = time.time_ns()
        os.utime(wav_path, ns=(now_ns + 10**9, now_ns + 10**9))

        second = audio.compute_envelope(str(wav_path))
        assert second[1] != first[1], (
            "rewritten file's duration must not come back stale")

    def test_cache_is_transparent_returned_lists_are_independent(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.2)

        first_env, _, first_rms = audio.compute_envelope(str(wav_path))
        first_env.append(("mutated", True))
        first_rms.append(999999)

        second_env, _, second_rms = audio.compute_envelope(str(wav_path))
        assert ("mutated", True) not in second_env
        assert 999999 not in second_rms

    def test_cache_evicts_oldest_beyond_max_entries(self, tmp_path):
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.1)

        # 10 distinct cache keys against a capacity of 8.
        for pct in range(60, 70):
            audio.compute_envelope(str(wav_path), pct=pct)

        assert len(audio._envelope_cache) == audio._ENVELOPE_CACHE_MAX
        remaining_pcts = {key[2] for key in audio._envelope_cache}
        assert 60 not in remaining_pcts, "oldest entry should have been evicted"
        assert 61 not in remaining_pcts, "second-oldest should have been evicted"
        assert 69 in remaining_pcts, "most recent entry must survive"

    def test_hit_refreshes_recency_lru_not_fifo(self, tmp_path):
        """A cache hit must move the entry to MRU before eviction decides.

        Regression for: the cache used move-nothing FIFO eviction, so a hot
        entry (e.g. demo_full.wav, replayed constantly) got evicted by a run
        of fresh one-shot entries even though it kept being hit in between.

        Discriminating construction: fill the cache to exactly capacity
        (pct=60 oldest .. pct=67 newest), hit the oldest entry A (pct=60)
        once to make it most-recently-used, THEN insert one more distinct
        entry to trigger eviction. A must survive; pct=61 -- the entry that
        is now truly least-recently-used, having never been re-hit -- must
        be the one evicted.

        An earlier version of this test re-hit A after every single insert,
        including the one that pushed the cache over capacity -- so on a
        FIFO cache, A got evicted and then immediately recomputed and
        reinserted by that same re-hit, making the assertions pass whether
        or not move_to_end was called. Verified by commenting out the
        move_to_end() call in compute_envelope(): the old construction still
        passed, this one fails (AssertionError: just-hit entry A must
        survive eviction).
        """
        wav_path = tmp_path / "clip.wav"
        _write_wav(wav_path, seconds=0.1)

        # Fill to capacity: pct=60 (oldest) .. pct=67 (newest).
        for pct in range(60, 68):
            audio.compute_envelope(str(wav_path), pct=pct)
        assert len(audio._envelope_cache) == audio._ENVELOPE_CACHE_MAX

        # Hit A (currently the oldest) to make it most-recently-used.
        audio.compute_envelope(str(wav_path), pct=60)

        # Insert one new, distinct entry -- triggers eviction of whichever
        # key is now least-recently-used.
        audio.compute_envelope(str(wav_path), pct=68)

        remaining_pcts = {key[2] for key in audio._envelope_cache}
        assert 60 in remaining_pcts, "just-hit entry A must survive eviction"
        assert 61 not in remaining_pcts, (
            "true least-recently-used entry (never re-hit) should be "
            "evicted, not A"
        )
