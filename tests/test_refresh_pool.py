"""Tests for refresh_nigel_pool.py's stale-WAV prune pass and startup guards.

A refresher killed mid-cycle can leave cache entries pointing at deleted WAV
files. prune_stale_wav_entries() runs on every invocation inside the lock and
drops such entries at the data source.

load_config() is guarded (7g): the refresher runs detached via
`nohup ... >/dev/null 2>&1 &`, so an uncaught json.JSONDecodeError from a
corrupt pool_config.json used to vanish without a trace and silently drain
every pool over days.
"""
import importlib.util
import json
import os
import pytest
from pathlib import Path

REFRESH_PATH = Path(__file__).parent.parent / "bin" / "refresh_nigel_pool.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("refresh_nigel_pool", REFRESH_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPruneStaleWavEntries:
    def setup_method(self):
        self.mod = _load_module()

    def test_drops_missing_wav_keeps_existing_wav_and_text(self, tmp_path):
        good = tmp_path / "greeting_1.wav"
        good.write_bytes(b"RIFF")
        cache = {
            "greeting": [str(good), str(tmp_path / "greeting_gone.wav"), "plain text entry"],
        }
        dropped = self.mod.prune_stale_wav_entries(cache)
        assert dropped == 1
        assert cache["greeting"] == [str(good), "plain text entry"]

    def test_prunes_shitlist_pools(self, tmp_path):
        good = tmp_path / "insult_1.wav"
        good.write_bytes(b"RIFF")
        cache = {
            "_shitlist": {
                "mai tai": [str(tmp_path / "insult_gone.wav"), str(good)],
                "daiquiri": ["you call that a daiquiri?"],
            },
        }
        dropped = self.mod.prune_stale_wav_entries(cache)
        assert dropped == 1
        assert cache["_shitlist"]["mai tai"] == [str(good)]
        assert cache["_shitlist"]["daiquiri"] == ["you call that a daiquiri?"]

    def test_relative_wav_looking_text_is_kept(self):
        # A text entry that happens to end in .wav but isn't an absolute path
        # is not treated as a file reference.
        cache = {"trivia": ["the format is called .wav"]}
        assert self.mod.prune_stale_wav_entries(cache) == 0
        assert cache["trivia"] == ["the format is called .wav"]

    def test_clean_cache_returns_zero(self, tmp_path):
        good = tmp_path / "a.wav"
        good.write_bytes(b"RIFF")
        cache = {"pool": [str(good), "text"]}
        assert self.mod.prune_stale_wav_entries(cache) == 0

    def test_non_list_values_untouched(self):
        cache = {"_meta": "some scalar", "weird": 42}
        assert self.mod.prune_stale_wav_entries(cache) == 0
        assert cache == {"_meta": "some scalar", "weird": 42}

    def test_dropped_entry_orphan_sidecar_is_deleted(self, tmp_path):
        """A stale entry's WAV is gone but its envelope sidecar may linger;
        dropping the entry must delete the sidecar too — the timestamped
        filename is never reused, so nothing else would ever clean it up."""
        gone = tmp_path / "greeting_gone.wav"
        orphan_sidecar = tmp_path / "greeting_gone.wav.env.json"
        orphan_sidecar.write_text("{}")
        good = tmp_path / "greeting_1.wav"
        good.write_bytes(b"RIFF")
        live_sidecar = tmp_path / "greeting_1.wav.env.json"
        live_sidecar.write_text("{}")
        cache = {"greeting": [str(good), str(gone)]}

        dropped = self.mod.prune_stale_wav_entries(cache)

        assert dropped == 1
        assert not orphan_sidecar.exists()
        assert live_sidecar.exists(), "live entry's sidecar must survive"

    def test_shitlist_dropped_entry_sidecar_is_deleted(self, tmp_path):
        gone = tmp_path / "insult_gone.wav"
        orphan_sidecar = tmp_path / "insult_gone.wav.env.json"
        orphan_sidecar.write_text("{}")
        cache = {"_shitlist": {"mai tai": [str(gone)]}}

        assert self.mod.prune_stale_wav_entries(cache) == 1
        assert not orphan_sidecar.exists()


