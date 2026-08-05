"""Tests for nigel_api.modes — the shared timeouts reader (7c), the
corruption guard it inherits from config._read_kv_conf (7b), and the
mtime-cached activity-file reads (7d).
"""

import asyncio
import os
import tempfile

import nigel_api.config as config
import nigel_api.modes as modes
from nigel_api.config import MtimeCache
from nigel_api.modes import DEFAULT_TIMEOUTS, ModeManager


def _temp_cache_dir(monkeypatch):
    """Point modes.py's and config.py's file constants at a temp dir, with
    fresh cache instances so a previous test's (different-path) cached state
    can't leak in.
    """
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(modes, "CACHE_DIR", tmp)
    monkeypatch.setattr(modes, "MODE_FILE", os.path.join(tmp, "mode"))
    monkeypatch.setattr(modes, "ACTIVITY_FILE", os.path.join(tmp, "mode_last_activity"))
    monkeypatch.setattr(config, "CACHE_DIR", tmp)
    monkeypatch.setattr(config, "TIMEOUTS_FILE", os.path.join(tmp, "timeouts.conf"))
    monkeypatch.setattr(
        config, "_timeouts_cache",
        MtimeCache(lambda: config.TIMEOUTS_FILE,
                   lambda: config._read_kv_conf(config.TimeoutsConfig, config.TIMEOUTS_FILE)),
    )
    monkeypatch.setattr(
        modes, "_activity_cache",
        MtimeCache(lambda: modes.ACTIVITY_FILE, modes._load_last_activity),
    )
    return tmp


# ── modes._read_timeouts (shared reader + 'auto' preserved) ──


class TestReadTimeouts:
    def test_defaults_match_default_timeouts_including_auto(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        assert modes._read_timeouts() == DEFAULT_TIMEOUTS

    def test_idle_and_annoying_override_from_file(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "timeouts.conf"), "w") as f:
            f.write("idle=100\nannoying=50\n")
        timeouts = modes._read_timeouts()
        assert timeouts["idle"] == 100
        assert timeouts["annoying"] == 50

    def test_auto_keeps_its_default_since_timeoutsconfig_has_no_such_field(self, monkeypatch):
        """'auto' isn't modeled on config.TimeoutsConfig (it isn't exposed by
        PUT /nigel/config/timeouts either), so it can't be overridden via the
        shared reader -- it always falls back to DEFAULT_TIMEOUTS['auto']."""
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "timeouts.conf"), "w") as f:
            f.write("idle=100\nauto=999\n")
        timeouts = modes._read_timeouts()
        assert timeouts["idle"] == 100
        assert timeouts["auto"] == 1800

    def test_corrupt_int_line_keeps_defaults_instead_of_raising(self, monkeypatch):
        """Regression: modes.py used to have its own private parser with an
        unguarded `int(v.strip())` -- one bad line 500'd /nigel/mode and
        spammed the 5s timeout-check loop with errors. It now shares
        config.read_timeouts()'s guarded reader."""
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "timeouts.conf"), "w") as f:
            f.write("idle=not_a_number\n")
        timeouts = modes._read_timeouts()  # must not raise
        assert timeouts["idle"] == 14400
        assert timeouts["annoying"] == 1800

    def test_garbage_line_is_ignored(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "timeouts.conf"), "w") as f:
            f.write("this is not a kv line\nannoying=77\n")
        timeouts = modes._read_timeouts()
        assert timeouts["annoying"] == 77
        assert timeouts["idle"] == 14400

    def test_empty_file_returns_defaults(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        open(os.path.join(tmp, "timeouts.conf"), "w").close()
        assert modes._read_timeouts() == DEFAULT_TIMEOUTS


# ── modes._read_last_activity mtime cache ──


class TestActivityMtimeCache:
    def test_missing_file_reads_none(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        assert modes._read_last_activity() is None

    def test_written_value_reads_back(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        modes._write_last_activity()
        val = modes._read_last_activity()
        assert isinstance(val, float)

    def test_unchanged_file_is_not_reread(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "mode_last_activity")
        with open(path, "w") as f:
            f.write("1000\n")
        os.utime(path, (1_000_000, 1_000_000))

        calls = []
        real = modes._load_last_activity

        def counting():
            calls.append(1)
            return real()

        monkeypatch.setattr(modes, "_activity_cache",
                             MtimeCache(lambda: modes.ACTIVITY_FILE, counting))

        assert modes._read_last_activity() == 1000.0
        assert modes._read_last_activity() == 1000.0
        assert len(calls) == 1, "unchanged mode_last_activity must not be reread"

        with open(path, "w") as f:
            f.write("2000\n")
        os.utime(path, (2_000_000, 2_000_000))

        assert modes._read_last_activity() == 2000.0
        assert len(calls) == 2, "a changed mode_last_activity must be reread"

    def test_write_invalidates_cache_for_a_same_process_read(self, monkeypatch):
        """Regression: ModeManager.set_mode() writes the activity file and
        then immediately calls get_state(), which reads it right back. A
        write-then-read that lands in the same mtime tick can't rely on the
        next stat differing, so _write_last_activity() must invalidate the
        cache directly rather than only relying on mtime polling."""
        _temp_cache_dir(monkeypatch)
        assert modes._read_last_activity() is None  # warm the cache (file absent)
        modes._write_last_activity()
        assert modes._read_last_activity() is not None

    def test_deleted_activity_file_falls_back_to_none(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        modes._write_last_activity()
        assert modes._read_last_activity() is not None
        os.remove(os.path.join(tmp, "mode_last_activity"))
        assert modes._read_last_activity() is None

    def test_replaced_activity_file_new_inode_is_still_detected(self, monkeypatch):
        tmp = _temp_cache_dir(monkeypatch)
        path = os.path.join(tmp, "mode_last_activity")
        with open(path, "w") as f:
            f.write("1000\n")
        os.utime(path, (1_000_000, 1_000_000))
        assert modes._read_last_activity() == 1000.0

        staging = path + ".tmp"
        with open(staging, "w") as f:
            f.write("2000\n")
        os.utime(staging, (2_000_000, 2_000_000))
        os.replace(staging, path)
        assert modes._read_last_activity() == 2000.0


# ── ModeManager.get_state end-to-end ──


class TestModeManagerGetState:
    def test_get_state_survives_corrupt_timeouts_conf(self, monkeypatch):
        """The actual regression this closes: a corrupt timeouts.conf used
        to raise out of ModeManager.get_state(), which is what backs
        /nigel/mode and /nigel/config, and is polled every 5s."""
        tmp = _temp_cache_dir(monkeypatch)
        with open(os.path.join(tmp, "mode"), "w") as f:
            f.write("idle\n")
        with open(os.path.join(tmp, "timeouts.conf"), "w") as f:
            f.write("idle=not_a_number\n")

        mgr = ModeManager()
        state = asyncio.run(mgr.get_state())  # must not raise
        assert state.mode == "idle"
        assert state.time_remaining == DEFAULT_TIMEOUTS["idle"]

    def test_set_mode_then_get_state_sees_fresh_activity_immediately(self, monkeypatch):
        _temp_cache_dir(monkeypatch)
        mgr = ModeManager()
        state = asyncio.run(mgr.set_mode("idle"))
        assert state.mode == "idle"
        assert state.time_remaining == DEFAULT_TIMEOUTS["idle"]
        assert state.fallback == "awake"
