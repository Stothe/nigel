"""Tests for bin/draft_stalling_bits.py (curation pipeline for stalling bits).

Nothing enters bin/stalling_bits.json unreviewed (see
docs/superpowers/specs/2026-08-06-stalling-bits-design.md, "Refresh
pipeline"): `draft` only ever writes stalling_bits_candidates.json, and only
`approve` moves anything into the real manifest. The real `claude` CLI is
never invoked here — extract/validate/merge are pure functions exercised
directly, and the CLI-invoking boundary (invoke_claude_cli) is monkeypatched
out for the end-to-end `draft` subcommand test.
"""

import json
import sys
from pathlib import Path

import pytest

BIN_DIR = Path(__file__).resolve().parents[1] / "bin"
SCRIPT = BIN_DIR / "draft_stalling_bits.py"

sys.path.insert(0, str(BIN_DIR))
import draft_stalling_bits as dsb  # noqa: E402


VALID_BIT = {
    "setup": "Let me check the tide charts...",
    "fillers": [
        "The tide's coming in sideways today.",
        "That can't be right. Checking again.",
    ],
    "closer": "Tide's turned — here we go!",
}


# ---------------------------------------------------------------------------
# extract_json_object
# ---------------------------------------------------------------------------

class TestExtractJsonObject:
    def test_plain_json(self):
        text = '{"a": {"setup": "x"}}'
        assert dsb.extract_json_object(text) == {"a": {"setup": "x"}}

    def test_fenced_json(self):
        text = 'Sure, here you go:\n```json\n{"a": {"setup": "x"}}\n```\nHope that helps!'
        assert dsb.extract_json_object(text) == {"a": {"setup": "x"}}

    def test_fenced_json_no_language_tag(self):
        text = '```\n{"a": 1}\n```'
        assert dsb.extract_json_object(text) == {"a": 1}

    def test_leading_trailing_prose_unfenced(self):
        text = 'Here is the object: {"a": 1} — enjoy!'
        assert dsb.extract_json_object(text) == {"a": 1}

    def test_empty_output_raises(self):
        with pytest.raises(ValueError):
            dsb.extract_json_object("")

    def test_no_object_raises(self):
        with pytest.raises(ValueError):
            dsb.extract_json_object("no json here at all")

    def test_malformed_json_raises(self):
        with pytest.raises(ValueError):
            dsb.extract_json_object("{not: valid json,}")

    def test_non_object_top_level_raises(self):
        with pytest.raises(ValueError):
            dsb.extract_json_object("[1, 2, 3]")


# ---------------------------------------------------------------------------
# validate_bit / validate_candidates
# ---------------------------------------------------------------------------

class TestValidateBit:
    def test_valid_bit_passes(self):
        assert dsb.validate_bit("tide_charts", VALID_BIT, set()) == ""

    def test_missing_setup(self):
        bit = dict(VALID_BIT)
        del bit["setup"]
        assert "setup" in dsb.validate_bit("x", bit, set())

    def test_empty_setup(self):
        bit = {**VALID_BIT, "setup": "   "}
        assert "setup" in dsb.validate_bit("x", bit, set())

    def test_too_few_fillers(self):
        bit = {**VALID_BIT, "fillers": ["only one"]}
        assert "fillers" in dsb.validate_bit("x", bit, set())

    def test_too_many_fillers(self):
        bit = {**VALID_BIT, "fillers": ["a", "b", "c", "d", "e"]}
        assert "fillers" in dsb.validate_bit("x", bit, set())

    def test_fillers_not_a_list(self):
        bit = {**VALID_BIT, "fillers": "not a list"}
        assert "fillers" in dsb.validate_bit("x", bit, set())

    def test_filler_wrong_type_in_list(self):
        bit = {**VALID_BIT, "fillers": ["ok", 123]}
        assert "fillers" in dsb.validate_bit("x", bit, set())

    def test_missing_closer(self):
        bit = dict(VALID_BIT)
        del bit["closer"]
        assert "closer" in dsb.validate_bit("x", bit, set())

    def test_empty_closer(self):
        bit = {**VALID_BIT, "closer": ""}
        assert "closer" in dsb.validate_bit("x", bit, set())

    def test_duplicate_id_rejected(self):
        reason = dsb.validate_bit("existing_id", VALID_BIT, {"existing_id"})
        assert "existing_id" in reason
        assert "already exists" in reason

    def test_empty_bit_id_rejected(self):
        assert dsb.validate_bit("", VALID_BIT, set()) != ""

    def test_bit_not_a_dict(self):
        assert dsb.validate_bit("x", "not a dict", set()) != ""


