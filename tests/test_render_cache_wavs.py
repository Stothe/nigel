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
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

BIN_DIR = Path(__file__).resolve().parents[1] / "bin"
RENDER_SCRIPT = BIN_DIR / "render_cache_wavs.py"
ASK_BIRD = BIN_DIR / "ask-bird"
POOL_SH = BIN_DIR / "pool.sh"
FIXED_PHRASES_MANIFEST = BIN_DIR / "fixed_phrases.json"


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
        # Point the fixed-phrases manifest at a nonexistent file so the repo's
        # real bin/fixed_phrases.json (the script-dir default) doesn't leak
        # extra renders into tests. Fixed-phrase tests override this.
        "NIGEL_FIXED_PHRASES": str(tmp_path / "no-fixed-phrases.json"),
        # Same reasoning for the stalling-bits manifest: point it at a
        # nonexistent file so the repo's real bin/stalling_bits.json doesn't
        # leak extra renders into tests. Stalling-bits tests override this.
        "NIGEL_STALLING_BITS": str(tmp_path / "no-stalling-bits.json"),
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

    def test_orphan_envelope_sidecars_swept_across_cache_root(self, tmp_path):
        """Sidecars (<wav>.env.json) whose WAV is gone must be swept anywhere
        under the cache root — notably wav_cache/, where the pool refresher
        historically deleted evicted WAVs without their sidecars and the
        timestamped filenames are never reused."""
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({}))
        wav_cache = cache_dir / "wav_cache"
        wav_cache.mkdir()

        orphan = wav_cache / "banter_1700000000000.wav.env.json"
        orphan.write_text("{}")
        live_wav = wav_cache / "banter_1700000000001.wav"
        live_wav.write_bytes(b"RIFF")
        live_sidecar = wav_cache / "banter_1700000000001.wav.env.json"
        live_sidecar.write_text("{}")
        # Root-level orphan (e.g. a demo wav's sidecar) is swept too.
        root_orphan = cache_dir / "demo_full.wav.env.json"
        root_orphan.write_text("{}")
        # A non-sidecar json must never match the sweep pattern.
        unrelated = wav_cache / "notes.json"
        unrelated.write_text("do not touch")

        stub = make_stub(tmp_path)
        result, _ = run_renderer(cache_dir, stub, tmp_path)

        assert result.returncode == 0, result.stderr
        assert not orphan.exists()
        assert not root_orphan.exists()
        assert live_wav.exists()
        assert live_sidecar.exists(), "sidecar with a live wav must survive"
        assert unrelated.exists()

    def test_dry_run_keeps_orphan_envelope_sidecars(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({}))
        wav_cache = cache_dir / "wav_cache"
        wav_cache.mkdir()
        orphan = wav_cache / "banter_1700000000000.wav.env.json"
        orphan.write_text("{}")

        stub = make_stub(tmp_path)
        result, _ = run_renderer(cache_dir, stub, tmp_path, extra_args=["--dry-run"])

        assert result.returncode == 0, result.stderr
        assert orphan.exists()
        assert "would remove orphan sidecar" in result.stderr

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


