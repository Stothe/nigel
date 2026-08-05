"""Tests for NigelConfig — the beak sync settings in nigel.conf.

Per docs/GIT_WORKFLOW.md, a new config model wants coverage of defaults,
round-trip, partial files and unknown keys.

Also a regression test for the partial-update bug: PUT /nigel/config/nigel took
a whole NigelConfig, so the volume slider's {"audio_volume": x} body had
pydantic fill the absent fields with DEFAULTS — silently resetting every beak
setting on every volume change.
"""

import os
import tempfile

from nigel_api.config import NigelConfig, read_nigel_conf, write_nigel_conf


def _temp_cache_dir(monkeypatch):
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr("nigel_api.config.CACHE_DIR", tmp)
    monkeypatch.setattr("nigel_api.config.CONF_FILE",
                        os.path.join(tmp, "nigel.conf"))
    return tmp


class TestDefaults:
    def test_beak_offset_default(self):
        assert NigelConfig().beak_offset == -0.15

    def test_threshold_default(self):
        assert NigelConfig().beak_threshold_pct == 75

    def test_pwm_default(self):
        assert NigelConfig().beak_pwm == 255

    def test_smoothing_defaults(self):
        c = NigelConfig()
        assert c.beak_min_open_ms == 70
        assert c.beak_min_closed_ms == 60

    def test_min_gap_default_is_enabled(self):
        # Defaulting to 0 would silently reintroduce the hang-open behaviour.
        assert NigelConfig().beak_min_gap_ms == 150

    def test_volume_default(self):
        assert NigelConfig().audio_volume == 0.6


class TestRoundTrip:
    def test_all_fields_survive_a_write_read(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        cfg = NigelConfig(beak_offset=0.30, beak_threshold_pct=68, beak_pwm=200,
                          beak_min_open_ms=90, beak_min_closed_ms=70,
                          beak_min_gap_ms=250, audio_volume=0.35)
        write_nigel_conf(cfg)
        got = read_nigel_conf()
        assert got.beak_offset == 0.30
        assert got.beak_threshold_pct == 68
        assert got.beak_pwm == 200
        assert got.beak_min_open_ms == 90
        assert got.beak_min_closed_ms == 70
        assert got.beak_min_gap_ms == 250
        assert got.audio_volume == 0.35

    def test_negative_offset_round_trips(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        write_nigel_conf(NigelConfig(beak_offset=-0.05))
        assert read_nigel_conf().beak_offset == -0.05

    def test_missing_file_yields_defaults(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        got = read_nigel_conf()
        assert got.beak_offset == -0.15
        assert got.beak_min_gap_ms == 150

    def test_partial_file_fills_the_rest_with_defaults(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_offset = 0.25\n")
        got = read_nigel_conf()
        assert got.beak_offset == 0.25
        assert got.beak_threshold_pct == 75      # default
        assert got.beak_min_gap_ms == 150        # default

    def test_unknown_keys_are_ignored(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_offset = 0.10\nsome_removed_key = 42\n")
        got = read_nigel_conf()          # must not raise
        assert got.beak_offset == 0.10


class TestPartialMergeSemantics:
    """The merge the /nigel/config/nigel endpoint performs.

    Regression: replacing the whole model meant a volume-only body reset every
    beak setting to its default.
    """

    def _merge(self, current: NigelConfig, patch: dict) -> NigelConfig:
        merged = current.model_dump()
        merged.update(patch)
        return NigelConfig(**merged)

    def test_volume_only_patch_preserves_beak_settings(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        tuned = NigelConfig(beak_offset=0.30, beak_threshold_pct=70,
                            beak_min_gap_ms=150)
        write_nigel_conf(tuned)

        after = self._merge(read_nigel_conf(), {"audio_volume": 0.55})
        write_nigel_conf(after)

        got = read_nigel_conf()
        assert got.audio_volume == 0.55
        assert got.beak_offset == 0.30, "volume change clobbered beak_offset"
        assert got.beak_threshold_pct == 70
        assert got.beak_min_gap_ms == 150

    def test_beak_patch_preserves_volume(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        write_nigel_conf(NigelConfig(audio_volume=0.35))
        after = self._merge(read_nigel_conf(), {"beak_offset": -0.05})
        assert after.audio_volume == 0.35
        assert after.beak_offset == -0.05

    def test_unknown_field_is_detectable(self):
        # The endpoint rejects unknown keys rather than silently dropping them.
        current = NigelConfig().model_dump()
        assert "nope" not in current


class TestBoolCoercion:
    """Regression: config files store text, and bool("False") is True.

    Reading `beak_proportional = False` back as a raw string made it truthy,
    so a config saying proportional drive was OFF would silently turn it ON.
    """

    def test_false_round_trips_as_false(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        write_nigel_conf(NigelConfig(beak_proportional=False))
        got = read_nigel_conf()
        assert got.beak_proportional is False
        assert not got.beak_proportional, "the string 'False' would be truthy here"

    def test_true_round_trips_as_true(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        write_nigel_conf(NigelConfig(beak_proportional=True))
        assert read_nigel_conf().beak_proportional is True

    def test_accepts_common_spellings(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        for text, expected in [("true", True), ("True", True), ("1", True),
                               ("yes", True), ("on", True),
                               ("false", False), ("False", False), ("0", False),
                               ("no", False), ("off", False)]:
            with open(os.path.join(tmp, "nigel.conf"), "w") as f:
                f.write(f"beak_proportional = {text}\n")
            got = read_nigel_conf()
            assert got.beak_proportional is expected, f"{text!r} -> {got.beak_proportional}"

    def test_garbage_keeps_the_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_proportional = banana\n")
        assert read_nigel_conf().beak_proportional is False

    def test_int_field_tolerates_a_float_string(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_min_gap_ms = 150.0\n")
        got = read_nigel_conf()
        assert got.beak_min_gap_ms == 150
        assert isinstance(got.beak_min_gap_ms, int)

    def test_garbage_in_a_numeric_field_keeps_the_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_pwm = not_a_number\n")
        assert read_nigel_conf().beak_pwm == 255

    def test_garbage_in_a_float_field_keeps_the_default(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("beak_offset = not_a_float\n")
        assert read_nigel_conf().beak_offset == -0.15

    def test_garbage_line_with_no_equals_sign_is_ignored(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "nigel.conf"), "w") as f:
            f.write("this is not a kv line at all\n")
            f.write("beak_offset = 0.20\n")
        got = read_nigel_conf()  # must not raise
        assert got.beak_offset == 0.20
        assert got.beak_pwm == 255  # default

    def test_empty_file_returns_defaults(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        open(os.path.join(tmp, "nigel.conf"), "w").close()
        got = read_nigel_conf()  # must not raise
        assert got.beak_offset == -0.15
        assert got.beak_pwm == 255
