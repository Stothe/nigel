"""Tests for bin/render_cache_wavs.py (content-addressed TTS cache pre-render sweep).

Runs the script as a real subprocess (not imported) so the lock/exit-code
contract and stderr logging are exercised exactly as other tools would see
them. A stub `nigel-voice` (a tiny bash script) stands in for the real
synthesizer: no network, no real TTS engine, just a fake file write plus an
invocation log so tests can assert who got rendered and who didn't.
"""

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

RENDER_SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "render_cache_wavs.py"


def text_hash(text: str) -> str:
    """Must match render_cache_wavs.text_hash exactly: first 16 hex chars
    of sha256(text.encode('utf-8'))."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def make_stub(tmp_path, fail_on=()) -> Path:
    """A fake nigel-voice: appends its text argument to $STUB_LOG (one line
    per invocation), then writes a fake WAV to $NIGEL_VOICE_OUT — unless the
    text is in *fail_on*, in which case it exits 1 without writing anything,
    simulating a synthesis failure.
    """
    stub = tmp_path / "nigel-voice-stub.sh"
    fail_checks = "\n".join(
        f'if [ "$1" = {shq(text)} ]; then exit 1; fi' for text in fail_on
    )
    stub.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$1" >> "$STUB_LOG"\n'
        f"{fail_checks}\n"
        'printf \'RIFFfake\' > "$NIGEL_VOICE_OUT"\n'
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return stub


def shq(s: str) -> str:
    """Single-quote a string for embedding literally in the stub's shell source."""
    return "'" + s.replace("'", "'\\''") + "'"


def run_renderer(cache_dir, stub, tmp_path, extra_args=(), extra_env=None):
    log_path = tmp_path / "stub_invocations.log"
    env = {
        **os.environ,
        "NIGEL_VOICE_BIN": str(stub),
        "STUB_LOG": str(log_path),
        # Point envelope warming at a nonexistent repo so the lazy import
        # fails harmlessly and quickly instead of pulling in the real
        # nigel_api package — envelope warming is best-effort per spec and
        # not under test here.
        "NIGEL_REPO": str(tmp_path / "no-such-repo"),
    }
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        [sys.executable, str(RENDER_SCRIPT), "--cache-dir", str(cache_dir), *extra_args],
        env=env, capture_output=True, text=True, timeout=30,
    )
    invocations = log_path.read_text().splitlines() if log_path.exists() else []
    return result, invocations