class TestCleanupStaleWavSidecar:
    """_cleanup_stale_wav (used-entry eviction and max_size cap overflow)
    must delete the beak-envelope sidecar alongside the WAV."""

    def setup_method(self):
        self.mod = _load_module()

    def test_wav_and_sidecar_both_deleted(self, tmp_path, monkeypatch):
        monkeypatch.setattr(self.mod, "WAV_CACHE_DIR", str(tmp_path))
        wav = tmp_path / "banter_123.wav"
        wav.write_bytes(b"RIFF")
        sidecar = tmp_path / "banter_123.wav.env.json"
        sidecar.write_text("{}")

        self.mod._cleanup_stale_wav(str(wav))

        assert not wav.exists()
        assert not sidecar.exists()

    def test_sidecar_deleted_even_when_wav_already_gone(self, tmp_path, monkeypatch):
        monkeypatch.setattr(self.mod, "WAV_CACHE_DIR", str(tmp_path))
        sidecar = tmp_path / "banter_456.wav.env.json"
        sidecar.write_text("{}")

        self.mod._cleanup_stale_wav(str(tmp_path / "banter_456.wav"))

        assert not sidecar.exists()

    def test_text_entry_is_untouched(self, tmp_path, monkeypatch):
        monkeypatch.setattr(self.mod, "WAV_CACHE_DIR", str(tmp_path))
        # Must not raise or delete anything for non-path entries.
        self.mod._cleanup_stale_wav("plain text entry")
        self.mod._cleanup_stale_wav(None)

    def test_paths_outside_wav_cache_dir_are_untouched(self, tmp_path, monkeypatch):
        monkeypatch.setattr(self.mod, "WAV_CACHE_DIR", str(tmp_path / "wav_cache"))
        outside = tmp_path / "elsewhere.wav"
        outside.write_bytes(b"RIFF")
        outside_sidecar = tmp_path / "elsewhere.wav.env.json"
        outside_sidecar.write_text("{}")

        self.mod._cleanup_stale_wav(str(outside))

        assert outside.exists()
        assert outside_sidecar.exists()


