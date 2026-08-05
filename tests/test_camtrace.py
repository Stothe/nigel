"""Tests for the capture driver's pure parts.

Two things are tested, both because they have been wrong on real hardware.

The manifest must refuse to claim a usable take when the trace ring overflowed,
because an overflowed ring drops its OLDEST entries and there is no way to tell
from the surviving data.

The socket path must keep replies aligned with the commands that caused them.
This file used to argue the socket path was not worth testing — "three lines of
sendall/recv, and a fake would only assert that the fake was called". That was
wrong, and a real capture session paid for it: the firmware greets every client
with a banner line, nothing consumed it, and so every reply came back one
behind. `limit:trace` returned `body:run`'s reply and the run died in
parse_trace. A fake asserting only that it was called would indeed have caught
nothing; a fake that speaks the ACTUAL protocol, banner included, catches it
immediately. The lesson is about the fidelity of the fake, not the value of the
test.
"""

import importlib.util
import json
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

CAMTRACE = Path(__file__).resolve().parents[1] / "bin" / "camtrace"

THREE_CLOSURES = ("OK: trace n=6 of 6 +0:0 +3000:1 "
                  "+2697000:0 +3000:1 +2697000:0 +3000:1")


def load_camtrace():
    """Import `bin/camtrace` as a module.

    The explicit SourceFileLoader is required, not decorative. `bin/camtrace`
    has no `.py` suffix — matching every other tool in `bin/` — and
    `spec_from_file_location` infers its loader FROM THE EXTENSION. With no
    recognised suffix it returns None rather than raising, so the next line
    fails with a bare `AttributeError: 'NoneType' object has no attribute
    'loader'` that says nothing about the real cause.
    """
    spec = importlib.util.spec_from_file_location(
        "camtrace", CAMTRACE,
        loader=SourceFileLoader("camtrace", str(CAMTRACE)))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build(reply):
    """Run camtrace's manifest builder over a canned trace reply."""
    return load_camtrace().build_manifest(
        reply, pwm=100, direction="forward", run_ms=24000)


class FakeSocket:
    """A socket that speaks the firmware's actual line protocol.

    Two details are copied from a live esp-1 session and both matter. The
    banner arrives UNPROMPTED at connect time, before any command is sent, so
    it sits in the stream ahead of the first reply. And lines end in CRLF, so
    anything that forgets to strip returns a reply with a stray carriage
    return.
    """

    BANNER = b"OK: connected to Nigel ESP32\r\n"

    def __init__(self, replies):
        self.stream = self.BANNER + b"".join(r.encode() + b"\r\n"
                                             for r in replies)
        self.sent = []

    def sendall(self, data):
        self.sent.append(data.decode().strip())

    def recv(self, n):
        chunk, self.stream = self.stream[:n], self.stream[n:]
        return chunk


class TestWireProtocol:
    """The connect banner must not shift replies off their commands."""

    def sequence(self):
        """Drive camtrace's client through the real capture sequence."""
        mod = load_camtrace()
        bird = mod.Bird.__new__(mod.Bird)
        bird.sock = FakeSocket(["OK: limit reset",
                                "OK: run forward pwm=100 for 8131ms",
                                THREE_CLOSURES])
        bird.buf = bytearray()
        return bird

    def test_first_command_skips_the_connect_banner(self):
        bird = self.sequence()
        assert bird.cmd("limit:reset") == "OK: limit reset"

    def test_trace_reply_is_not_one_behind(self):
        """The regression: limit:trace used to return body:run's reply."""
        bird = self.sequence()
        bird.cmd("limit:reset")
        bird.cmd("body:run:forward:100:8131")
        assert bird.cmd("limit:trace") == THREE_CLOSURES

    def test_the_desynced_reply_would_have_been_rejected_loudly(self):
        """Belt and braces: even if alignment breaks again, parse_trace must
        refuse a body:run reply rather than invent a manifest from it."""
        mod = load_camtrace()
        with pytest.raises(ValueError, match="not a limit:trace reply"):
            mod.build_manifest("OK: run forward pwm=100 for 8131ms",
                               pwm=100, direction="forward", run_ms=8131)