class TestFixedPhrases:
    """Fixed phrases (ask-bird's set_mode lines) live in no cache index, so
    the sweep must learn them from fixed_phrases.json — render them, and never
    prune their stashed WAVs. Regression: before the manifest existed, every
    sweep deleted the mode-flip WAVs speak_cached had stashed, so each mode
    flip re-paid ~3s of synthesis.
    """

    def test_stashed_fixed_phrase_survives_prune_and_is_not_rerendered(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({}))
        tts_cache = cache_dir / "tts_cache"
        tts_cache.mkdir()

        phrase = "Night night."
        manifest = tmp_path / "fixed.json"
        manifest.write_text(json.dumps({"phrases": [phrase]}))

        # Simulate what pool.sh stash_cached_wav leaves behind after a
        # speak_cached miss: the wav plus its .txt sidecar.
        h = text_hash(phrase)
        (tts_cache / f"tts_{h}.wav").write_bytes(b"RIFFstashed")
        (tts_cache / f"tts_{h}.txt").write_text(phrase)

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(
            cache_dir, stub, tmp_path,
            extra_env={"NIGEL_FIXED_PHRASES": str(manifest)})

        assert result.returncode == 0, result.stderr
        assert invocations == []  # already cached — no re-render
        assert (tts_cache / f"tts_{h}.wav").read_bytes() == b"RIFFstashed"
        assert (tts_cache / f"tts_{h}.txt").exists()

    def test_missing_fixed_phrase_is_rendered_by_sweep(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": "Indexed text"}))

        phrase = "Going quiet. Just watching."
        manifest = tmp_path / "fixed.json"
        manifest.write_text(json.dumps({"phrases": [phrase]}))

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(
            cache_dir, stub, tmp_path,
            extra_env={"NIGEL_FIXED_PHRASES": str(manifest)})

        assert result.returncode == 0, result.stderr
        assert sorted(invocations) == sorted(["Indexed text", phrase])
        tts_cache = cache_dir / "tts_cache"
        h = text_hash(phrase)
        assert (tts_cache / f"tts_{h}.wav").exists()
        assert (tts_cache / f"tts_{h}.txt").read_text() == phrase

    def test_default_manifest_is_the_one_next_to_the_script(self, tmp_path):
        """Without NIGEL_FIXED_PHRASES, the renderer must pick up
        bin/fixed_phrases.json colocated with the script — this is the
        deployment contract (both files are cp'd to ~/.local/bin together).
        """
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({}))

        repo_phrases = json.loads(FIXED_PHRASES_MANIFEST.read_text())["phrases"]
        assert repo_phrases  # manifest must not be empty

        stub = make_stub(tmp_path)
        env = {
            **os.environ,
            "NIGEL_VOICE_BIN": str(stub),
            "STUB_LOG": str(tmp_path / "stub_invocations.log"),
            "NIGEL_REPO": str(tmp_path / "no-such-repo"),
            # Not under test here — point it at a nonexistent file so the
            # real bin/stalling_bits.json doesn't leak extra renders in.
            "NIGEL_STALLING_BITS": str(tmp_path / "no-stalling-bits.json"),
        }
        env.pop("NIGEL_FIXED_PHRASES", None)
        result = subprocess.run(
            [sys.executable, str(RENDER_SCRIPT), "--cache-dir", str(cache_dir)],
            env=env, capture_output=True, text=True, timeout=30,
        )
        log = tmp_path / "stub_invocations.log"
        invocations = log.read_text().splitlines() if log.exists() else []

        assert result.returncode == 0, result.stderr
        assert sorted(invocations) == sorted(repo_phrases)

    def test_malformed_manifest_is_nonfatal(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": "Still works"}))

        manifest = tmp_path / "fixed.json"
        manifest.write_text("not json{")

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(
            cache_dir, stub, tmp_path,
            extra_env={"NIGEL_FIXED_PHRASES": str(manifest)})

        assert result.returncode == 0, result.stderr
        assert invocations == ["Still works"]

    def test_manifest_matches_ask_bird_literal_speak_cached_phrases(self):
        """Drift pin: every literal phrase ask-bird hands to speak_cached
        (i.e. hard-coded, not a "$VAR") must be listed in the manifest, or a
        newly added fixed phrase would silently regress to prune-and-repay.
        """
        source = ASK_BIRD.read_text()
        literals = re.findall(r'speak_cached\s+"([^"$]+)"', source)
        assert literals, "expected ask-bird to contain literal speak_cached phrases"

        manifest_phrases = set(json.loads(FIXED_PHRASES_MANIFEST.read_text())["phrases"])
        missing = [p for p in literals if p not in manifest_phrases]
        assert not missing, (
            f"literal speak_cached phrases in bin/ask-bird missing from "
            f"bin/fixed_phrases.json: {missing}")


class TestStallingBits:
    """Stalling-bit lines (openers/setups/fillers/closers from
    bin/stalling_bits.json, via bin/stalling_bits.py's own collect_texts())
    live in no cache index either, so the sweep must learn them through
    collect_stalling_bits() — render them, and never prune their WAVs.
    Mirrors TestFixedPhrases: same shape of regression, different manifest.
    """

    def _manifest(self, tmp_path):
        """A small real-shaped manifest plus the full list of texts it
        should yield (category opener, bit setup, filler, closer)."""
        manifest = tmp_path / "stalling.json"
        manifest.write_text(json.dumps({
            "category_keywords": {},
            "category_openers": {"general": ["Give me a tick..."]},
            "bits": {
                "bit_a": {
                    "setup": "Checking the shelf...",
                    "fillers": ["Still checking..."],
                    "closer": "Found it!",
                },
            },
        }))
        texts = ["Give me a tick...", "Checking the shelf...", "Still checking...", "Found it!"]
        return manifest, texts

    def test_stalling_bit_lines_are_rendered_and_survive_prune(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({}))
        manifest, texts = self._manifest(tmp_path)

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(
            cache_dir, stub, tmp_path,
            extra_env={"NIGEL_STALLING_BITS": str(manifest)})

        assert result.returncode == 0, result.stderr
        assert sorted(invocations) == sorted(texts)

        # If the prune pass (which runs at the end of this same sweep) didn't
        # know these texts were live, it would have deleted them right back
        # out from under the render that just happened.
        tts_cache = cache_dir / "tts_cache"
        for text in texts:
            h = text_hash(text)
            assert (tts_cache / f"tts_{h}.wav").exists(), f"missing wav for {text!r}"
            assert (tts_cache / f"tts_{h}.txt").read_text() == text

    def test_missing_stalling_bits_manifest_degrades_with_warning(self, tmp_path):
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "cache_index.json").write_text(json.dumps({"q1": "Still works"}))

        stub = make_stub(tmp_path)
        result, invocations = run_renderer(
            cache_dir, stub, tmp_path,
            extra_env={"NIGEL_STALLING_BITS": str(tmp_path / "does-not-exist.json")})

        assert result.returncode == 0, result.stderr
        assert invocations == ["Still works"]
        assert "stalling_bits" in result.stderr.lower()