class TestValidateCandidates:
    def test_splits_valid_and_rejected(self):
        raw = {
            "good_bit": VALID_BIT,
            "bad_bit": {"setup": "x", "fillers": [], "closer": "y"},
        }
        valid, rejected = dsb.validate_candidates(raw, existing_ids=set())
        assert list(valid.keys()) == ["good_bit"]
        assert len(rejected) == 1
        assert rejected[0][0] == "bad_bit"

    def test_all_valid(self):
        raw = {"a": VALID_BIT, "b": {**VALID_BIT, "setup": "different setup"}}
        valid, rejected = dsb.validate_candidates(raw, existing_ids=set())
        assert set(valid) == {"a", "b"}
        assert rejected == []

    def test_existing_ids_reject_collisions(self):
        raw = {"taken": VALID_BIT}
        valid, rejected = dsb.validate_candidates(raw, existing_ids={"taken"})
        assert valid == {}
        assert rejected[0][0] == "taken"


# ---------------------------------------------------------------------------
# merge_candidates
# ---------------------------------------------------------------------------

class TestMergeCandidates:
    def test_merges_disjoint(self):
        existing = {"a": VALID_BIT}
        new = {"b": VALID_BIT}
        merged, added, skipped = dsb.merge_candidates(existing, new)
        assert set(merged) == {"a", "b"}
        assert added == ["b"]
        assert skipped == []

    def test_existing_wins_on_collision(self):
        old_bit = {**VALID_BIT, "closer": "OLD"}
        new_bit = {**VALID_BIT, "closer": "NEW"}
        merged, added, skipped = dsb.merge_candidates({"a": old_bit}, {"a": new_bit})
        assert merged["a"]["closer"] == "OLD"
        assert added == []
        assert skipped == ["a"]

    def test_empty_existing(self):
        merged, added, skipped = dsb.merge_candidates({}, {"a": VALID_BIT})
        assert merged == {"a": VALID_BIT}
        assert added == ["a"]


# ---------------------------------------------------------------------------
# build_prompt — light sanity checks, not a snapshot test.
# ---------------------------------------------------------------------------

class TestBuildPrompt:
    def test_includes_count_and_examples(self):
        prompt = dsb.build_prompt({"existing_bit": VALID_BIT}, 5)
        assert "5" in prompt
        assert "existing_bit" in prompt
        assert "Nigel" in prompt

    def test_empty_examples_still_builds(self):
        prompt = dsb.build_prompt({}, 3)
        assert "3" in prompt


# ---------------------------------------------------------------------------
# CLI subcommands, run through main() as in-process calls against tmp files
# via env-var overrides (NIGEL_STALLING_BITS). draft's claude-CLI boundary
# (invoke_claude_cli) is monkeypatched so no real subprocess/network call
# happens.
# ---------------------------------------------------------------------------

