"""Audio playback with beak envelope synchronization."""
import asyncio
import collections
import contextlib
import json
import random
import logging
import math
import os
import shutil
import struct
import subprocess
import sys
import typing
import wave


from .config import NigelConfig, read_nigel_conf
from .eye_schedule import plan_blink_schedule
from .speech_state import speaking, is_speaking as _speech_is_speaking


logger = logging.getLogger(__name__)


WINDOW_MS = 50
# Mirrors NigelConfig.beak_threshold_pct's default (config.py) rather than a
# second hardcoded 75 — this module's direct callers (tests, demo tooling)
# use it without going through nigel.conf, so it still needs its own default,
# but it shouldn't be able to drift from the config one silently.
THRESHOLD_PCT = NigelConfig.model_fields["beak_threshold_pct"].default

# Audio player: 'paplay' (Linux/PulseAudio) or 'afplay' (macOS).
# Set NIGEL_AUDIO_PLAYER env var to override, or it auto-detects.
def _detect_audio_player() -> str:
    override = os.environ.get("NIGEL_AUDIO_PLAYER")
    if override:
        return override
    return "afplay" if sys.platform == "darwin" else "paplay"

AUDIO_PLAYER = _detect_audio_player()


# Optional audio device routing on macOS via SwitchAudioSource.
# When NIGEL_AUDIO_DEVICE is set AND we're on macOS, audio output is
# switched to that device before playback and restored afterward. This
# lets the dev API play through connected Bluetooth headphones without
# requiring a manual System Settings change.
#
# Set NIGEL_AUDIO_DEVICE="MacBook Pro Speakers" or "AirPods Pro" etc.
# Requires: brew install switchaudio-osx
NIGEL_AUDIO_DEVICE = os.environ.get("NIGEL_AUDIO_DEVICE", "").strip()
# Audio playback volume (0.0-1.0), from nigel.conf's audio_volume field (set
# via the WebUI slider, hot-reloaded each call — see _play_wav_inner's cfg).
#
# This ONLY takes effect on the beak-sync-disabled path (NIGEL_BEAK_SYNC=0)
# on macOS, where afplay is spawned with "-v <audio_volume>". The default
# beak-sync-ON path doesn't pass a -v flag at all, and neither does paplay
# on Linux (paplay's -v means --verbose, not volume) — so the WebUI slider
# is currently a no-op in normal (beak-sync-ON) operation.

# Milliseconds between spawning the audio player and sound actually reaching
# the speaker (process spawn + PulseAudio connect + buffer fill). The beak
# timeline is started this much later so t=0 lines up with real audio onset.
# Calibrate per machine: if the beak runs early, raise it; if late, lower it.
# Combined with the per-call beak_offset, so either can bias the result.
BEAK_LEAD_MS = int(os.environ.get("NIGEL_BEAK_LEAD_MS", "0"))

# Beak motion smoothing now lives in nigel.conf so it's tunable from the WebUI.
# These env vars remain as launch-time overrides when set.
_ENV_MIN_OPEN = os.environ.get("NIGEL_BEAK_MIN_OPEN_MS")
_ENV_MIN_CLOSED = os.environ.get("NIGEL_BEAK_MIN_CLOSED_MS")
_ENV_MIN_GAP = os.environ.get("NIGEL_BEAK_MIN_GAP_MS")


# Must match BEAK_MAX_EVENTS in the firmware. If the host builds more events
# than the ESP32 can hold, the surplus is dropped and the beak goes STILL for
# the remainder of the utterance — measured as failing at ~70% through a 133s
# script when this was 512.
BEAK_CAPACITY = 2048


def _fit_to_capacity(build, min_open_ms, min_closed_ms, min_gap_ms,
                     capacity: int = BEAK_CAPACITY):
    """Build a beak timeline that fits the firmware's event array.

    ``build(min_open, min_closed, min_gap, max_events)`` returns a timeline.

    Truncating an over-long timeline stops the beak dead partway through, which
    is exactly the failure this exists to prevent: a 133s script needed 727
    events against a 512 capacity and went still at ~70%, while the body kept
    moving. Coarsening the smoothing instead keeps Nigel animated for the whole
    utterance, with fewer and longer movements.
    """
    events = build(min_open_ms, min_closed_ms, min_gap_ms, 10 ** 9)
    if len(events) <= capacity:
        return events

    wanted = len(events)
    for scale in (1.5, 2.0, 3.0, 4.0, 6.0, 8.0):
        ev = build(int(min_open_ms * scale), int(min_closed_ms * scale),
                   int(min_gap_ms * scale), 10 ** 9)
        if len(ev) <= capacity:
            logger.warning(
                "beak timeline wanted %d events but capacity is %d — coarsened "
                "smoothing %.1fx to fit (%d events). Movement will be less "
                "detailed than configured.", wanted, capacity, scale, len(ev))
            return ev

    logger.error(
        "beak timeline still %d events after 8x coarsening (capacity %d). "
        "Truncating — THE BEAK WILL STOP EARLY. Raise BEAK_MAX_EVENTS in the "
        "firmware and BEAK_CAPACITY here, or split the audio.", len(ev), capacity)
    return build(int(min_open_ms * 8), int(min_closed_ms * 8),
                 int(min_gap_ms * 8), capacity)


def _smoothing(cfg):
    """Resolve beak smoothing values: env override wins, else nigel.conf."""
    mo = int(_ENV_MIN_OPEN) if _ENV_MIN_OPEN else cfg.beak_min_open_ms
    mc = int(_ENV_MIN_CLOSED) if _ENV_MIN_CLOSED else cfg.beak_min_closed_ms
    mg = int(_ENV_MIN_GAP) if _ENV_MIN_GAP else cfg.beak_min_gap_ms
    return mo, mc, mg