class TestMainPrunesEvenWithoutRefresh:
    """main() must persist prune results even when refresh_pool early-returns
    (unknown pool name / static pool), since that path skips save_cache()."""

    def test_prune_saved_when_pool_has_no_config(self, tmp_path, monkeypatch):
        mod = _load_module()
        cache_file = tmp_path / "recommend_cache.json"
        config_file = tmp_path / "pool_config.json"
        cache_file.write_text(json.dumps({
            "greeting": [str(tmp_path / "gone.wav"), "hello there"],
        }))
        config_file.write_text(json.dumps({"pools": {}}))

        monkeypatch.setattr(mod, "CACHE_FILE", str(cache_file))
        monkeypatch.setattr(mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(mod, "LOCK_FILE", str(cache_file) + ".lock")
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        monkeypatch.setattr(mod.sys, "argv", ["refresh_nigel_pool.py", "greeting", "0"])

        mod.main()

        saved = json.loads(cache_file.read_text())
        assert saved["greeting"] == ["hello there"]


class TestIdentityEviction:
    """Identity-based eviction: the caller passes the used entry's exact
    VALUE (--used-entry); the refresher find-and-pops the matching entry
    under the lock. Indices captured at read time go stale the moment a
    concurrent refresher pops an earlier entry — the positional pop then
    evicted the WRONG entry (used line repeats, unused entry's WAV deleted).
    """

    def _setup(self, tmp_path, monkeypatch, cache, pools=None):
        mod = _load_module()
        cache_file = tmp_path / "recommend_cache.json"
        config_file = tmp_path / "pool_config.json"
        cache_file.write_text(json.dumps(cache))
        config_file.write_text(json.dumps({
            "pools": pools if pools is not None else {"banter": {"max_size": 9}},
            "shitlist_config": {"max_size": 9},
        }))
        monkeypatch.setattr(mod, "CACHE_FILE", str(cache_file))
        monkeypatch.setattr(mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(mod, "LOCK_FILE", str(cache_file) + ".lock")
        monkeypatch.setattr(mod, "WAV_CACHE_DIR", str(tmp_path))
        monkeypatch.setattr(mod.time, "sleep", lambda s: None)
        return mod, cache_file

    def _run(self, mod, monkeypatch, *args):
        monkeypatch.setattr(mod.sys, "argv", ["refresh_nigel_pool.py", *args])
        mod.main()

    def _wav(self, tmp_path, name):
        p = tmp_path / name
        p.write_bytes(b"RIFF")
        return str(p)

    def test_staggered_evictions_with_concurrent_mutation(
            self, tmp_path, monkeypatch):
        """Two callers snapshot the same 3-entry pool; between their
        evictions a concurrent writer appends an entry. Both evictions must
        remove exactly the entries those callers used.

        This scenario DISCRIMINATES identity from positional eviction: with
        the callers' snapshot indices (a=0, b=1), a positional second pop
        lands on the shifted pool [b, c, d] at index 1 and evicts c — the
        unused entry's WAV is deleted and b lingers to repeat, giving
        [b, d] instead of [c, d]. (An insert-at-front mutation would cancel
        the shift and let a positional implementation pass — do not
        "simplify" this back.)"""
        a = self._wav(tmp_path, "banter_1.wav")
        b = self._wav(tmp_path, "banter_2.wav")
        c = self._wav(tmp_path, "banter_3.wav")
        mod, cache_file = self._setup(tmp_path, monkeypatch, {"banter": [a, b, c]})

        # Caller 1 (used a) and caller 2 (used b) both captured identities
        # against the [a, b, c] snapshot. Caller 1's refresh lands first.
        self._run(mod, monkeypatch, "banter", "--used-entry", a)

        # Concurrent mutation: another writer appends a fresh entry.
        d = self._wav(tmp_path, "banter_4.wav")
        mutated = json.loads(cache_file.read_text())
        mutated["banter"].append(d)
        cache_file.write_text(json.dumps(mutated))

        # Caller 2's refresh lands second, with its stale-snapshot identity.
        self._run(mod, monkeypatch, "banter", "--used-entry", b)

        saved = json.loads(cache_file.read_text())
        assert saved["banter"] == [c, d]
        assert not os.path.exists(a), "used entry a's WAV must be deleted"
        assert not os.path.exists(b), "used entry b's WAV must be deleted"
        assert os.path.exists(c), "unused entry c's WAV must survive"
        assert os.path.exists(d), "concurrently added entry d's WAV must survive"

    def test_missing_entry_eviction_is_noop(self, tmp_path, monkeypatch):
        a = self._wav(tmp_path, "banter_1.wav")
        b = self._wav(tmp_path, "banter_2.wav")
        mod, cache_file = self._setup(tmp_path, monkeypatch, {"banter": [a, b]})

        self._run(mod, monkeypatch, "banter", "--used-entry",
                  str(tmp_path / "banter_gone.wav"))

        saved = json.loads(cache_file.read_text())
        assert saved["banter"] == [a, b]
        assert os.path.exists(a) and os.path.exists(b)

    def test_shitlist_pool_evicts_by_identity(self, tmp_path, monkeypatch):
        cache = {"_shitlist": {"mai tai": ["weak pour", "no orgeat, no dice"]}}
        mod, cache_file = self._setup(tmp_path, monkeypatch, cache)

        self._run(mod, monkeypatch, "shitlist:mai tai",
                  "--used-entry", "weak pour")

        saved = json.loads(cache_file.read_text())
        assert saved["_shitlist"]["mai tai"] == ["no orgeat, no dice"]

    def test_duplicate_text_evicts_single_occurrence(self, tmp_path, monkeypatch):
        mod, cache_file = self._setup(
            tmp_path, monkeypatch, {"banter": ["polly", "polly", "squawk"]})

        self._run(mod, monkeypatch, "banter", "--used-entry", "polly")

        saved = json.loads(cache_file.read_text())
        assert saved["banter"] == ["polly", "squawk"]

    def test_legacy_index_form_still_evicts_by_position(
            self, tmp_path, monkeypatch):
        """Deprecated fallback: an old caller (mixed deploy window)
        passing a bare integer index must keep today's behavior rather
        than crashing or silently no-opping."""
        mod, cache_file = self._setup(
            tmp_path, monkeypatch, {"banter": ["a", "b", "c"]})

        self._run(mod, monkeypatch, "banter", "1")

        saved = json.loads(cache_file.read_text())
        assert saved["banter"] == ["a", "c"]

    def test_bare_non_integer_arg_is_treated_as_identity(
            self, tmp_path, monkeypatch):
        mod, cache_file = self._setup(
            tmp_path, monkeypatch, {"banter": ["a", "b", "c"]})

        self._run(mod, monkeypatch, "banter", "b")

        saved = json.loads(cache_file.read_text())
        assert saved["banter"] == ["a", "c"]

    def test_parse_used_arg_forms(self):
        mod = _load_module()
        assert mod.parse_used_arg(["pool"]) == (None, -1)
        assert mod.parse_used_arg(["pool", "3"]) == (None, 3)
        assert mod.parse_used_arg(["pool", "--used-entry", "3"]) == ("3", -1)
        assert mod.parse_used_arg(["pool", "some text"]) == ("some text", -1)
        # Flag with no value: no eviction, never a crash under nohup.
        assert mod.parse_used_arg(["pool", "--used-entry"]) == (None, -1)


class TestLoadConfigGuard:
    """load_config() must fail loudly (log + non-zero exit) instead of
    letting an uncaught exception vanish under nohup."""

    def setup_method(self):
        self.mod = _load_module()

    def test_valid_config_loads_normally(self, tmp_path, monkeypatch):
        config_file = tmp_path / "pool_config.json"
        config_file.write_text(json.dumps({"pools": {"greeting": {}}}))
        monkeypatch.setattr(self.mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(self.mod, "LOG_FILE", str(tmp_path / "refresh.log"))

        assert self.mod.load_config() == {"pools": {"greeting": {}}}

    def test_corrupt_json_exits_nonzero_and_logs(self, tmp_path, monkeypatch):
        config_file = tmp_path / "pool_config.json"
        config_file.write_text("{not valid json")
        log_file = tmp_path / "refresh.log"
        monkeypatch.setattr(self.mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(self.mod, "LOG_FILE", str(log_file))

        with pytest.raises(SystemExit) as exc_info:
            self.mod.load_config()
        assert exc_info.value.code, "must exit non-zero, not None/0"

        assert log_file.exists()
        logged = log_file.read_text()
        assert str(config_file) in logged

    def test_missing_config_file_exits_nonzero_and_logs(self, tmp_path, monkeypatch):
        config_file = tmp_path / "does_not_exist.json"
        log_file = tmp_path / "refresh.log"
        monkeypatch.setattr(self.mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(self.mod, "LOG_FILE", str(log_file))

        with pytest.raises(SystemExit) as exc_info:
            self.mod.load_config()
        assert exc_info.value.code

        assert log_file.exists()

    def test_log_file_directory_is_created_if_missing(self, tmp_path, monkeypatch):
        config_file = tmp_path / "pool_config.json"
        config_file.write_text("not json")
        log_file = tmp_path / "nested" / "dir" / "refresh.log"
        monkeypatch.setattr(self.mod, "CONFIG_FILE", str(config_file))
        monkeypatch.setattr(self.mod, "LOG_FILE", str(log_file))

        with pytest.raises(SystemExit):
            self.mod.load_config()
        assert log_file.exists()
