"""Hot-reloadable Nigel configuration reader/writer."""
import os
from typing import Callable, Generic, TypeVar, cast

from pydantic import BaseModel

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)


CACHE_DIR = os.path.expanduser("~/.nigel_cache")
CONF_FILE = os.path.join(CACHE_DIR, "nigel.conf")
TIMEOUTS_FILE = os.path.join(CACHE_DIR, "timeouts.conf")


# 150 is the visually-reliable full blink (bench-tuned 2026-07-31): at
# 255 momentum coasts the cam past the stop and the lids settle half
# closed; counted blinks are exact at low speed per the switch doc.
# Speed is the only blink knob — there is no duration. The firmware runs
# eye:blink:<n>:<pwm> off the switch contacts, so the cycle ends when the
# open contact fires, not when a host timer expires. The old blink_dur
# field is gone; conf files that still carry it are ignored.
DEFAULT_BLINK_PWM = 150


_MTIME_UNSET = object()
_MTIME_MISSING = object()


class MtimeCache(Generic[T]):
    """Cache a parsed value keyed on a file's mtime.

    `path_fn` is called fresh on every check rather than bound once, because
    the module-level *_FILE constants this wraps are meant to be
    monkeypatched in tests via ``setattr`` — the readers built on this cache
    follow that same convention.

    Re-parses only when ``os.stat().st_mtime_ns`` changes: ``os.replace()``
    gives a new inode but a fresh mtime, so an atomic replace is still
    noticed. A missing file stats to a stable "missing" marker rather than
    raising, so the loader's own missing-file default (see
    ``_read_kv_conf``) is derived once and then cached like any other value.

    Writers that live in this process should call ``invalidate()`` right
    after writing: two writes/reads can land in the same mtime tick (whole-
    second resolution on some filesystems), so a same-process
    write-then-read can't rely on the next stat differing.
    """

    def __init__(self, path_fn: Callable[[], str], loader: Callable[[], T]) -> None:
        self._path_fn = path_fn
        self._loader = loader
        self._mtime_key = _MTIME_UNSET
        self._value: T | None = None

    def get(self) -> T:
        try:
            mtime_key = os.stat(self._path_fn()).st_mtime_ns
        except OSError:
            mtime_key = _MTIME_MISSING
        if mtime_key != self._mtime_key:
            self._value = self._loader()
            self._mtime_key = mtime_key
        # Invariant: _mtime_key starts as the _MTIME_UNSET sentinel, which
        # never equals a real mtime_key/_MTIME_MISSING, so the branch above
        # always runs (and sets _value) on the first call. cast() documents
        # that invariant for the type checker without adding a runtime check.
        return cast(T, self._value)

    def invalidate(self):
        """Force the next get() to re-parse regardless of mtime."""
        self._mtime_key = _MTIME_UNSET