# SwitchAudioSource installs to /opt/homebrew/bin/ on Apple Silicon and
# /usr/local/bin/ on Intel Macs. Search both so either works.
_SWITCH_AUDIO_CANDIDATES = (
    "/opt/homebrew/bin/SwitchAudioSource",
    "/usr/local/bin/SwitchAudioSource",
)


def _find_switch_audio_bin() -> typing.Optional[str]:
    for path in _SWITCH_AUDIO_CANDIDATES:
        if os.path.exists(path):
            return path
    # Fallback: rely on PATH (works if user has shellenv-managed brew)
    return shutil.which("SwitchAudioSource")


@contextlib.contextmanager
def _audio_device_routing():
    """Switch macOS audio output to NIGEL_AUDIO_DEVICE for the duration of the block.

    No-op when NIGEL_AUDIO_DEVICE is unset, when not on macOS, or when
    SwitchAudioSource isn't installed. Logs and silently continues if the
    switch fails — audio still plays, just on the current default device.
    """
    if not NIGEL_AUDIO_DEVICE or sys.platform != "darwin":
        yield
        return
    switch_bin = _find_switch_audio_bin()
    if not switch_bin:
        logger.warning(
            "NIGEL_AUDIO_DEVICE=%r set but SwitchAudioSource not found. "
            "Install with: brew install switchaudio-osx. Audio plays on current default.",
            NIGEL_AUDIO_DEVICE,
        )
        yield
        return

    prior_device = None
    try:
        prior_proc = subprocess.run(
            [switch_bin, "-c"], capture_output=True, text=True, timeout=2,
        )
        prior_device = prior_proc.stdout.strip()
    except Exception:
        prior_device = None

    try:
        subprocess.run(
            [switch_bin, "-s", NIGEL_AUDIO_DEVICE, "-t", "output"],
            capture_output=True, timeout=2, check=False,
        )
    except Exception as e:
        logger.warning("Failed to switch audio to %r: %s", NIGEL_AUDIO_DEVICE, e)

    try:
        yield
    finally:
        if prior_device:
            try:
                subprocess.run(
                    [switch_bin, "-s", prior_device, "-t", "output"],
                    capture_output=True, timeout=2, check=False,
                )
            except Exception:
                pass


# Beak sync is ON by default on every platform.
#
# It used to be Dell-only, on the assumption that a Squawker Talker would own
# beak motion on the Mac bench. That approach is abandoned (see
# docs/electronics/archive/), and the ESP32 beak timeline has to actually run
# on the dev bench or it can't be tested there at all.
#
# Set NIGEL_BEAK_SYNC=0 to opt out — useful for audio-only checks, or when no
# ESP32 is reachable and you'd rather skip the failed-command logging.
def _beak_sync_enabled() -> bool:
    override = os.environ.get("NIGEL_BEAK_SYNC", "").strip()
    if override == "1":
        return True
    if override == "0":
        return False
    return True


def wav_duration(path: str) -> float:
    """Duration of a WAV file in seconds."""
    with wave.open(path, "rb") as wf:
        return wf.getnframes() / wf.getframerate()


# Envelope computation is a full per-sample pass over the file (see below) —
# for the 11MB demo_full.wav that's real time on every replay, and pool
# routines and demos replay the same handful of files constantly. Keyed on
# mtime_ns so an edited file (re-recorded clip, re-run generator) invalidates
# itself rather than serving stale RMS data forever.
_ENVELOPE_CACHE_MAX = 8
_envelope_cache: "collections.OrderedDict[tuple, tuple]" = collections.OrderedDict()


# The in-memory LRU above dies with the process and holds only 8 entries, so
# pre-rendered cache audio (drink recipes, pool banter) paid the full
# per-sample pass again on the first play after every API restart or LRU
# eviction — 1-2s of extra dead air on what should be an instant cache hit.
# Sidecars fix that: the envelope is written to <wav>.env.json when first
# computed (typically by the cache pre-renderer, off the critical path) and
# loaded from disk ever after. Writes are restricted to wavs under this root
# so one-shot /tmp renders don't leak sidecar files past their cleanup traps;
# reads are attempted for any path (a stat miss is cheap). Env override
# exists for tests and the pre-renderer, which run against scratch dirs.
def _envelope_persist_root() -> str:
    return os.path.expanduser(
        os.environ.get("NIGEL_ENVELOPE_PERSIST_ROOT", "~/.nigel_cache"))


def _envelope_sidecar_path(wav_path: str) -> str:
    return wav_path + ".env.json"