@pytest.mark.skipif(shutil.which("sha256sum") is None,
                    reason="sha256sum not on PATH (pool.sh requires it)")
class TestBashPythonHashContract:
    """The content-addressed path is computed independently by bash
    (pool.sh cached_wav_for) and python (render_cache_wavs.text_hash).
    Run the real bash function and pin the two implementations together —
    a divergence would silently split the cache into never-hitting halves.
    """

    CASES = [
        "Hello world",
        "Right then. Back in business.",
        "It's five o'clock somewhere",           # apostrophe
        "Crème brûlée — «déjà vu» ☺",            # unicode, multibyte utf-8
        "line one\nline two",                     # embedded newline
        "  leading and trailing spaces  ",        # must NOT be trimmed
        "ends.with.dots.but.not.wav",
    ]

    def test_bash_cached_wav_for_matches_python_text_hash(self):
        for text in self.CASES:
            result = subprocess.run(
                ["bash", "-c", 'source "$1" && cached_wav_for "$2"',
                 "bash", str(POOL_SH), text],
                env={**os.environ, "CACHED_TTS_DIR": "/ttsdir"},
                capture_output=True, text=True, timeout=10,
            )
            assert result.returncode == 0, result.stderr
            expected = f"/ttsdir/tts_{text_hash(text)}.wav"
            assert result.stdout.strip() == expected, (
                f"bash/python hash mismatch for {text!r}: "
                f"bash={result.stdout.strip()} python={expected}")