class NigelConfig(BaseModel):
    beak_offset: float = -0.15
    beak_threshold_pct: int = 75
    beak_pwm: int = 255
    squint_after_answer_chance: float = 0.30
    """Chance of a squint after the ask pipeline finishes speaking. Global,
    not mode-scoped: the ask path runs in every mode."""

    # In-speech blinks — the eyes stay alive while he talks.
    #
    # These are NOT mode knobs: the speech path runs in every mode, and
    # _play_wav_inner already reads nigel.conf. Placement comes from the same
    # smoothed envelope that builds the beak timeline, so the blinks land in
    # real silences rather than on top of words.
    blink_in_speech: bool = True
    """Master switch. False restores exactly the pre-Phase-2 behaviour —
    the rollback path if the bench disagrees with the measurement."""
    blink_gap_min_ms: int = 600
    """Shortest silence that may carry a blink. A counted blink at PWM 150 is
    ~100-150 ms of lid motion, so 600 ms leaves ~450 ms of slack against
    WiFi jitter of tens of ms. Measured: ~4.3 such gaps per utterance."""
    blink_gap_spacing_ms: int = 1500
    """Minimum time between two blinks, so a burst of short clauses does not
    produce a flutter."""
    blink_in_speech_chance: float = 0.7
    """Probability of taking an eligible gap. Below 1.0 so the rhythm is not
    metronomic."""
    blink_in_speech_pwm: int = DEFAULT_BLINK_PWM
    """Speed for in-speech blinks. See DEFAULT_BLINK_PWM for the rationale."""

    beak_min_open_ms: int = 70
    """Beak movements shorter than this are dropped as invisible.

    NOTE: the envelope is computed in 50ms windows, so this quantises to whole
    windows — anything from 50-74 behaves identically (1 window), and 75-124 is
    2 windows. Values below ~70 therefore change nothing. Raising it merges
    adjacent syllables into fewer, longer beak movements."""
    beak_min_closed_ms: int = 60
    """Gaps shorter than this are bridged, keeping the beak open through brief
    dips inside a word instead of chattering. Same 50ms quantisation."""
    beak_proportional: bool = False
    """Drive the beak with amplitude-proportional PWM instead of binary
    open/closed.

    The beak returns on a spring, so PWM acts as an amplitude control (motor
    torque versus spring force settles at a position) — louder audio opens it
    further, which should read as more lifelike than slamming to full gape on
    every syllable."""
    beak_pwm_min: int = 155
    """Motor deadband floor for proportional drive: the quietest PWM that still
    moves the beak. Level 1 maps here, not to 0.

    155 is the calibrated value for the dev bird. It matters more than it looks:
    at 140 the beak sat partially open ~48% of the time (versus 31% on binary
    drive), because that PWM was enough to creep it open but not enough for the
    spring to shut it. Another bird may differ — find it by driving
    motor2:forward at descending PWM until movement stops."""
    beak_levels: int = 4
    """Number of distinct open amplitudes in proportional mode. Quantising
    keeps the event count well under the firmware's 512-event array — a level
    per 50ms window would be ~440 events for a 22s utterance."""
    beak_min_gap_ms: int = 150
    """Minimum guaranteed CLOSED time between beak movements.

    The opposite operation to beak_min_closed_ms: rather than bridging a short
    gap, this shortens the preceding open so a real gap exists — and drops a
    movement outright if the two can't be separated.

    The beak closes on a spring and measurably cannot shut inside a short gap.
    Commanding 61 opens with 50ms gaps yielded only 30 physical opens at a 54%
    duty cycle, i.e. it hung open. Set 0 to disable."""
    talk_body: bool = True
    """Move the body while Nigel talks.

    Driven by the playback path rather than the animation daemons, for two
    reasons: the daemons are paused during speech (they share the beak motor),
    and their body cadence is 15-45s — about one shift per utterance. This also
    means it works in every mode, including 'awake' where no daemon runs.

    The body is motor1, independent of the beak's motor2, so there's no
    contention with beak sync."""
    talk_body_interval_min: float = 0.7
    talk_body_interval_max: float = 2.0
    """Seconds between body shifts while talking. Far tighter than idle's
    15-45s, which would give about one shift per utterance.

    With the durations below this works out to a gesture roughly every 1.35s,
    moving ~31% of the time (measured on hardware: 28 gestures/min). The first
    pass at 1.8-5.0s only moved ~11% of the time and read as too static."""
    talk_body_pwm_min: int = 110
    talk_body_pwm_max: int = 180
    """PWM range for talking body shifts. Overlaps idle's 80-180 at the top —
    conversational gesturing wants a visible throw, not a twitch."""
    talk_body_dur_min: float = 0.30
    talk_body_dur_max: float = 0.75

    audio_volume: float = 0.6
    """Playback volume scalar (0.0-1.0), set via the WebUI slider.

    Only takes effect on the beak-sync-disabled path (NIGEL_BEAK_SYNC=0) on
    macOS, where afplay is spawned with -v <audio_volume>. The default
    beak-sync-ON path, and paplay on Linux, don't apply volume at all
    currently — see nigel_api/audio.py's _play_wav_inner."""


class TimeoutsConfig(BaseModel):
    idle: int = 14400
    annoying: int = 1800


