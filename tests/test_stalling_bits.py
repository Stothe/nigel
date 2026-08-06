"""Tests for bin/stalling_bits.py (coherent stalling-bit selection for the
LLM-wait stall loop).

This runs on the hot path of every LLM stall (bin/ask-bird's play_thinking
SIGKILLs the stall loop the instant the LLM answers), so the one property
that matters above all others is: it must NEVER crash. Every failure mode —
missing manifest, corrupt JSON, empty bit pool, unwritable rotation state —
must degrade to empty output, never a traceback and never a nonzero-from-bug
exit. Most tests below exist to pin exactly that contract.

Both the importable core (build_plan/collect_texts, exercised in-process
with a Random seeded for determinism) and the CLI entry point (exercised as
a real subprocess, matching how bin/ask-bird actually invokes it) are
covered.
"""

import importlib.util
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

BIN_DIR = Path(__file__).resolve().parents[1] / "bin"
SCRIPT = BIN_DIR / "stalling_bits.py"
REAL_MANIFEST = BIN_DIR / "stalling_bits.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("stalling_bits", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


stalling_bits = _load_module()


def write_manifest(tmp_path, data, name="bits.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data))
    return path


def small_manifest() -> dict:
    """Two bits so rotation has something to rotate between, plus enough
    category machinery to exercise keyword matching and opener fallback."""
    return {
        "category_keywords": {
            "rum": ["rum", "mai tai", "daiquiri"],
        },
        "category_openers": {
            "rum": ["Rum opener."],
            "general": ["General opener."],
        },
        "bits": {
            "bit_a": {
                "setup": "Setup A.",
                "fillers": ["Filler A1.", "Filler A2."],
                "closer": "Closer A.",
            },
            "bit_b": {
                "setup": "Setup B.",
                "fillers": ["Filler B1."],
                "closer": "Closer B.",
            },
        },
    }


def set_env(monkeypatch, manifest_path, state_path):
    monkeypatch.setenv("NIGEL_STALLING_BITS", str(manifest_path))
    monkeypatch.setenv("NIGEL_BITS_STATE", str(state_path))


class TestPlanStructure:
    def test_closer_before_any_line_and_opener_present(self, tmp_path, monkeypatch):
        manifest = write_manifest(tmp_path, small_manifest())
        set_env(monkeypatch, manifest, tmp_path / "state")

        plan = stalling_bits.build_plan("what's in a daiquiri", random.Random(0))

        tags = [tag for tag, _ in plan]
        assert tags[0] == "CLOSER"
        assert "OPENER" in tags
        assert tags.index("OPENER") < tags.index("LINE")
        # closer index must precede every LINE index
        first_line = tags.index("LINE")
        assert tags.index("CLOSER") < first_line

    def test_lines_preserve_manifest_order_setup_then_fillers(self, tmp_path, monkeypatch):
        manifest_data = small_manifest()
        # Pin rotation onto bit_a by pre-seeding state with bit_b as "last played".
        manifest = write_manifest(tmp_path, manifest_data)
        state = tmp_path / "state"
        state.write_text("bit_b")
        set_env(monkeypatch, manifest, state)

        plan = stalling_bits.build_plan("random question", random.Random(0))

        lines = [text for tag, text in plan if tag == "LINE"]
        assert lines == ["Setup A.", "Filler A1.", "Filler A2."]


class TestCategoryMatching:
    def test_keyword_hit_is_word_bounded(self, tmp_path, monkeypatch):
        manifest_data = small_manifest()
        manifest_data["category_keywords"] = {"rum": ["rum"]}
        manifest = write_manifest(tmp_path, manifest_data)

        loaded = json.loads(manifest.read_text())
        # "rum" must match a standalone word...
        assert stalling_bits.match_category("what goes with rum", loaded) == "rum"
        # ...but must NOT match inside "rumor".
        assert stalling_bits.match_category("is that a rumor", loaded) == "general"

    def test_multi_word_keyword_matches(self, tmp_path):
        manifest_data = small_manifest()
        loaded = manifest_data
        assert stalling_bits.match_category("what's a good mai tai", loaded) == "rum"

    def test_case_insensitive(self, tmp_path):
        loaded = small_manifest()
        assert stalling_bits.match_category("What's in a DAIQUIRI?", loaded) == "rum"

    def test_no_match_falls_back_to_general(self, tmp_path):
        loaded = small_manifest()
        assert stalling_bits.match_category("what time is it", loaded) == "general"


class TestRotation:
    def test_two_bits_never_repeat_across_consecutive_calls(self, tmp_path, monkeypatch):
        manifest = write_manifest(tmp_path, small_manifest())
        state = tmp_path / "state"
        set_env(monkeypatch, manifest, state)

        first = stalling_bits.build_plan("q1", random.Random(1))
        first_setup = next(text for tag, text in first if tag == "LINE")

        second = stalling_bits.build_plan("q2", random.Random(2))
        second_setup = next(text for tag, text in second if tag == "LINE")

        assert first_setup != second_setup

    def test_single_bit_repeat_is_allowed_not_a_failure(self, tmp_path, monkeypatch):
        manifest_data = small_manifest()
        del manifest_data["bits"]["bit_b"]
        manifest = write_manifest(tmp_path, manifest_data)
        state = tmp_path / "state"
        set_env(monkeypatch, manifest, state)

        first = stalling_bits.build_plan("q1", random.Random(1))
        second = stalling_bits.build_plan("q2", random.Random(2))

        first_setup = next(text for tag, text in first if tag == "LINE")
        second_setup = next(text for tag, text in second if tag == "LINE")
        assert first_setup == second_setup == "Setup A."

    def test_unwritable_state_dir_does_not_crash(self, tmp_path, monkeypatch):
        manifest = write_manifest(tmp_path, small_manifest())
        # A state path whose parent is a FILE (not a dir) makes mkdir/write
        # raise OSError — this must degrade, not propagate.
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        bad_state = blocker / "last_stalling_bit"
        set_env(monkeypatch, manifest, bad_state)

        plan = stalling_bits.build_plan("q1", random.Random(1))

        assert plan  # still produced a plan despite failing to persist state
        lines = [text for tag, text in plan if tag == "LINE"]
        assert lines  # a bit was picked


class TestDegradation:
    def test_missing_manifest_gives_empty_plan(self, tmp_path, monkeypatch):
        set_env(monkeypatch, tmp_path / "does-not-exist.json", tmp_path / "state")
        assert stalling_bits.build_plan("q", random.Random(0)) == []

    def test_corrupt_json_gives_empty_plan(self, tmp_path, monkeypatch):
        manifest = tmp_path / "corrupt.json"
        manifest.write_text("not json{")
        set_env(monkeypatch, manifest, tmp_path / "state")
        assert stalling_bits.build_plan("q", random.Random(0)) == []

    def test_manifest_with_no_bits_gives_empty_plan(self, tmp_path, monkeypatch):
        manifest_data = small_manifest()
        manifest_data["bits"] = {}
        manifest = write_manifest(tmp_path, manifest_data)
        set_env(monkeypatch, manifest, tmp_path / "state")
        assert stalling_bits.build_plan("q", random.Random(0)) == []

    def test_bit_missing_setup_is_skipped_as_candidate(self, tmp_path, monkeypatch):
        manifest_data = small_manifest()
        manifest_data["bits"] = {
            "no_setup": {"fillers": ["irrelevant"], "closer": "irrelevant"},
        }
        manifest = write_manifest(tmp_path, manifest_data)
        set_env(monkeypatch, manifest, tmp_path / "state")
        assert stalling_bits.build_plan("q", random.Random(0)) == []


class TestCollectTexts:
    def test_returns_openers_setups_fillers_closers(self, tmp_path, monkeypatch):
        manifest = write_manifest(tmp_path, small_manifest())
        monkeypatch.setenv("NIGEL_STALLING_BITS", str(manifest))

        texts = stalling_bits.collect_texts()

        expected = {
            "Rum opener.", "General opener.",
            "Setup A.", "Filler A1.", "Filler A2.", "Closer A.",
            "Setup B.", "Filler B1.", "Closer B.",
        }
        assert texts == expected

    def test_missing_manifest_gives_empty_set(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NIGEL_STALLING_BITS", str(tmp_path / "nope.json"))
        assert stalling_bits.collect_texts() == set()


class TestCLI:
    def _env(self, manifest, state, extra=None):
        env = {**os.environ, "NIGEL_STALLING_BITS": str(manifest), "NIGEL_BITS_STATE": str(state)}
        if extra:
            env.update(extra)
        return env

    def test_plan_subcommand_prints_valid_tagged_lines_and_exits_0(self, tmp_path):
        manifest = write_manifest(tmp_path, small_manifest())
        state = tmp_path / "state"

        result = subprocess.run(
            [sys.executable, str(SCRIPT), "plan", "whats", "in", "a", "daiquiri"],
            env=self._env(manifest, state),
            capture_output=True, text=True, timeout=10,
        )

        assert result.returncode == 0, result.stderr
        lines = [l for l in result.stdout.splitlines() if l]
        assert lines, "expected at least one tagged line"
        for line in lines:
            tag, _, text = line.partition("\t")
            assert tag in ("CLOSER", "OPENER", "LINE")
            assert text
        assert lines[0].startswith("CLOSER\t")

    def test_no_args_exits_2(self, tmp_path):
        manifest = write_manifest(tmp_path, small_manifest())
        state = tmp_path / "state"

        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            env=self._env(manifest, state),
            capture_output=True, text=True, timeout=10,
        )

        assert result.returncode == 2
        assert result.stdout == ""


class TestRealManifestIntegrity:
    """Pins the shipped bin/stalling_bits.json's integrity: parses cleanly,
    every bit has the fields build_plan actually needs, and there's always a
    general-category opener fallback available."""

    def test_real_manifest_parses_and_every_bit_is_well_formed(self):
        assert REAL_MANIFEST.exists()
        data = json.loads(REAL_MANIFEST.read_text())
        assert isinstance(data, dict)

        bits = data.get("bits")
        assert isinstance(bits, dict) and bits, "manifest must define at least one bit"
        for bit_id, bit in bits.items():
            assert isinstance(bit.get("setup"), str) and bit["setup"].strip(), \
                f"{bit_id}: setup must be a non-empty string"
            fillers = bit.get("fillers")
            assert isinstance(fillers, list) and len(fillers) >= 1, \
                f"{bit_id}: must have at least one filler"
            assert all(isinstance(f, str) and f.strip() for f in fillers), \
                f"{bit_id}: all fillers must be non-empty strings"
            assert isinstance(bit.get("closer"), str) and bit["closer"].strip(), \
                f"{bit_id}: closer must be a non-empty string"

        openers = data.get("category_openers")
        assert isinstance(openers, dict)
        assert "general" in openers
        assert isinstance(openers["general"], list) and openers["general"]
