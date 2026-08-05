"""Tests for nigel_api.config — file-backed config with pydantic models."""

import os
import tempfile

import nigel_api.config as config
from nigel_api.config import (
    IdleConfig,
    read_idle_conf,
    write_idle_conf,
    AnnoyingConfig,
    read_annoying_conf,
    write_annoying_conf,
    TimeoutsConfig,
    read_timeouts,
    write_timeouts,
    MtimeCache,
)


def _temp_cache_dir(monkeypatch):
    """Point CACHE_DIR to a temp dir so tests don't touch ~/.nigel_cache."""
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr("nigel_api.config.CACHE_DIR", tmp)
    return tmp


# ── IdleConfig model ──


class TestIdleConfigDefaults:
    """Default values must match the hardcoded constants in daemon_manager.py."""

    def test_default_body_shift_ranges(self):
        cfg = IdleConfig()
        assert cfg.shift_pwm_min == 80
        assert cfg.shift_pwm_max == 180
        assert cfg.shift_dur_min == 0.3
        assert cfg.shift_dur_max == 1.2

    def test_default_blink_params(self):
        cfg = IdleConfig()
        assert cfg.blink_pwm == 150
        assert not hasattr(cfg, "blink_dur")  # firmware-timed blinks have no duration knob

    def test_default_twitch_params(self):
        cfg = IdleConfig()
        assert cfg.twitch_pwm == 80
        assert cfg.twitch_dur == 0.12

    def test_default_timing_intervals(self):
        cfg = IdleConfig()
        assert cfg.blink_interval_min == 8
        assert cfg.blink_interval_max == 20
        assert cfg.body_interval_min == 15
        assert cfg.body_interval_max == 45
        assert cfg.twitch_interval_min == 30
        assert cfg.twitch_interval_max == 90

    def test_default_probability_weights(self):
        cfg = IdleConfig()
        assert cfg.double_blink_chance == 0.15

    def test_gesture_weights_replaced_the_blind_shift_knobs(self):
        """body_forward_chance / body_backward_chance / body_double_chance are
        GONE. They weighted blind timed runs at random PWM, so the landing pose
        was unknown and any recognisable movement was an accident of where the
        cam happened to be. Asserting their absence keeps them from creeping
        back alongside the calibrated gestures."""
        cfg = IdleConfig()
        for dead in ("body_forward_chance", "body_backward_chance",
                     "body_double_chance"):
            assert not hasattr(cfg, dead), f"{dead} should have been removed"
        assert cfg.gesture_flourish_weight == 0.30
        assert cfg.gesture_bow_weight == 0.25
        assert cfg.gesture_look_around_weight == 0.30
        assert cfg.gesture_duck_weight == 0.15

    def test_gesture_behaviour_defaults(self):
        cfg = IdleConfig()
        assert cfg.gesture_cooldown_s == 45.0
        assert cfg.gesture_beat_size_max == 3
        assert cfg.gesture_pwm_min == 100
        assert cfg.gesture_pwm_max == 200
        assert cfg.gesture_travel_scale == 0.25