class IdleConfig(BaseModel):
    """All tunable parameters for idle mode animation daemon."""
    # Body shift range
    shift_pwm_min: int = 80
    shift_pwm_max: int = 180
    shift_dur_min: float = 0.3
    shift_dur_max: float = 1.2

    # Blink — see DEFAULT_BLINK_PWM for the bench-tuning rationale.
    blink_pwm: int = DEFAULT_BLINK_PWM

    # Squint beat — squint, hold, blink out. The hold is a HOST wait, not a
    # firmware duration: eye:squint is switch-referenced and stops itself, and
    # the cam then holds the pose unpowered at no cost. What the hold sets is
    # how long the pose reads before the exit blink resets it.
    squint_pwm: int = 120
    squint_chance: float = 0.15
    """Rolled only when the double-blink roll fails, so the effective squint
    rate is (1 - double_blink_chance) * squint_chance — 0.13 at defaults."""
    squint_hold_min: float = 1.5
    squint_hold_max: float = 4.0

    # Beak twitch
    twitch_pwm: int = 80
    twitch_dur: float = 0.12

    # Timing intervals (seconds) — min/max for random scheduling
    blink_interval_min: int = 8
    blink_interval_max: int = 20
    body_interval_min: int = 15
    body_interval_max: int = 45
    twitch_interval_min: int = 30
    twitch_interval_max: int = 90

    # Probability weights
    double_blink_chance: float = 0.15

    # ── Body gestures ──────────────────────────────────────────────────
    # Replaces body_forward_chance / body_backward_chance / body_double_chance,
    # which weighted BLIND timed runs at random PWM. Those knobs are gone rather
    # than left in place, because they described shifts whose landing pose was
    # unknown — whenever Nigel flapped or bowed it was an accident of where the
    # cam happened to be. These weight real, calibrated gestures instead.
    # See docs/electronics/BODY_CAM_CALIBRATION.md.
    gesture_flourish_weight: float = 0.30
    """Small wing movement with head nods. Forward phase 0.04-0.12.

    Named for what it looks like, not what we hoped: the cam moves the wings
    14% of span at peak while the same rotation drives body tilt and head, so
    this never reads as a wing flap. Renamed from gesture_flap_weight
    2026-08-01 after eye confirmation — see BODY_CAM_CALIBRATION.md §6e."""
    gesture_bow_weight: float = 0.25
    """Lean forward and rise. Forward phase 0.225-0.475 — the largest motion
    in the repertoire, so weighted below flourish to keep it from dominating."""
    gesture_look_around_weight: float = 0.30
    """Head yaw sweep, one side to the other. Backward phase 0.20-0.525."""
    gesture_duck_weight: float = 0.15
    """Drop the head low. Backward phase 0.60-0.80."""

    gesture_cooldown_s: float = 45.0
    """A gesture cannot recur inside this window, so the same movement never
    lands twice running even when its weight is high."""
    gesture_beat_size_max: int = 3
    """Cap on gestures per beat. Beat size is biased small (1 common, 2
    occasional, 3 rare) — uniform sizing makes every beat a flurry, which reads
    as agitation rather than life."""
    gesture_pwm_min: int = 100
    gesture_pwm_max: int = 200
    """Speed range for idle gestures, one value picked per beat.

    Speed is the only expressive axis this mechanism has — the phase windows are
    fixed, so the same bow takes 1536ms at PWM 120 and 615ms at 255. Varying it
    gives a mix of slow leans and brisk snaps from the same four gestures.

    One value per beat, shared by the approach travel and the gesture: a fast
    commute into a slow bow reads as two unrelated events rather than one
    intention. Keep the floor at or above ~100; the body cam is characterised at
    120 and has not been validated slower."""

    gesture_travel_scale: float = 0.25
    """How strongly gesture choice prefers whatever is reachable soonest.

    Smaller means fussier about proximity. Measured over a 37-minute idle run,
    70% of all motion time was repositioning rather than gesture — a flap is
    492ms of wing movement behind ~3.1s of commute. Proximity weighting is the
    fix; 0.25 means a gesture a quarter-revolution away is weighted e^-1 (~37%)
    against one immediately ahead. Set very large to disable and go back to
    picking blind."""