def _load_envelope_sidecar(wav_path: str, mtime_ns: int, pct: int,
                           window_ms: int):
    """Return (envelope, duration, rms_values) from the sidecar, or None.

    Stale-by-construction guards: the stored mtime_ns must match the wav's
    current one (a re-rendered file invalidates its sidecar exactly like it
    invalidates the in-memory key), and the envelope parameters must match
    (a nigel.conf threshold change must recompute, not serve stale booleans).
    """
    try:
        with open(_envelope_sidecar_path(wav_path)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if (data.get("v") != 1 or data.get("mtime_ns") != mtime_ns
            or data.get("pct") != pct or data.get("window_ms") != window_ms):
        return None
    try:
        envelope = [(float(ts), bool(state)) for ts, state in data["envelope"]]
        duration = float(data["duration"])
        rms_values = [float(r) for r in data["rms_values"]]
    except (KeyError, TypeError, ValueError):
        return None
    return (envelope, duration, rms_values)


def _save_envelope_sidecar(wav_path: str, mtime_ns: int, pct: int,
                           window_ms: int, result) -> None:
    """Best-effort atomic sidecar write; only for wavs under the persist root."""
    root = os.path.abspath(_envelope_persist_root())
    if not os.path.abspath(wav_path).startswith(root + os.sep):
        return
    envelope, duration, rms_values = result
    sidecar = _envelope_sidecar_path(wav_path)
    tmp = sidecar + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({
                "v": 1,
                "mtime_ns": mtime_ns,
                "pct": pct,
                "window_ms": window_ms,
                "duration": duration,
                "envelope": [[ts, s] for ts, s in envelope],
                "rms_values": rms_values,
            }, f)
        # replace, not rename-onto-maybe-missing: a concurrent writer racing
        # us produces identical content, so last-write-wins is safe.
        os.replace(tmp, sidecar)
    except OSError as e:
        logger.debug("envelope sidecar write skipped for %s: %s", wav_path, e)
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def compute_envelope(wav_path: str, window_ms: int = WINDOW_MS,
                    pct: int = THRESHOLD_PCT):
    """Read a WAV once and return both the binary envelope and the magnitudes.

    Binary drive only needs the booleans; proportional drive also needs the RMS
    values, and decoding the file twice to get them would be wasteful.

    Cached by (path, mtime_ns, threshold_pct, window_ms), last 8 entries, so a
    hit skips this whole function body and returns exactly what an uncached
    call would. See _envelope_cache above.

    Returns:
        (envelope, duration, rms_values) — envelope is [(timestamp, bool)],
        rms_values is the per-window magnitude in the same order.
    """
    try:
        mtime_ns = os.stat(wav_path).st_mtime_ns
    except OSError:
        mtime_ns = None

    cache_key = (wav_path, mtime_ns, pct, window_ms)
    if mtime_ns is not None:
        cached = _envelope_cache.get(cache_key)
        if cached is not None:
            # This must be an LRU, not a FIFO: without move_to_end on a hit,
            # a run of fresh one-shot TTS wavs evicts the hot demo_full.wav
            # entry purely by insertion order, even though it's replayed
            # constantly — and recomputing it stalls the event loop for
            # seconds.
            _envelope_cache.move_to_end(cache_key)
            envelope, duration, rms_values = cached
            return list(envelope), duration, list(rms_values)
        # Memory miss — try the disk sidecar before the per-sample pass, and
        # promote a hit into the LRU so replays skip even the file read.
        loaded = _load_envelope_sidecar(wav_path, mtime_ns, pct, window_ms)
        if loaded is not None:
            _envelope_cache[cache_key] = loaded
            if len(_envelope_cache) > _ENVELOPE_CACHE_MAX:
                _envelope_cache.popitem(last=False)
            envelope, duration, rms_values = loaded
            return list(envelope), duration, list(rms_values)

    with wave.open(wav_path, "rb") as wf:
        rate = wf.getframerate()
        sw = wf.getsampwidth()
        ch = wf.getnchannels()
        window_frames = max(1, int(rate * window_ms / 1000))

        rms_values = []
        timestamps = []

        while True:
            frames = wf.readframes(window_frames)
            if not frames:
                break
            # Downmix stereo to mono for RMS
            if ch == 2 and sw == 2:
                raw = bytearray()
                for i in range(0, len(frames), 4):
                    raw.extend(frames[i : i + 2])
                frames = bytes(raw)
            elif ch == 2 and sw == 1:
                raw = bytearray()
                for i in range(0, len(frames), 2):
                    raw.append(frames[i])
                frames = bytes(raw)

            if sw == 2:
                fmt = "<" + "h" * (len(frames) // 2)
                samples = struct.unpack(fmt, frames)
            else:
                samples = [s - 128 for s in frames]
            if not samples:
                continue
            sq = sum(s * s for s in samples)
            rms = math.sqrt(sq / len(samples))
            rms_values.append(rms)
            timestamps.append(wf.tell() / rate)

    if not rms_values:
        result = ([], 0, [])
    else:
        sorted_rms = sorted(rms_values)
        idx = int(len(sorted_rms) * pct / 100)
        idx = min(idx, len(sorted_rms) - 1)
        threshold = sorted_rms[idx]
        if threshold < 1:
            threshold = 1

        envelope = [(ts, rms >= threshold) for ts, rms in zip(timestamps, rms_values)]
        duration = timestamps[-1] if timestamps else 0
        result = (envelope, duration, list(rms_values))

    if mtime_ns is not None:
        _envelope_cache[cache_key] = result
        if len(_envelope_cache) > _ENVELOPE_CACHE_MAX:
            _envelope_cache.popitem(last=False)
        _save_envelope_sidecar(wav_path, mtime_ns, pct, window_ms, result)

    # Return copies, not the cached lists themselves — a caller mutating its
    # envelope/rms_values must not corrupt what the next cache hit serves.
    envelope, duration, rms_values = result
    return list(envelope), duration, list(rms_values)


def smooth_open_states(states, window_ms: int = WINDOW_MS,
                       min_open_ms: int = 90, min_closed_ms: int = 70,
                       min_gap_ms: int = 0):
    """Decide WHEN the beak is open, as a per-window boolean list.

    Shared by both drive modes: binary (``envelope_to_transitions``) and
    proportional (``envelope_to_levels``) answer "when" identically and differ
    only in "how far". Keeping this in one place means the mechanical
    constraints — which are about the beak, not the drive style — can't drift
    apart between the two.

    Brief dips between syllables would make the beak chatter, and single-window
    blips aren't visible on a physical beak. Gaps are bridged before blips are
    removed, so a stutter of quiet frames inside a word doesn't fragment it.
    """
    states = [bool(s) for s in states]
    if not states:
        return []

    min_open_w = max(1, round(min_open_ms / window_ms))
    min_closed_w = max(1, round(min_closed_ms / window_ms))

    def runs(seq):
        out, start = [], 0
        for i in range(1, len(seq) + 1):
            if i == len(seq) or seq[i] != seq[start]:
                out.append([seq[start], start, i])   # value, start, end
                start = i
        return out

    # Bridge short closed gaps (but never a leading or trailing one — that
    # would make the beak open before speech starts or hang open after).
    r = runs(states)
    for i, (val, s, e) in enumerate(r):
        if not val and (e - s) < min_closed_w and 0 < i < len(r) - 1:
            for j in range(s, e):
                states[j] = True

    # Drop open blips too short to see.
    for val, s, e in runs(states):
        if val and (e - s) < min_open_w:
            for j in range(s, e):
                states[j] = False

    # Guarantee a minimum CLOSED gap, by trimming the end of the preceding
    # open. This is the opposite operation to min_closed_ms above: that one
    # BRIDGES short gaps (making opens longer), whereas this one shortens opens
    # so a real gap exists.
    #
    # Why it's needed: the beak closes on a spring, and measurement showed it
    # cannot physically shut inside a short gap. Commanding 61 opens with gaps
    # as short as 50ms produced only 30 physical opens at a 54% duty cycle —
    # adjacent movements merged into one long hang-open. Enforcing a floor on
    # the gap keeps the beak crisp at the cost of slightly shorter opens.
    if min_gap_ms > 0:
        min_gap_w = max(1, round(min_gap_ms / window_ms))
        opens = [(s, e) for v, s, e in runs(states) if v]
        if opens:
            kept = [opens[0]]
            for s, e in opens[1:]:
                ps, pe = kept[-1]
                gap = s - pe
                if gap >= min_gap_w:
                    kept.append((s, e))
                    continue
                need = min_gap_w - gap
                room = (pe - ps) - 1          # never trim an open out of existence
                if room >= need:
                    kept[-1] = (ps, pe - need)
                    kept.append((s, e))
                # else: too close to separate at all — drop this movement
                # entirely. One clean open beats two that merge into a hang.
            states = [False] * len(states)
            for s, e in kept:
                for j in range(s, e):
                    states[j] = True

    return states


def envelope_to_levels(envelope, rms_values, window_ms: int = WINDOW_MS,
                       min_open_ms: int = 90, min_closed_ms: int = 70,
                       min_gap_ms: int = 0, offset_ms: int = 0,
                       max_events: int = 512, levels: int = 4,
                       pwm_min: int = 140, pwm_max: int = 255,
                       loud_pct: int = 95):
    """Convert an envelope into (time_ms, pwm) events for proportional drive.

    Binary drive slams the beak to full gape on every syllable. Because the
    beak returns on a spring, PWM is effectively an AMPLITUDE control — motor
    torque versus spring force settles at a position — so louder audio can open
    it further, which reads as more lifelike. (The Squawker Talker works this
    way.)

    WHEN the beak is open is decided by exactly the same smoothing as binary
    mode, so the mechanical constraints stay identical; this only adds HOW FAR.

    Amplitude is quantised into ``levels`` steps rather than emitted per window,
    which matters: a level for every 50ms window would be ~440 events for a 22s
    utterance against a 512-event firmware array. Quantising and emitting only
    on change keeps it well clear of that, and the difference is invisible.

    ``pwm_min`` is the motor's deadband floor — below it the motor won't turn at
    all, so level 1 must map there rather than to 0.

    Args:
        envelope: [(timestamp, is_open)] from compute_envelope().
        rms_values: per-window RMS magnitudes, same length and order.
        levels: number of distinct open amplitudes.
        pwm_min/pwm_max: PWM range mapped across those levels.
        loud_pct: RMS percentile treated as "full gape"; above it clamps.

    Returns:
        List of (time_ms, pwm) tuples, ascending, always ending at pwm 0.
    """
    states = smooth_open_states([s for _, s in envelope], window_ms,
                                min_open_ms, min_closed_ms, min_gap_ms)
    if not states:
        return []

    rms = list(rms_values)[:len(states)]
    if len(rms) < len(states):                    # pad defensively
        rms += [0.0] * (len(states) - len(rms))

    # Scale across the RANGE of open-window amplitudes, not 0..loud.
    #
    # Open windows are by definition already above the speech threshold, so
    # their magnitudes cluster near the top. Normalising against 0..p95 wasted
    # the quiet levels entirely — a 4-level run only ever used the top two, so
    # the beak opened nearly fully every time and the effect was invisible.
    # Mapping the observed quiet-to-loud span onto the full PWM range makes the
    # variation actually visible.
    loud = [r for r, s in zip(rms, states) if s]
    if not loud:
        return []
    ordered = sorted(loud)
    hi = ordered[min(len(ordered) - 1, int(len(ordered) * loud_pct / 100))]
    lo = ordered[int(len(ordered) * 0.10)]        # 10th pct = "quiet speech"
    if hi <= lo:
        lo, hi = 0.0, (hi or 1.0)

    levels = max(1, int(levels))
    span = max(1, levels - 1)

    def pwm_for(r):
        frac = min(1.0, max(0.0, (r - lo) / (hi - lo)))
        b = min(levels - 1, int(frac * levels))    # bucket 0..levels-1
        if levels == 1:
            return pwm_max
        return int(round(pwm_min + (pwm_max - pwm_min) * b / span))

    events, cur = [], 0
    for i, open_ in enumerate(states):
        want = pwm_for(rms[i]) if open_ else 0
        if want != cur:
            events.append((max(0, i * window_ms + offset_ms), want))
            cur = want
    if cur != 0:                                   # always end closed
        events.append((max(0, len(states) * window_ms + offset_ms), 0))

    # Truncate on a closing event so the beak can never be left driven.
    events = events[:max_events]
    if events and events[-1][1] != 0:
        events[-1] = (events[-1][0], 0)
    return events


def envelope_to_transitions(envelope, window_ms: int = WINDOW_MS,
                            min_open_ms: int = 90, min_closed_ms: int = 70,
                            offset_ms: int = 0, max_events: int = 512,
                            min_gap_ms: int = 0):
    """Convert a binary envelope into beak transition times in milliseconds.

    The beak starts CLOSED and each returned time toggles it, which is the
    format the ESP32's ``beak:add`` command expects.

    Args:
        envelope: [(timestamp, is_open)] from compute_envelope().
        window_ms: envelope window size — sets the timeline's resolution.
        min_open_ms: open runs shorter than this are dropped.
        min_closed_ms: closed runs shorter than this are bridged (kept open).
        min_gap_ms: guaranteed closed time between movements.
        offset_ms: shift every transition by this much (negative = earlier).
        max_events: truncate beyond the firmware's array capacity.

    Returns:
        Sorted list of int millisecond offsets.
    """
    states = smooth_open_states([s for _, s in envelope], window_ms,
                                min_open_ms, min_closed_ms, min_gap_ms)
    if not states:
        return []

    # Emit a transition wherever the smoothed state changes. Window i starts
    # at i*window_ms — using the window START avoids the systematic
    # one-window lateness of timestamping at the window end.
    transitions, prev = [], False
    for i, cur in enumerate(states):
        if cur != prev:
            t = i * window_ms + offset_ms
            transitions.append(max(0, t))
            prev = cur
    if prev:  # ensure the beak closes at the end
        transitions.append(max(0, len(states) * window_ms + offset_ms))

    # Transitions alternate open/close starting from closed, so truncating to
    # an ODD count cuts off after an opening transition with no matching
    # close — the beak would be left commanded OPEN from that point on. Drop
    # the dangling open rather than emit one the firmware never closes.
    transitions = transitions[:max_events]
    if len(transitions) % 2 == 1:
        transitions = transitions[:-1]
    return transitions


# Handle on the in-flight playback process so stop_playback() can kill it.
_playback_proc = None

# Only one sound at a time. The ESP32 accepts a single client and _play_wav_inner
# holds a persistent socket for the whole utterance, so two overlapping calls
# would fight over it — and over _playback_proc above, which the second call
# would clobber, leaving stop_playback() holding no handle on the first.
#
# Callers that used to rely on overlap (a since-removed voice listener's record
# whistle, ask-bird's stall loop) now queue instead. That is the intended behaviour; the escape hatch
# for a caller that needs to cut the line is stop_playback(), below.
_playback_lock = None
_playback_lock_loop = None


def _get_playback_lock() -> asyncio.Lock:
    """The playback lock for the running loop.

    Built lazily rather than at import because asyncio.Lock binds itself to the
    first loop that touches it and raises on any other. The API is one process
    with one loop, so this constructs exactly once there — but tests call
    asyncio.run() per test, and a module-level lock would fail every test after
    the first with a confusing "bound to a different event loop".
    """
    global _playback_lock, _playback_lock_loop
    loop = asyncio.get_running_loop()
    if _playback_lock is None or _playback_lock_loop is not loop:
        _playback_lock = asyncio.Lock()
        _playback_lock_loop = loop
    return _playback_lock

# Bumped by every stop. A queued playback captures this before waiting and
# compares after acquiring: if it changed, a stop landed while it was in line and
# it must not play. Without this, stopping a queue only kills the sound that
# happens to be playing and the rest of the line still comes out.
_playback_generation = 0


def playback_generation() -> int:
    """Current stop-generation counter. Callers that run their own multi-clip
    playback loop (e.g. ask.speak_play) poll this between clips to notice a
    /nigel/audio/stop that landed mid-sequence — play_wav() itself only drops
    the ONE clip that was interrupted or queued, not the ones behind it."""
    return _playback_generation


async def stop_playback(esp32) -> bool:
    """Interrupt any in-flight playback: kill the player, shut the beak.

    Also drains anything queued behind it — see _playback_generation. Deliberately
    does NOT take _playback_lock: its whole job is to interrupt whoever holds it.

    Returns True if something was actually playing.
    """
    global _playback_proc, _playback_generation
    _playback_generation += 1
    proc, _playback_proc = _playback_proc, None

    killed = False
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
            killed = True
        except ProcessLookupError:
            pass

    # Abort the timeline too — otherwise the ESP32 keeps working a schedule
    # whose audio has stopped.
    try:
        await esp32.send_cmd("beak:stop")
        await esp32.send_cmd("motor2:stop:0")
        await esp32.send_cmd("motor1:stop:0")   # talking body gestures
    except Exception as exc:
        logger.warning("stop_playback: ESP32 cleanup failed: %s", exc)

    return killed


def drain_pending() -> None:
    """Drop everything QUEUED without touching what is PLAYING.

    The counterpart to stop_playback() for callers that want the current
    utterance to finish naturally: bumping the generation makes every playback
    still waiting on the lock drop itself, while the in-flight clip keeps the
    lock until it ends. ask-bird's answer path uses this — chopping a stalling
    filler off mid-word read as Nigel glitching, but the fillers still in line
    must not play ahead of the answer either.
    """
    global _playback_generation
    _playback_generation += 1


async def talking_body_loop(esp32, cfg):
    """Shift the body at conversational intervals for as long as it's running.

    Cancelled when playback ends. Uses the per-command connection rather than
    the persistent socket the beak timeline holds: two tasks writing to one
    socket would interleave, and the line-framed reader would hand replies to
    the wrong caller.

    The body is motor1 and the beak is motor2, so this never contends with beak
    sync. Direction alternates with a bias so he doesn't drift steadily one way.
    """
    direction = "forward"
    try:
        while True:
            await asyncio.sleep(random.uniform(cfg.talk_body_interval_min,
                                               cfg.talk_body_interval_max))
            pwm = random.randint(cfg.talk_body_pwm_min, cfg.talk_body_pwm_max)
            dur = random.uniform(cfg.talk_body_dur_min, cfg.talk_body_dur_max)
            # Alternate, but not rigidly — rigid alternation reads as a metronome.
            if random.random() < 0.75:
                direction = "backward" if direction == "forward" else "forward"
            try:
                await esp32.send_cmd(f"motor1:{direction}:{pwm}")
                await asyncio.sleep(dur)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A dropped command must not end body motion for the rest of the
                # utterance — the ESP32 briefly disconnects now and then.
                logger.debug("talking body gesture failed: %s", exc)
            finally:
                with contextlib.suppress(Exception):
                    await esp32.send_cmd("motor1:stop:0")
    except asyncio.CancelledError:
        # Playback ended mid-gesture — make sure the body isn't left driving.
        try:
            await esp32.send_cmd("motor1:stop:0")
        except Exception:
            pass
        raise


async def animate_until_speaking(esp32, cfg, seconds: float,
                                 is_speaking=None, poll: float = 0.2):
    """Talking-body gestures from NOW until real playback starts.

    The wake-word "coming alive" animation. Between the wake chirp and the
    first clip there is nothing to move the bird: talking_body_loop only runs
    during playback, ask-bird's body_anim fallback no-ops when the API is up,
    and the idle daemon is paused for the conversation — so Nigel stood
    statue-still through capture and dispatch. This fills that gap with the
    same gestures on the same config, and hands motor1 back the instant any
    playback begins, because _play_wav_inner starts its own talking_body_loop
    and two loops on one motor send opposing direction and stop commands.

    ``seconds`` bounds the run for the case where no audio ever arrives
    (failed capture, mode command with no spoken reply).
    """
    if is_speaking is None:
        is_speaking = _speech_is_speaking
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    gestures = asyncio.create_task(talking_body_loop(esp32, cfg))
    try:
        while loop.time() < deadline and not is_speaking():
            await asyncio.sleep(poll)
    finally:
        # talking_body_loop's cancel path stops motor1 itself.
        gestures.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await gestures


async def animate_while_thinking(esp32, cfg, seconds: float,
                                 is_speaking=None, poll: float = 0.2):
    """Talking-body gestures across the WHOLE thinking window.

    animate_until_speaking hands motor1 off permanently at the first clip —
    right for the wake-time gap, wrong for the LLM wait: the first stalling
    opener plays within a couple of seconds, and the bird then dead-stops
    through every 7-19s gap between fillers and the tail wait for the answer,
    which reads as Nigel having simply quit.

    This loop instead gestures whenever nothing is out of the beak and goes
    quiet whenever something is (playback runs its own talking_body_loop on
    motor1, and two loops on one motor send opposing commands). It ends only
    at the deadline or on cancellation — ask-bird stops it once the answer
    has played, so it never fights the resumed idle daemon.
    """
    if is_speaking is None:
        is_speaking = _speech_is_speaking
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    direction = "forward"
    try:
        while loop.time() < deadline:
            if is_speaking():
                await asyncio.sleep(poll)
                continue
            # One gesture cycle, same cadence knobs as talking_body_loop —
            # but the interval sleep is chunked so speech starting mid-wait
            # skips the gesture instead of driving over playback's loop.
            gap_end = min(deadline,
                          loop.time() + random.uniform(cfg.talk_body_interval_min,
                                                       cfg.talk_body_interval_max))
            while loop.time() < gap_end and not is_speaking():
                await asyncio.sleep(poll)
            if is_speaking() or loop.time() >= deadline:
                continue
            pwm = random.randint(cfg.talk_body_pwm_min, cfg.talk_body_pwm_max)
            dur = random.uniform(cfg.talk_body_dur_min, cfg.talk_body_dur_max)
            if random.random() < 0.75:
                direction = "backward" if direction == "forward" else "forward"
            try:
                await esp32.send_cmd(f"motor1:{direction}:{pwm}")
                await asyncio.sleep(dur)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Same rule as talking_body_loop: a dropped command must not
                # end body motion for the rest of the wait.
                logger.debug("thinking body gesture failed: %s", exc)
            finally:
                with contextlib.suppress(Exception):
                    await esp32.send_cmd("motor1:stop:0")
    except asyncio.CancelledError:
        # Cancelled mid-gesture the inner finally has already stopped motor1;
        # this repeat is cheap insurance. No stop on the normal deadline exit:
        # the motor is already stopped by the last gesture's finally, and an
        # extra stop could land mid-gesture of PLAYBACK's body loop if the
        # deadline expires while a clip is out.
        with contextlib.suppress(Exception):
            await esp32.send_cmd("motor1:stop:0")
        raise


def _plan_in_speech_blinks(states, cfg):
    """Blink offsets for these beak states, or [] when the feature is off."""
    if not cfg.blink_in_speech:
        return []
    return plan_blink_schedule(
        states, WINDOW_MS,
        gap_min_ms=cfg.blink_gap_min_ms,
        spacing_ms=cfg.blink_gap_spacing_ms,
        chance=cfg.blink_in_speech_chance,
    )


async def _run_blink_schedule(esp32, offsets_s, pwm: int, lead_s: float):
    """Fire counted blinks at their scheduled offsets from t=0.

    t=0 is the instant `beak:play` was sent, so the blinks and the beak share
    one clock origin. Cancelled when playback ends, like talking_body_loop.

    Uses the per-command connection, NOT the persistent socket the beak
    timeline holds — two tasks writing to one socket would interleave and the
    line-framed reader would hand replies to the wrong caller (see
    talking_body_loop for the same rule).

    Fire-and-forget: no status polling. A poll would serialise against the next
    gap, and the firmware stops the motor on its own switch count regardless.
    A refused blink ("eye already running") is logged at debug and the rest of
    the schedule continues — spacing makes that rare by construction.
    """
    loop = asyncio.get_event_loop()
    t0 = loop.time() + lead_s
    for at in offsets_s:
        delay = t0 + at - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await esp32.send_cmd(f"eye:blink:1:{pwm}")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("in-speech blink at %.2fs failed", at, exc_info=True)


async def upload_beak_timeline(conn, events, chunk: int = 40) -> bool:
    """Push a beak timeline to the ESP32. Returns True if anything was loaded.

    Accepts either form:
      * ``[t, t, ...]``          — binary, each time toggles (``beak:add``)
      * ``[(t, pwm), ...]``      — proportional (``beak:addp``)

    Sent before playback starts, so the round trips here cost nothing in
    timing accuracy.
    """
    await conn.send_cmd("beak:clear")
    if not events:
        return False

    proportional = isinstance(events[0], (tuple, list))
    for i in range(0, len(events), chunk):
        part = events[i:i + chunk]
        if proportional:
            payload = ",".join(f"{t}:{p}" for t, p in part)
            cmd = f"beak:addp:{payload}"
        else:
            payload = ",".join(str(t) for t in part)
            cmd = f"beak:add:{payload}"
        resp = await conn.send_cmd(cmd)
        if not resp.startswith("OK:"):
            logger.warning("beak timeline upload failed at chunk %d: %s", i, resp)
            return False
        if "DROPPED=" in resp:
            # The firmware ran out of array. It reports this, but the reply still
            # starts with OK: — so without this check the overflow is invisible
            # and the beak simply stops early.
            logger.error("ESP32 dropped beak events — timeline is INCOMPLETE and "
                         "the beak will stop early: %s", resp)
    logger.info("beak timeline loaded: %d events (%s)", len(events),
                "proportional" if proportional else "binary")
    return True


async def play_wav(esp32, wav_path: str, beak_offset: float | None = None,
                   quick: bool = False, threshold_pct: int | None = None,
                   beak_pwm: int | None = None, min_gap_ms: int | None = None):
    """Play a WAV file with optional beak envelope sync.

    Beak sync is ON by default on every platform (see the module comment
    above _beak_sync_enabled) — there is no more Mac-disabled path. When
    enabled, this drives the beak motor in lock-step with audio energy via a
    persistent ESP32 TCP connection, which eliminates per-command handshake
    jitter (the root cause of beak sync drift). Set NIGEL_BEAK_SYNC=0 to
    opt out; that path just plays the WAV through the configured audio
    device with no ESP32 commands at all.

    The beak parameters default to None, meaning "read nigel.conf". They
    used to carry hardcoded defaults, which quietly punished any caller that
    passed a subset: the pool routines and the annoying-mode squawk passed only
    beak_offset, so every routine and squawk played at threshold_pct 75 while
    the tuned value was 70. Mode audio was on the right code path with the wrong
    settings, which looks exactly like bad sync.

    Args:
        esp32: ESP32Connection instance (unused when beak sync is disabled).
        wav_path: Path to WAV file.
        beak_offset: Seconds offset for beak timing (negative = earlier).
            None reads beak_offset from nigel.conf.
        quick: Skip intro/outro pre/post-roll.
        threshold_pct: Percentile threshold for RMS envelope (higher = less
            sensitive). None reads beak_threshold_pct from nigel.conf.
        beak_pwm: PWM value for beak open (1-255). None reads beak_pwm from
            nigel.conf.
        min_gap_ms: Minimum enforced CLOSED time between two open movements
            (see smooth_open_states). None reads beak_min_gap_ms from
            nigel.conf (via NIGEL_BEAK_MIN_GAP_MS if that env var is set).
            Raising this per-call is the fix for a clip whose own windows
            merge into long hangs at the global setting, without changing
            gap enforcement for every other sound the bird makes.
    """
    if not os.path.exists(wav_path):
        raise FileNotFoundError(f"File not found: {wav_path}")

    # Read the generation BEFORE queueing, so a stop that lands while we wait is
    # visible as a change once we get in.
    my_generation = _playback_generation

    async with _get_playback_lock():
        if my_generation != _playback_generation:
            # A stop arrived while this was queued. The caller asked for silence,
            # and playing now would emit the very sound they cancelled — which is
            # how ask-bird's stall loop gets cut off without its fillers leaking
            # out in front of the real answer.
            logger.info("playback dropped by stop while queued: %s", wav_path)
            return

        # Resolved here rather than at the signature so a sound that waited in
        # the queue plays with the config that is live NOW — settings are
        # hot-reloaded per playback, and a queued clip could otherwise use
        # values from before the slider moved.
        cfg = read_nigel_conf()
        if beak_offset is None:
            beak_offset = cfg.beak_offset
        if threshold_pct is None:
            threshold_pct = cfg.beak_threshold_pct
        if beak_pwm is None:
            beak_pwm = cfg.beak_pwm

        # Hold off the animation daemons for the whole call — they share the head
        # motor, so a blink mid-sentence would steal the beak.
        with speaking():
            await _play_wav_inner(esp32, wav_path, beak_offset, quick,
                                  threshold_pct, beak_pwm, cfg,
                                  min_gap_ms_override=min_gap_ms)


async def _play_wav_inner(esp32, wav_path: str, beak_offset: float,
                          quick: bool, threshold_pct: int, beak_pwm: int,
                          cfg, min_gap_ms_override: int | None = None):
    beak_sync = _beak_sync_enabled()

    if not beak_sync:
        # Beak-sync-off mode (NIGEL_BEAK_SYNC=0): just play the audio, no
        # ESP32 commands. This is the ONLY path where audio_volume (the
        # WebUI slider) has any effect at all, and only on macOS — see the
        # volume comment above NIGEL_AUDIO_DEVICE. cfg is resolved once in
        # play_wav, so it reflects the slider at the moment this playback
        # was dequeued.
        #
        # -v is afplay's --volume flag on macOS. paplay has no such flag —
        # there -v means --verbose, so passing "-v <volume>" hands it two
        # positional FILE args instead and it errors out into DEVNULL,
        # producing total silence. So paplay gets no volume flag at all.
        args = [AUDIO_PLAYER]
        if AUDIO_PLAYER == "afplay":
            args += ["-v", str(cfg.audio_volume)]
        args.append(wav_path)
        with _audio_device_routing():
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            await proc.wait()
        return

    # Beak sync enabled: full envelope detection + beak timeline via the ESP32.
    # One pass over the WAV gives the booleans and the magnitudes; the
    # duration it also returns isn't needed here.
    envelope, _duration, rms_values = compute_envelope(wav_path, pct=threshold_pct)

    # Effective lead-in: how long after we spawn the player the timeline's
    # t=0 should land. Positive = start the beak later (compensating for the
    # player's startup latency); negative = shift the whole timeline earlier.
    lead_ms = BEAK_LEAD_MS + int(beak_offset * 1000)
    min_open_ms, min_closed_ms, min_gap_ms = _smoothing(cfg)
    if min_gap_ms_override is not None:
        min_gap_ms = min_gap_ms_override
    shift = lead_ms if lead_ms < 0 else 0

    if cfg.beak_proportional:
        def _build(mo, mc, mg, cap):
            return envelope_to_levels(
                envelope, rms_values,
                min_open_ms=mo, min_closed_ms=mc, min_gap_ms=mg,
                offset_ms=shift, max_events=cap,
                levels=cfg.beak_levels,
                pwm_min=cfg.beak_pwm_min,
                pwm_max=beak_pwm,
            )
    else:
        def _build(mo, mc, mg, cap):
            return envelope_to_transitions(
                envelope,
                min_open_ms=mo, min_closed_ms=mc, min_gap_ms=mg,
                offset_ms=shift, max_events=cap,
            )

    # Coarsen rather than truncate if the script is long enough to overflow the
    # firmware's array — truncating leaves the beak still for the remainder.
    transitions = _fit_to_capacity(_build, min_open_ms, min_closed_ms, min_gap_ms)
    play_lead_ms = lead_ms if lead_ms > 0 else 0

    # Blink offsets come from the SAME smoothed states the beak timeline was
    # built from — the raw envelope would offer "silences" that smoothing has
    # already bridged into open runs, and a blink there lands on a word.
    blink_states = smooth_open_states(
        [s for _, s in envelope], WINDOW_MS,
        min_open_ms=min_open_ms, min_closed_ms=min_closed_ms,
        min_gap_ms=min_gap_ms,
    )
    blink_offsets = _plan_in_speech_blinks(blink_states, cfg)

    post_roll = 0.0 if quick else 1.5

    async with esp32.persistent() as conn:
        # Stop all motors first
        await conn.send_cmd("motor1:stop:0")
        await conn.send_cmd("motor2:stop:0")
        await conn.send_cmd(f"beak:pwm:{beak_pwm}")

        # Upload the whole beak schedule BEFORE playback — no timing pressure
        # here, so round-trip latency is harmless.
        loaded = await upload_beak_timeline(conn, transitions)

        global _playback_proc
        with _audio_device_routing():
            proc = await asyncio.create_subprocess_exec(
                AUDIO_PLAYER,
                wav_path,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _playback_proc = proc

            # THE one timing-critical message. Everything after this is run by
            # the ESP32 off its own clock, so network jitter can no longer
            # accumulate into drift.
            if loaded:
                await conn.send_cmd(
                    f"beak:play:{play_lead_ms}" if play_lead_ms else "beak:play"
                )

            # Body gestures for the duration of speech. A standing bird with a
            # moving beak reads as broken; the body carries most of the "alive".
            body_task = None
            if cfg.talk_body:
                body_task = asyncio.create_task(talking_body_loop(esp32, cfg))

            # Blinks placed in the measured silences. Same clock origin as the
            # beak timeline: t=0 is the beak:play above.
            blink_task = None
            if blink_offsets:
                blink_task = asyncio.create_task(_run_blink_schedule(
                    esp32, blink_offsets, cfg.blink_in_speech_pwm,
                    play_lead_ms / 1000.0))

            try:
                await proc.wait()
            finally:
                if _playback_proc is proc:
                    _playback_proc = None
                if body_task:
                    body_task.cancel()
                    try:
                        await body_task
                    except asyncio.CancelledError:
                        pass
                if blink_task:
                    blink_task.cancel()
                    try:
                        await blink_task
                    except asyncio.CancelledError:
                        pass

            # Timeline self-terminates, but make sure the beak is shut.
            await conn.send_cmd("beak:stop")
            if post_roll:
                await asyncio.sleep(post_roll)