def _manifest(bits=None):
    return {
        "bits_version": 1,
        "category_keywords": {},
        "category_openers": {"general": ["Hmm..."]},
        "bits": bits or {},
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    manifest_path = tmp_path / "stalling_bits.json"
    manifest_path.write_text(json.dumps(_manifest()))
    monkeypatch.setenv("NIGEL_STALLING_BITS", str(manifest_path))
    return {
        "manifest": manifest_path,
        "candidates": tmp_path / "stalling_bits_candidates.json",
    }


class TestCmdDraft:
    def test_draft_writes_candidates(self, env, monkeypatch, capsys):
        fake_output = (
            "```json\n"
            + json.dumps({"new_bit": VALID_BIT})
            + "\n```"
        )
        monkeypatch.setattr(dsb, "invoke_claude_cli", lambda prompt, timeout=120: fake_output)

        rc = dsb.main(["draft", "--count", "1"])
        assert rc == 0

        candidates = json.loads(env["candidates"].read_text())
        assert candidates == {"new_bit": VALID_BIT}

        out = capsys.readouterr().out
        assert "new_bit" in out

    def test_draft_rejects_duplicate_of_approved_id(self, env, monkeypatch, capsys):
        env["manifest"].write_text(json.dumps(_manifest({"tide_charts": VALID_BIT})))
        fake_output = json.dumps({"tide_charts": VALID_BIT})
        monkeypatch.setattr(dsb, "invoke_claude_cli", lambda prompt, timeout=120: fake_output)

        rc = dsb.main(["draft"])
        assert rc == 1
        assert not env["candidates"].exists()

    def test_draft_merges_with_existing_candidates(self, env, monkeypatch):
        env["candidates"].write_text(json.dumps({"old_bit": VALID_BIT}))
        fake_output = json.dumps({"fresh_bit": {**VALID_BIT, "setup": "A new setup line"}})
        monkeypatch.setattr(dsb, "invoke_claude_cli", lambda prompt, timeout=120: fake_output)

        rc = dsb.main(["draft"])
        assert rc == 0

        candidates = json.loads(env["candidates"].read_text())
        assert set(candidates) == {"old_bit", "fresh_bit"}

    def test_draft_cli_failure_is_nonzero_and_no_write(self, env, monkeypatch):
        def boom(prompt, timeout=120):
            raise RuntimeError("claude CLI not found on PATH")
        monkeypatch.setattr(dsb, "invoke_claude_cli", boom)

        rc = dsb.main(["draft"])
        assert rc != 0
        assert not env["candidates"].exists()
        # Manifest must be untouched.
        assert json.loads(env["manifest"].read_text()) == _manifest()

    def test_draft_never_touches_manifest(self, env, monkeypatch):
        before = env["manifest"].read_text()
        fake_output = json.dumps({"new_bit": VALID_BIT})
        monkeypatch.setattr(dsb, "invoke_claude_cli", lambda prompt, timeout=120: fake_output)

        dsb.main(["draft"])
        assert env["manifest"].read_text() == before


class TestCmdReview:
    def test_review_prints_candidates(self, env, capsys):
        env["candidates"].write_text(json.dumps({"tide_charts": VALID_BIT}))
        rc = dsb.main(["review"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "tide_charts" in out
        assert VALID_BIT["setup"] in out
        assert VALID_BIT["closer"] in out

    def test_review_no_candidates(self, env, capsys):
        rc = dsb.main(["review"])
        assert rc == 0
        assert "no candidates" in capsys.readouterr().out


class TestCmdApprove:
    def test_approve_moves_bit(self, env):
        env["candidates"].write_text(json.dumps({"tide_charts": VALID_BIT}))
        rc = dsb.main(["approve", "tide_charts"])
        assert rc == 0

        manifest = json.loads(env["manifest"].read_text())
        assert manifest["bits"]["tide_charts"] == VALID_BIT

        candidates = json.loads(env["candidates"].read_text())
        assert "tide_charts" not in candidates

    def test_approve_refuses_collision(self, env):
        env["manifest"].write_text(json.dumps(_manifest({"tide_charts": VALID_BIT})))
        other_bit = {**VALID_BIT, "closer": "different"}
        env["candidates"].write_text(json.dumps({"tide_charts": other_bit}))

        rc = dsb.main(["approve", "tide_charts"])
        assert rc != 0

        # Original bit must be untouched, candidate must remain.
        manifest = json.loads(env["manifest"].read_text())
        assert manifest["bits"]["tide_charts"] == VALID_BIT
        candidates = json.loads(env["candidates"].read_text())
        assert candidates["tide_charts"] == other_bit

    def test_approve_missing_id_fails(self, env):
        rc = dsb.main(["approve", "does_not_exist"])
        assert rc != 0

    def test_approve_multiple_ids(self, env):
        env["candidates"].write_text(json.dumps({
            "bit_a": VALID_BIT,
            "bit_b": {**VALID_BIT, "setup": "Another setup"},
        }))
        rc = dsb.main(["approve", "bit_a,bit_b"])
        assert rc == 0
        manifest = json.loads(env["manifest"].read_text())
        assert set(manifest["bits"]) == {"bit_a", "bit_b"}

    def test_approve_preserves_key_order(self, env):
        env["manifest"].write_text(json.dumps(_manifest({"first_bit": VALID_BIT})))
        env["candidates"].write_text(json.dumps({"second_bit": VALID_BIT}))
        dsb.main(["approve", "second_bit"])

        text = env["manifest"].read_text()
        assert text.index('"first_bit"') < text.index('"second_bit"')


class TestCmdReject:
    def test_reject_removes(self, env):
        env["candidates"].write_text(json.dumps({
            "keep_me": VALID_BIT,
            "drop_me": VALID_BIT,
        }))
        rc = dsb.main(["reject", "drop_me"])
        assert rc == 0

        candidates = json.loads(env["candidates"].read_text())
        assert set(candidates) == {"keep_me"}

    def test_reject_multiple_ids(self, env):
        env["candidates"].write_text(json.dumps({
            "a": VALID_BIT, "b": VALID_BIT, "c": VALID_BIT,
        }))
        rc = dsb.main(["reject", "a,b"])
        assert rc == 0
        candidates = json.loads(env["candidates"].read_text())
        assert set(candidates) == {"c"}

    def test_reject_missing_id_does_not_crash(self, env):
        env["candidates"].write_text(json.dumps({"a": VALID_BIT}))
        rc = dsb.main(["reject", "does_not_exist"])
        assert rc == 0
        candidates = json.loads(env["candidates"].read_text())
        assert candidates == {"a": VALID_BIT}


# ---------------------------------------------------------------------------
# Manifest/candidates path resolution honors NIGEL_STALLING_BITS.
# ---------------------------------------------------------------------------

class TestPaths:
    def test_candidates_path_next_to_manifest(self, tmp_path, monkeypatch):
        manifest = tmp_path / "subdir" / "stalling_bits.json"
        monkeypatch.setenv("NIGEL_STALLING_BITS", str(manifest))
        assert dsb.candidates_path() == manifest.parent / "stalling_bits_candidates.json"

    def test_default_manifest_path_is_next_to_script(self, monkeypatch):
        monkeypatch.delenv("NIGEL_STALLING_BITS", raising=False)
        assert dsb.manifest_path() == BIN_DIR / "stalling_bits.json"