def _coerce_conf_value(model, key: str, raw: str):
    """Coerce a config-file string to the field's declared type.

    Config files store everything as text. A naive int-then-float attempt
    leaves anything else as a raw string, which is a silent trap for bool
    fields: ``bool("False")`` is True, so a config saying a feature is off
    would turn it on. Dispatching on the model's declared type avoids that.

    Raises ValueError if the text can't be coerced, so callers keep the default.
    """
    field = type(model).model_fields.get(key)
    ann = getattr(field, "annotation", None) if field else None

    if ann is bool:
        v = raw.strip().lower()
        if v in ("1", "true", "yes", "on"):
            return True
        if v in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"{key}: cannot read {raw!r} as a boolean")
    if ann is int:
        return int(float(raw))          # tolerate "150.0"
    if ann is float:
        return float(raw)
    if ann is str:
        return raw
    # Unannotated / other: previous behaviour.
    return int(raw) if raw.lstrip("-").isdigit() else float(raw)


def _read_kv_conf(model_cls: type[M], path: str) -> M:
    """Parse a ``key=value`` conf file into a fresh ``model_cls()``, keeping
    defaults for missing or unparseable fields.

    Shared by every conf reader (idle/annoying/nigel/timeouts): comment and
    blank lines are skipped, unknown keys are ignored, and a value that can't
    be coerced to its field's declared type keeps the default rather than
    raising — one bad line must not take down the reader. (A corrupt
    timeouts.conf used to 500 /nigel/mode and /nigel/config and spam the 5s
    timeout-check loop with errors, because that one reader lacked this
    guard.)
    """
    cfg = model_cls()
    if os.path.exists(path):
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if hasattr(cfg, k):
                        try:
                            setattr(cfg, k, _coerce_conf_value(cfg, k, v))
                        except ValueError:
                            pass          # keep the default rather than store text
    return cfg