class TestManifest:
    def test_records_the_commanded_run(self):
        got = build("OK: trace n=2 of 2 +0:0 +5000:1")
        assert (got["pwm"], got["direction"], got["run_ms"]) == (
            100, "forward", 24000)

    def test_derives_closures_and_intervals(self):
        got = build(THREE_CLOSURES)
        assert got["closures_us"] == [0, 2700000, 5400000]
        assert got["intervals_s"] == pytest.approx([2.7, 2.7])

    def test_overflow_marks_the_take_unusable(self):
        got = build("OK: trace n=2 of 91 +0:0 +5000:1")
        assert got["overflowed"] is True and got["usable"] is False

    def test_a_single_closure_is_not_usable(self):
        # One closure yields no interval, so there is nothing to divide.
        got = build("OK: trace n=2 of 2 +0:0 +5000:1")
        assert got["usable"] is False

    def test_two_closures_are_not_usable_either(self):
        # One interval is enough to compute a ratio and print a confident-
        # looking verdict, and NOT enough to tell whether the spacing is even.
        # Since even-vs-uneven is the finding that routes the project, a take
        # that cannot support it must be rejected rather than reported.
        got = build("OK: trace n=4 of 4 +0:0 +3000:1 +2697000:0 +3000:1")
        assert len(got["closures_us"]) == 2
        assert got["classification"] == "insufficient"
        assert got["usable"] is False

    def test_clean_take_is_usable(self):
        assert build(THREE_CLOSURES)["usable"] is True

    def test_classification_is_carried(self):
        assert build(THREE_CLOSURES)["classification"] == "uniform"


class TestDryRun:
    def test_dry_run_writes_a_manifest_without_hardware(self, tmp_path):
        out = tmp_path / "take.json"
        subprocess.run(
            [sys.executable, str(CAMTRACE), "--dry-run", "--out", str(out)],
            check=True, capture_output=True)
        got = json.loads(out.read_text())
        assert got["pwm"] == 100 and "closures_us" in got

    def test_dry_run_refuses_to_claim_a_real_take(self, tmp_path):
        out = tmp_path / "take.json"
        subprocess.run(
            [sys.executable, str(CAMTRACE), "--dry-run", "--out", str(out)],
            check=True, capture_output=True)
        assert json.loads(out.read_text())["dry_run"] is True


class TestExitCode:
    """`usable` must reach the exit code, not just the manifest.

    A take can fail for two unrelated reasons — the ring overflowed, or too few
    closures were recorded — and only the first one used to be surfaced. The
    second exited 0 with `rhythm: insufficient` buried among the stats, which
    reads as success to an operator and to `$?` alike.
    """

    def _run(self, tmp_path, monkeypatch, trace):
        mod = load_camtrace()
        monkeypatch.setattr(mod, "DRY_TRACE", trace)
        out = tmp_path / "take.json"
        monkeypatch.setattr(sys, "argv",
                            ["camtrace", "--dry-run", "--out", str(out)])
        return mod.main()

    def test_good_take_exits_zero(self, tmp_path, monkeypatch):
        assert self._run(tmp_path, monkeypatch, THREE_CLOSURES) == 0

    def test_too_few_closures_exits_nonzero(self, tmp_path, monkeypatch):
        two = "OK: trace n=4 of 4 +0:0 +3000:1 +2697000:0 +3000:1"
        assert self._run(tmp_path, monkeypatch, two) != 0

    def test_overflow_exits_nonzero(self, tmp_path, monkeypatch):
        over = ("OK: trace n=6 of 91 +0:0 +3000:1 "
                "+2697000:0 +3000:1 +2697000:0 +3000:1")
        assert self._run(tmp_path, monkeypatch, over) != 0