class TestRenderSweep:
    def test_renders_missing_entries_from_both_cache_files(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({
            "q1": "Hello world",
            "q2": "path/to/audio.wav",  # already a wav path, not text
        }))
        (cache_dir / "recommend_cache.json").write_text(json.dumps({
            "greeting": ["Hi there", "Howdy"],
            "_shitlist": {"weather": ["It is sunny", "It is rainy"]},
        }))
        stub = make_stub(tmp_path)

        result, invocations = run_renderer(cache_dir, stub, tmp_path)

        assert result.returncode == 0, result.stderr
        live_texts = ["Hello world", "Hi there", "Howdy", "It is sunny", "It is rainy"]
        tts_cache = cache_dir / "tts_cache"
        for text in live_texts:
            h = text_hash(text)
            wav = tts_cache / f"tts_{h}.wav"
            txt = tts_cache / f"tts_{h}.txt"
            assert wav.exists(), f"missing wav for {text!r}"
            assert txt.exists(), f"missing txt sidecar for {text!r}"
            assert txt.read_text() == text  # exact text, no strip/normalization

        # the .wav-suffixed value must never have been treated as text
        skipped_hash = text_hash("path/to/audio.wav")
        assert not (tts_cache / f"tts_{skipped_hash}.wav").exists()
        assert "path/to/audio.wav" not in invocations

        assert sorted(invocations) == sorted(live_texts)

    def test_existing_targets_are_not_rerendered(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({
            "q1": "Already cached text",
            "q2": "Needs rendering",
        }))
        tts_cache = cache_dir / "tts_cache"
        tts_cache.mkdir()
        cached_hash = text_hash("Already cached text")
        (tts_cache / f"tts_{cached_hash}.wav").write_bytes(b"RIFFpretend")
        (tts_cache / f"tts_{cached_hash}.txt").write_text("Already cached text")

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(cache_dir, stub, tmp_path)

        assert result.returncode == 0, result.stderr
        # Only the missing entry should have triggered a nigel-voice call.
        assert invocations == ["Needs rendering"]
        # The pre-existing wav content must be untouched (not overwritten).
        assert (tts_cache / f"tts_{cached_hash}.wav").read_bytes() == b"RIFFpretend"

    def test_dry_run_renders_and_deletes_nothing(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": "Some new text"}))
        tts_cache = cache_dir / "tts_cache"
        tts_cache.mkdir()
        # An orphan set of files that a real (non-dry-run) sweep would prune.
        orphan_hash = "0" * 16
        (tts_cache / f"tts_{orphan_hash}.wav").write_bytes(b"x")
        (tts_cache / f"tts_{orphan_hash}.txt").write_text("orphaned")
        (tts_cache / f"tts_{orphan_hash}.wav.env.json").write_text("{}")

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(cache_dir, stub, tmp_path, extra_args=["--dry-run"])

        assert result.returncode == 0, result.stderr
        assert invocations == []  # nigel-voice never actually invoked

        new_hash = text_hash("Some new text")
        assert not (tts_cache / f"tts_{new_hash}.wav").exists()
        assert not (tts_cache / f"tts_{new_hash}.txt").exists()
        # Orphans survive dry-run untouched.
        assert (tts_cache / f"tts_{orphan_hash}.wav").exists()
        assert (tts_cache / f"tts_{orphan_hash}.txt").exists()
        assert (tts_cache / f"tts_{orphan_hash}.wav.env.json").exists()

    def test_prune_deletes_orphans_and_leaves_live_and_unrelated_files(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        live_text = "Still in the cache"
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": live_text}))
        tts_cache = cache_dir / "tts_cache"
        tts_cache.mkdir()

        live_hash = text_hash(live_text)
        for suffix in (".wav", ".txt"):
            (tts_cache / f"tts_{live_hash}{suffix}").write_text("live")

        orphan_hash = "f" * 16
        orphan_wav = tts_cache / f"tts_{orphan_hash}.wav"
        orphan_txt = tts_cache / f"tts_{orphan_hash}.txt"
        orphan_env = tts_cache / f"tts_{orphan_hash}.wav.env.json"
        for f in (orphan_wav, orphan_txt, orphan_env):
            f.write_text("orphan")

        # A file that merely resembles the pattern but isn't tts_*: must survive.
        unrelated = tts_cache / "notes.txt"
        unrelated.write_text("do not touch")

        stub = make_stub(tmp_path)
        result, _ = run_renderer(cache_dir, stub, tmp_path)

        assert result.returncode == 0, result.stderr
        assert (tts_cache / f"tts_{live_hash}.wav").exists()
        assert (tts_cache / f"tts_{live_hash}.txt").exists()
        assert not orphan_wav.exists()
        assert not orphan_txt.exists()
        assert not orphan_env.exists()
        assert unrelated.exists()
        assert unrelated.read_text() == "do not touch"

    def test_lock_held_by_another_process_exits_0_without_rendering(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": "Locked out text"}))
        tts_cache = cache_dir / "tts_cache"
        tts_cache.mkdir()

        lock_path = tts_cache / ".render.lock"
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            stub = make_stub(tmp_path)
            result, invocations = run_renderer(cache_dir, stub, tmp_path)

            assert result.returncode == 0, result.stderr
            assert invocations == []
            assert "lock" in result.stderr.lower()
            new_hash = text_hash("Locked out text")
            assert not (tts_cache / f"tts_{new_hash}.wav").exists()
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def test_failing_render_does_not_stop_the_sweep(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({
            "q1": "This one fails",
            "q2": "This one succeeds",
        }))
        stub = make_stub(tmp_path, fail_on=["This one fails"])

        result, invocations = run_renderer(cache_dir, stub, tmp_path)

        # Exit 0 even though a render failed — only unusable environment is non-zero.
        assert result.returncode == 0, result.stderr
        assert sorted(invocations) == ["This one fails", "This one succeeds"]

        tts_cache = cache_dir / "tts_cache"
        ok_hash = text_hash("This one succeeds")
        fail_hash = text_hash("This one fails")
        assert (tts_cache / f"tts_{ok_hash}.wav").exists()
        assert (tts_cache / f"tts_{ok_hash}.txt").exists()
        assert not (tts_cache / f"tts_{fail_hash}.wav").exists()
        assert not (tts_cache / f"tts_{fail_hash}.txt").exists()

    def test_missing_cache_dir_exits_nonzero(self, tmp_path):
        missing = tmp_path / "does-not-exist"
        stub = make_stub(tmp_path)
        result, invocations = run_renderer(missing, stub, tmp_path)

        assert result.returncode != 0
        assert invocations == []