def _write_kv_conf(cfg, path):
    """Write a model's fields as ``key=value`` lines, one per field."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        for k, v in cfg.model_dump().items():
            f.write(f"{k}={v}\n")
    return cfg


def read_idle_conf() -> IdleConfig:
    """Read idle.conf, returning defaults for missing keys."""
    return _read_kv_conf(IdleConfig, os.path.join(CACHE_DIR, "idle.conf"))


def write_idle_conf(cfg: IdleConfig) -> IdleConfig:
    """Write idle.conf."""
    return _write_kv_conf(cfg, os.path.join(CACHE_DIR, "idle.conf"))


class AnnoyingConfig(BaseModel):
    """All tunable parameters for annoying mode animation daemon."""
    # Body shift range
    shift_pwm_min: int = 120
    shift_pwm_max: int = 255
    shift_dur_min: float = 0.8
    shift_dur_max: float = 2.5

    # Burst moves
    burst_count_min: int = 2
    burst_count_max: int = 5
    burst_pwm: int = 255
    burst_dur: float = 0.3

    # Blink — see DEFAULT_BLINK_PWM for the bench-tuning rationale.
    blink_pwm: int = DEFAULT_BLINK_PWM

    # Squint beat — see IdleConfig. Shorter and more frequent here: a glare,
    # not a doze.
    squint_pwm: int = 120
    squint_chance: float = 0.25
    squint_hold_min: float = 1.0
    squint_hold_max: float = 2.5

    # Timing intervals (seconds)
    blink_interval_min: int = 8
    blink_interval_max: int = 20
    body_interval_min: int = 8
    body_interval_max: int = 25
    audio_interval_min: int = 30
    audio_interval_max: int = 90

    # Probability weights
    aggressive_weight: float = 0.70
    double_blink_chance: float = 0.15
    # Aggressive sub-weights (within aggressive body moves)
    aggressive_forward_chance: float = 0.40
    aggressive_backward_chance: float = 0.30
    aggressive_burst_chance: float = 0.30
    # Gentle sub-weights (within gentle body moves)
    gentle_forward_chance: float = 0.50
    gentle_backward_chance: float = 0.30
    gentle_double_chance: float = 0.20


def read_annoying_conf() -> AnnoyingConfig:
    """Read annoying.conf, returning defaults for missing keys."""
    return _read_kv_conf(AnnoyingConfig, os.path.join(CACHE_DIR, "annoying.conf"))


def write_annoying_conf(cfg: AnnoyingConfig) -> AnnoyingConfig:
    """Write annoying.conf."""
    return _write_kv_conf(cfg, os.path.join(CACHE_DIR, "annoying.conf"))


def read_nigel_conf() -> NigelConfig:
    """Read nigel.conf, returning defaults for missing keys."""
    return _read_kv_conf(NigelConfig, CONF_FILE)


def write_nigel_conf(cfg: NigelConfig) -> NigelConfig:
    """Write nigel.conf."""
    return _write_kv_conf(cfg, CONF_FILE)


# ── Auto Mode Schemas ──


class AutoModeRoutine(BaseModel):
    """A single routine entry in an auto-mode schema."""
    pool: str
    label: str = ""
    weight: float = 1.0


class AutoModeSchema(BaseModel):
    """One named auto-mode schema with routine weights + motor config."""
    label: str = ""
    timeout: int = 3600
    fallback: str = "idle"
    routine_interval_min: int = 60
    routine_interval_max: int = 300
    motor_pwm_min: int = 80
    motor_pwm_max: int = 200
    motor_dur_min: float = 0.3
    motor_dur_max: float = 1.5
    blink_interval_min: int = 8
    blink_interval_max: int = 20
    double_blink_chance: float = 0.15
    # Blink — see DEFAULT_BLINK_PWM for the bench-tuning rationale.
    blink_pwm: int = DEFAULT_BLINK_PWM
    # Squint beat — see IdleConfig. Per-schema so a "sleepy" schema can squint
    # often and hold long while a "chatty" one sets the chance to 0.
    squint_pwm: int = 120
    squint_chance: float = 0.15
    squint_hold_min: float = 1.5
    squint_hold_max: float = 4.0
    squint_after_routine_chance: float = 0.30
    """Chance of a squint once a routine's line has finished playing — the
    eyes editorialising on what was just said."""
    routines: list[AutoModeRoutine] = []


class AutoModeConfig(BaseModel):
    """All auto-mode schemas plus which one is active."""
    schemas: dict[str, AutoModeSchema] = {}
    active_schema: str | None = None


AUTO_MODES_FILE = os.path.join(CACHE_DIR, "auto_modes.json")


def read_auto_modes() -> AutoModeConfig:
    """Read auto_modes.json, returning defaults if file missing or corrupt."""
    if not os.path.exists(AUTO_MODES_FILE):
        return AutoModeConfig()
    try:
        import json
        with open(AUTO_MODES_FILE, "r") as f:
            data = json.load(f)
        return AutoModeConfig.model_validate(data)
    except Exception:
        return AutoModeConfig()


def write_auto_modes(cfg: AutoModeConfig) -> AutoModeConfig:
    """Write auto_modes.json."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    import json
    with open(AUTO_MODES_FILE, "w") as f:
        json.dump(cfg.model_dump(mode="json"), f, indent=2)
    return cfg


# timeouts.conf is re-read every 5s forever by the mode-timeout loop
# (main.py's _check_timeout_loop) as well as on every mode/config endpoint
# hit, so it's mtime-cached rather than reparsed on every call.
_timeouts_cache = MtimeCache(
    lambda: TIMEOUTS_FILE,
    lambda: _read_kv_conf(TimeoutsConfig, TIMEOUTS_FILE),
)


def read_timeouts() -> TimeoutsConfig:
    """Read timeouts.conf, returning defaults for missing keys.

    Mtime-cached — see the module docstring on MtimeCache and the comment
    above _timeouts_cache. Returns a copy, not the cached instance itself:
    every other read_* here hands back a freshly-constructed model, and a
    caller mutating the object in place (`cfg = read_timeouts(); cfg.idle =
    x`) must not bake that mutation into the process-wide cache shared by
    the 5s timeout loop and /nigel/config until the file's mtime next
    changes.
    """
    return _timeouts_cache.get().model_copy()


def write_timeouts(cfg: TimeoutsConfig) -> TimeoutsConfig:
    """Write timeouts.conf."""
    result = _write_kv_conf(cfg, TIMEOUTS_FILE)
    _timeouts_cache.invalidate()
    return result