class TestIdleConfigReadWrite:
    """File-based read/write with a temp directory."""

    def test_missing_file_returns_defaults(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        cfg = read_idle_conf()
        assert cfg.shift_pwm_min == 80  # default

    def test_write_then_read_round_trip(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        written = IdleConfig(shift_pwm_min=100, blink_interval_min=5,
                             double_blink_chance=0.25)
        write_idle_conf(written)
        read = read_idle_conf()
        assert read.shift_pwm_min == 100
        assert read.blink_interval_min == 5
        assert read.double_blink_chance == 0.25
        # Unchanged fields keep defaults
        assert read.shift_pwm_max == 180

    def test_partial_file_gets_defaults_for_missing_keys(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        with open(path, "w") as f:
            f.write("shift_pwm_min=120\nblink_pwm=200\n")
        cfg = read_idle_conf()
        assert cfg.shift_pwm_min == 120  # from file
        assert cfg.blink_pwm == 200       # from file
        assert cfg.shift_pwm_max == 180   # from default

    def test_ignore_comments_and_unknown_keys(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        with open(path, "w") as f:
            f.write("# this is a comment\n")
            f.write("blink_pwm=220\n")
            f.write("nonexistent_key=42\n")
        cfg = read_idle_conf()
        assert cfg.blink_pwm == 220       # from file
        assert cfg.shift_pwm_min == 80    # still default

    def test_bad_int_line_keeps_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        with open(path, "w") as f:
            f.write("shift_pwm_min=not_a_number\n")
        cfg = read_idle_conf()  # must not raise
        assert cfg.shift_pwm_min == 80

    def test_bad_float_line_keeps_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        with open(path, "w") as f:
            f.write("shift_dur_min=not_a_float\n")
        cfg = read_idle_conf()  # must not raise
        assert cfg.shift_dur_min == 0.3

    def test_garbage_line_is_ignored(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        with open(path, "w") as f:
            f.write("this is not a kv line at all\n")
            f.write("blink_pwm=200\n")
        cfg = read_idle_conf()  # must not raise
        assert cfg.blink_pwm == 200
        assert cfg.shift_pwm_min == 80

    def test_empty_file_returns_defaults(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "idle.conf")
        open(path, "w").close()
        cfg = read_idle_conf()  # must not raise
        assert cfg.shift_pwm_min == 80
        assert cfg.blink_pwm == 150

    def test_write_preserves_all_fields(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        written = IdleConfig(
            shift_pwm_min=50,
            shift_pwm_max=200,
            shift_dur_min=0.1,
            shift_dur_max=1.5,
            blink_pwm=180,
            twitch_pwm=60,
            twitch_dur=0.08,
            blink_interval_min=5,
            blink_interval_max=15,
            body_interval_min=10,
            body_interval_max=30,
            twitch_interval_min=20,
            twitch_interval_max=60,
            double_blink_chance=0.10,
            # Gesture fields, replacing the removed body_*_chance trio. Passing
            # the dead names here would silently do nothing — pydantic ignores
            # unknown kwargs by default — so the round-trip would have looked
            # green while testing nothing.
            gesture_flourish_weight=0.40,
            gesture_bow_weight=0.20,
            gesture_look_around_weight=0.25,
            gesture_duck_weight=0.15,
            gesture_cooldown_s=30.0,
            gesture_beat_size_max=2,
            gesture_pwm_min=120,
            gesture_pwm_max=220,
            gesture_travel_scale=0.4,
        )
        write_idle_conf(written)
        read = read_idle_conf()
        for key, val in written.model_dump().items():
            assert getattr(read, key) == val, f"Mismatch for {key}"


# ── AnnoyingConfig model ──


class TestAnnoyingConfigDefaults:
    """Default values must match the hardcoded constants in daemon_manager.py."""

    def test_default_body_shift_ranges(self):
        cfg = AnnoyingConfig()
        assert cfg.shift_pwm_min == 120
        assert cfg.shift_pwm_max == 255
        assert cfg.shift_dur_min == 0.8
        assert cfg.shift_dur_max == 2.5

    def test_default_burst_params(self):
        cfg = AnnoyingConfig()
        assert cfg.burst_count_min == 2
        assert cfg.burst_count_max == 5
        assert cfg.burst_pwm == 255
        assert cfg.burst_dur == 0.3

    def test_default_blink_params(self):
        cfg = AnnoyingConfig()
        assert cfg.blink_pwm == 150
        assert not hasattr(cfg, "blink_dur")  # firmware-timed blinks have no duration knob

    def test_default_timing_intervals(self):
        cfg = AnnoyingConfig()
        assert cfg.blink_interval_min == 8
        assert cfg.blink_interval_max == 20
        assert cfg.body_interval_min == 8
        assert cfg.body_interval_max == 25
        assert cfg.audio_interval_min == 30
        assert cfg.audio_interval_max == 90

    def test_default_probability_weights(self):
        cfg = AnnoyingConfig()
        assert cfg.aggressive_weight == 0.70
        assert cfg.double_blink_chance == 0.15
        assert cfg.aggressive_forward_chance == 0.40
        assert cfg.aggressive_backward_chance == 0.30
        assert cfg.aggressive_burst_chance == 0.30
        assert cfg.gentle_forward_chance == 0.50
        assert cfg.gentle_backward_chance == 0.30
        assert cfg.gentle_double_chance == 0.20


class TestAnnoyingConfigReadWrite:
    """File-based read/write with a temp directory."""

    def test_missing_file_returns_defaults(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        cfg = read_annoying_conf()
        assert cfg.shift_pwm_min == 120

    def test_write_then_read_round_trip(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        written = AnnoyingConfig(shift_pwm_min=150, burst_count_min=3,
                                 aggressive_weight=0.80)
        write_annoying_conf(written)
        read = read_annoying_conf()
        assert read.shift_pwm_min == 150
        assert read.burst_count_min == 3
        assert read.aggressive_weight == 0.80
        assert read.shift_pwm_max == 255  # unchanged default

    def test_partial_file_gets_defaults_for_missing_keys(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        with open(path, "w") as f:
            f.write("burst_pwm=200\nblink_interval_min=5\n")
        cfg = read_annoying_conf()
        assert cfg.burst_pwm == 200       # from file
        assert cfg.blink_interval_min == 5  # from file
        assert cfg.shift_pwm_min == 120   # default

    def test_ignore_comments_and_unknown_keys(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        with open(path, "w") as f:
            f.write("# comment\n")
            f.write("blink_pwm=220\n")
            f.write("unknown_key=99\n")
        cfg = read_annoying_conf()
        assert cfg.blink_pwm == 220
        assert cfg.shift_pwm_min == 120  # default

    def test_bad_int_line_keeps_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        with open(path, "w") as f:
            f.write("shift_pwm_min=not_a_number\n")
        cfg = read_annoying_conf()  # must not raise
        assert cfg.shift_pwm_min == 120

    def test_bad_float_line_keeps_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        with open(path, "w") as f:
            f.write("aggressive_weight=not_a_float\n")
        cfg = read_annoying_conf()  # must not raise
        assert cfg.aggressive_weight == 0.70

    def test_garbage_line_is_ignored(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        with open(path, "w") as f:
            f.write("this is not a kv line at all\n")
            f.write("blink_pwm=200\n")
        cfg = read_annoying_conf()  # must not raise
        assert cfg.blink_pwm == 200
        assert cfg.shift_pwm_min == 120

    def test_empty_file_returns_defaults(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "annoying.conf")
        open(path, "w").close()
        cfg = read_annoying_conf()  # must not raise
        assert cfg.shift_pwm_min == 120
        assert cfg.blink_pwm == 150

    def test_write_preserves_all_fields(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        written = AnnoyingConfig(
            shift_pwm_min=100, shift_pwm_max=200,
            shift_dur_min=0.5, shift_dur_max=3.0,
            burst_count_min=1, burst_count_max=8,
            burst_pwm=200, burst_dur=0.5,
            blink_pwm=180,
            blink_interval_min=5, blink_interval_max=15,
            body_interval_min=5, body_interval_max=20,
            audio_interval_min=20, audio_interval_max=60,
            aggressive_weight=0.80, double_blink_chance=0.10,
            aggressive_forward_chance=0.50, aggressive_backward_chance=0.25,
            aggressive_burst_chance=0.25,
            gentle_forward_chance=0.40, gentle_backward_chance=0.35,
            gentle_double_chance=0.25,
        )
        write_annoying_conf(written)
        read = read_annoying_conf()
        for key, val in written.model_dump().items():
            assert getattr(read, key) == val, f"Mismatch for {key}"


class TestSquintConfig:
    """Squint knobs mirror the blink set: speed + chance + a hold range.

    There is no squint duration on the wire — eye:squint is switch-referenced
    and stops itself. squint_hold_* is how long the HOST waits before firing
    the exit blink, which is a different thing and lives only in the daemon.
    """

    def test_idle_defaults(self):
        cfg = IdleConfig()
        assert cfg.squint_pwm == 120
        assert cfg.squint_chance == 0.15
        assert cfg.squint_hold_min == 1.5
        assert cfg.squint_hold_max == 4.0

    def test_annoying_defaults_are_a_shorter_sharper_glare(self):
        cfg = AnnoyingConfig()
        assert cfg.squint_pwm == 120
        assert cfg.squint_chance == 0.25
        assert cfg.squint_hold_min == 1.0
        assert cfg.squint_hold_max == 2.5

    def test_auto_schema_defaults(self):
        from nigel_api.config import AutoModeSchema

        s = AutoModeSchema()
        assert s.squint_pwm == 120
        assert s.squint_chance == 0.15
        assert s.squint_hold_min == 1.5
        assert s.squint_hold_max == 4.0
        assert s.squint_after_routine_chance == 0.30

    def test_after_answer_chance_is_global_not_mode_scoped(self):
        """The ask pipeline runs in every mode, so this knob cannot live on
        IdleConfig — it would silently mean different things per mode."""
        from nigel_api.config import NigelConfig

        assert NigelConfig().squint_after_answer_chance == 0.30
        assert not hasattr(IdleConfig(), "squint_after_answer_chance")

    def test_idle_squint_roundtrips_through_conf_file(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        written = IdleConfig(squint_pwm=90, squint_chance=0.5,
                             squint_hold_min=0.5, squint_hold_max=1.0)
        write_idle_conf(written)
        cfg = read_idle_conf()
        assert cfg.squint_pwm == 90
        assert cfg.squint_chance == 0.5
        assert cfg.squint_hold_min == 0.5
        assert cfg.squint_hold_max == 1.0
        assert os.path.exists(os.path.join(tmp, "idle.conf"))

class TestInSpeechBlinkConfig:
    """Knobs for blinking while talking. On NigelConfig, not a mode config —
    the speech path runs in every mode."""

    def test_defaults(self):
        from nigel_api.config import NigelConfig

        cfg = NigelConfig()
        assert cfg.blink_in_speech is True
        assert cfg.blink_gap_min_ms == 600
        assert cfg.blink_gap_spacing_ms == 1500
        assert cfg.blink_in_speech_chance == 0.7
        assert cfg.blink_in_speech_pwm == 150

    def test_disable_switch_is_a_real_bool_not_a_truthy_string(self, monkeypatch):
        """`bool("False")` is True — a config saying the feature is off would
        turn it on. _coerce_conf_value dispatches on the declared type to
        avoid exactly that trap."""
        from nigel_api.config import read_nigel_conf

        # NOTE: read_nigel_conf() reads CONF_FILE, which is bound at import
        # time — redirecting CACHE_DIR alone would leave it reading the real
        # ~/.nigel_cache/nigel.conf.
        tmp = _temp_cache_dir(monkeypatch)
        conf = os.path.join(tmp, "nigel.conf")
        monkeypatch.setattr("nigel_api.config.CONF_FILE", conf)
        with open(conf, "w") as f:
            f.write("blink_in_speech=false\n")
        assert read_nigel_conf().blink_in_speech is False


# ── MtimeCache (generic) ──


class TestMtimeCache:
    """The mtime cache backing read_timeouts() and modes._read_last_activity.

    Tested standalone with a throwaway loader so these don't depend on any
    particular conf schema.
    """

    def test_missing_file_uses_loader_and_caches_the_result(self, tmp_path):
        path = tmp_path / "missing.conf"
        calls = []

        def loader():
            calls.append(1)
            return "default"

        cache = MtimeCache(lambda: str(path), loader)
        assert cache.get() == "default"
        assert cache.get() == "default"
        assert len(calls) == 1, "a still-missing file must not be reloaded on every poll"

    def test_unchanged_file_is_not_reparsed(self, tmp_path):
        path = tmp_path / "f.conf"
        path.write_text("v1")
        os.utime(path, (1_000_000, 1_000_000))
        calls = []

        def loader():
            calls.append(1)
            return path.read_text()

        cache = MtimeCache(lambda: str(path), loader)
        assert cache.get() == "v1"
        assert cache.get() == "v1"
        assert len(calls) == 1

    def test_changed_mtime_triggers_reparse(self, tmp_path):
        path = tmp_path / "f.conf"
        path.write_text("v1")
        os.utime(path, (1_000_000, 1_000_000))
        calls = []

        def loader():
            calls.append(1)
            return path.read_text()

        cache = MtimeCache(lambda: str(path), loader)
        assert cache.get() == "v1"

        path.write_text("v2")
        os.utime(path, (2_000_000, 2_000_000))
        assert cache.get() == "v2"
        assert len(calls) == 2

    def test_replaced_file_new_inode_is_still_detected(self, tmp_path):
        """os.replace() gives the destination a new inode; the cache keys on
        mtime, not inode, so this must still be picked up."""
        path = tmp_path / "f.conf"
        path.write_text("v1")
        os.utime(path, (1_000_000, 1_000_000))
        cache = MtimeCache(lambda: str(path), path.read_text)
        assert cache.get() == "v1"

        staging = tmp_path / "f.conf.tmp"
        staging.write_text("v2")
        os.utime(staging, (2_000_000, 2_000_000))
        os.replace(str(staging), str(path))
        assert cache.get() == "v2"

    def test_deleted_file_falls_back_to_loaders_missing_branch(self, tmp_path):
        path = tmp_path / "f.conf"
        path.write_text("v1")
        os.utime(path, (1_000_000, 1_000_000))

        def loader():
            return path.read_text() if path.exists() else "gone"

        cache = MtimeCache(lambda: str(path), loader)
        assert cache.get() == "v1"
        path.unlink()
        assert cache.get() == "gone"

    def test_invalidate_forces_reparse_even_without_an_mtime_change(self, tmp_path):
        path = tmp_path / "f.conf"
        path.write_text("v1")
        calls = []

        def loader():
            calls.append(1)
            return path.read_text()

        cache = MtimeCache(lambda: str(path), loader)
        assert cache.get() == "v1"
        cache.invalidate()
        assert cache.get() == "v1"
        assert len(calls) == 2, "invalidate() must force a reload on the next get()"


# ── TimeoutsConfig / read_timeouts / write_timeouts ──


def _temp_timeouts_file(monkeypatch):
    """Point TIMEOUTS_FILE at a temp path and give it a fresh cache instance
    so cached state from a different test's temp path can't leak in."""
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(config, "CACHE_DIR", tmp)
    path = os.path.join(tmp, "timeouts.conf")
    monkeypatch.setattr(config, "TIMEOUTS_FILE", path)
    monkeypatch.setattr(
        config, "_timeouts_cache",
        MtimeCache(lambda: config.TIMEOUTS_FILE,
                   lambda: config._read_kv_conf(config.TimeoutsConfig, config.TIMEOUTS_FILE)),
    )
    return path


class TestTimeoutsConfig:
    def test_read_timeouts_returns_a_copy_not_the_cached_singleton(self, monkeypatch):
        """Regression: read_timeouts() used to return _timeouts_cache.get()
        directly. Every other read_* here hands back a freshly-constructed
        model; this one was the odd one out, and a caller doing
        `cfg = read_timeouts(); cfg.idle = x` would have baked the mutation
        into the process-wide cache shared by the 5s timeout loop and
        /nigel/config until the file's mtime next changed."""
        _temp_timeouts_file(monkeypatch)
        cfg = read_timeouts()
        cfg.idle = 999999
        assert read_timeouts().idle == 14400, "mutating a returned config must not poison the cache"
        assert read_timeouts() is not read_timeouts(), "each call must hand back a distinct object"

    def test_missing_file_returns_defaults(self, monkeypatch):
        _temp_timeouts_file(monkeypatch)
        cfg = read_timeouts()
        assert cfg.idle == 14400
        assert cfg.annoying == 1800

    def test_empty_file_returns_defaults(self, monkeypatch):
        path = _temp_timeouts_file(monkeypatch)
        open(path, "w").close()
        cfg = read_timeouts()
        assert cfg.idle == 14400
        assert cfg.annoying == 1800

    def test_write_then_read_round_trip(self, monkeypatch):
        _temp_timeouts_file(monkeypatch)
        write_timeouts(TimeoutsConfig(idle=100, annoying=50))
        cfg = read_timeouts()
        assert cfg.idle == 100
        assert cfg.annoying == 50

    def test_write_then_immediate_read_reflects_the_write(self, monkeypatch):
        """Regression: PUT /nigel/config/timeouts calls write_timeouts() then
        read_timeouts() in the same request. A write-then-read that lands in
        the same mtime tick can't rely on the next stat differing, so
        write_timeouts() must invalidate the cache directly."""
        _temp_timeouts_file(monkeypatch)
        assert read_timeouts().idle == 14400  # warm the cache with defaults
        write_timeouts(TimeoutsConfig(idle=999, annoying=999))
        assert read_timeouts().idle == 999
        assert read_timeouts().annoying == 999

    def test_corrupt_int_line_keeps_default_instead_of_raising(self, monkeypatch):
        """Regression: read_timeouts() used to be an independent parser with
        an unguarded int(v.strip()) — one bad line 500'd /nigel/mode and
        /nigel/config, and spammed the 5s timeout loop with errors."""
        path = _temp_timeouts_file(monkeypatch)
        with open(path, "w") as f:
            f.write("idle=not_a_number\n")
        cfg = read_timeouts()  # must not raise
        assert cfg.idle == 14400
        assert cfg.annoying == 1800

    def test_garbage_line_is_ignored(self, monkeypatch):
        path = _temp_timeouts_file(monkeypatch)
        with open(path, "w") as f:
            f.write("this is not a kv line\nannoying=42\n")
        cfg = read_timeouts()
        assert cfg.annoying == 42
        assert cfg.idle == 14400

    def test_unchanged_file_is_not_reparsed(self, monkeypatch):
        path = _temp_timeouts_file(monkeypatch)
        with open(path, "w") as f:
            f.write("idle=111\n")
        os.utime(path, (1_000_000, 1_000_000))

        calls = []
        real = config._read_kv_conf

        def counting(model_cls, p):
            calls.append(p)
            return real(model_cls, p)

        monkeypatch.setattr(config, "_read_kv_conf", counting)

        assert read_timeouts().idle == 111
        assert read_timeouts().idle == 111
        assert len(calls) == 1, "unchanged timeouts.conf must not be reparsed"

        with open(path, "w") as f:
            f.write("idle=222\n")
        os.utime(path, (2_000_000, 2_000_000))

        assert read_timeouts().idle == 222
        assert len(calls) == 2, "a changed timeouts.conf must be reparsed"


# ── nigel.conf writer format (7f) ──


class TestNigelConfWriterFormat:
    """write_nigel_conf now shares _write_kv_conf with the other three
    writers, which emit `k=v` (no spaces) -- previously write_nigel_conf
    alone emitted `k = v`."""

    def test_writer_emits_unspaced_kv(self, monkeypatch):
        from nigel_api.config import NigelConfig, write_nigel_conf

        tmp = tempfile.mkdtemp()
        monkeypatch.setattr(config, "CACHE_DIR", tmp)
        conf = os.path.join(tmp, "nigel.conf")
        monkeypatch.setattr(config, "CONF_FILE", conf)

        write_nigel_conf(NigelConfig(beak_offset=0.1))
        lines = open(conf).readlines()
        assert lines, "nigel.conf should have been written"
        assert all(" = " not in line for line in lines)
        assert any(line.startswith("beak_offset=0.1") for line in lines)

    def test_reader_still_accepts_the_old_spaced_format(self, monkeypatch):
        """timeouts.conf/idle.conf/annoying.conf/nigel.conf on disk from
        before this change may still use `k = v`; the shared reader must
        keep tolerating it even though no writer produces it anymore."""
        from nigel_api.config import read_nigel_conf

        tmp = tempfile.mkdtemp()
        monkeypatch.setattr(config, "CACHE_DIR", tmp)
        conf = os.path.join(tmp, "nigel.conf")
        monkeypatch.setattr(config, "CONF_FILE", conf)
        with open(conf, "w") as f:
            f.write("beak_offset = 0.42\n")
        assert read_nigel_conf().beak_offset == 0.42


# ── _write_kv_conf makedirs (5b) ──


class TestWriteKvConfMakedirs:
    """_write_kv_conf used to hardcode CACHE_DIR for os.makedirs, so any
    writer whose path lived outside CACHE_DIR (or a nonexistent nested
    subdir of it) would fail with FileNotFoundError. It now derives the
    directory to create from the target path itself."""

    def test_creates_a_not_yet_existing_subdir(self, tmp_path, monkeypatch):
        from nigel_api.config import _write_kv_conf

        # Point CACHE_DIR somewhere unrelated so a pass caused by the old
        # hardcoded os.makedirs(CACHE_DIR) call would not be masked.
        monkeypatch.setattr(config, "CACHE_DIR", str(tmp_path / "unrelated"))

        target_dir = tmp_path / "nested" / "does" / "not" / "exist"
        target = target_dir / "idle.conf"
        assert not target_dir.exists()

        _write_kv_conf(IdleConfig(shift_pwm_min=99), str(target))

        assert target.exists()
        lines = target.read_text().splitlines()
        assert any(line == "shift_pwm_min=99" for line in lines)
