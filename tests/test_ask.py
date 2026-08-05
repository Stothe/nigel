"""Tests for ask.py's Mac-dev remote text-fetch + local-synth path."""
import asyncio
import shlex
import signal
import pytest
from nigel_api import ask


class FakeProc:
    """Stands in for the process asyncio.create_subprocess_exec() returns.

    The real _fetch_remote_text() never raises — SSH/subprocess failures are
    caught and turned into a dict with model "timeout" or "error" (see
    ask.py). Configure communicate()'s return value here; simulate a hang by
    monkeypatching asyncio.wait_for to raise TimeoutError instead of using
    this class, since the real timeout is enforced by wait_for(), not by the
    process object itself. kill()/wait() are recorded so timeout tests can
    assert the stalled child actually gets reaped (see _run_subprocess).
    """
    def __init__(self, stdout=b"", stderr=b"", returncode=0, pid=4242):
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self.killed = False
        self.waited = False
        self.pid = pid

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True

    async def wait(self):
        self.waited = True
        return self.returncode


class TestRunSubprocess:
    """_run_subprocess is the shared spawn/timeout/kill helper behind the SSH
    fetch, the local ask-bird call, and the nigel-voice call."""

    def test_kills_and_reaps_process_on_timeout_then_reraises(self, monkeypatch):
        fake_proc = FakeProc()

        async def fake_exec(*args, **kwargs):
            return fake_proc

        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)

        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(ask._run_subprocess(["some", "cmd"], timeout_s=5))

        assert fake_proc.killed is True, "a stalled child must be killed on timeout"
        assert fake_proc.waited is True, "must await wait() after kill() to reap it"

    def test_returns_returncode_stdout_stderr_on_success(self, monkeypatch):
        async def fake_exec(*args, **kwargs):
            return FakeProc(stdout=b"out", stderr=b"err", returncode=7)
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        result = asyncio.run(ask._run_subprocess(["some", "cmd"], timeout_s=5))

        assert result == (7, b"out", b"err")

    def test_passes_env_through_to_exec(self, monkeypatch):
        captured = {}

        async def fake_exec(*args, **kwargs):
            captured["kwargs"] = kwargs
            return FakeProc()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        asyncio.run(ask._run_subprocess(
            ["some", "cmd"], timeout_s=5, env={"FOO": "bar"}))

        assert captured["kwargs"]["env"] == {"FOO": "bar"}

    def test_kill_group_spawns_new_session(self, monkeypatch):
        """kill_group=True must spawn the child in its own process group
        (start_new_session=True) so a later killpg has a group to kill."""
        captured = {}

        async def fake_exec(*args, **kwargs):
            captured["kwargs"] = kwargs
            return FakeProc()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        asyncio.run(ask._run_subprocess(
            ["some", "cmd"], timeout_s=5, kill_group=True))

        assert captured["kwargs"]["start_new_session"] is True

    def test_kill_group_false_does_not_set_new_session(self, monkeypatch):
        """Default path must be byte-identical to before: no
        start_new_session kwarg at all for callers that don't opt in."""
        captured = {}

        async def fake_exec(*args, **kwargs):
            captured["kwargs"] = kwargs
            return FakeProc()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        asyncio.run(ask._run_subprocess(["some", "cmd"], timeout_s=5))

        assert "start_new_session" not in captured["kwargs"]

    def test_kill_group_term_then_fast_exit_sends_only_sigterm(self, monkeypatch):
        """On timeout with kill_group=True, the group is sent SIGTERM first
        (not straight to SIGKILL) so a shell-script child's own
        `trap cleanup EXIT` (e.g. speak-pi's) gets a chance to run. If the
        child exits within the grace period, SIGKILL must never be sent."""
        fake_proc = FakeProc(pid=9999)
        killpg_calls = []
        wait_for_calls = []

        async def fake_exec(*args, **kwargs):
            return fake_proc

        async def fake_wait_for(coro, timeout):
            wait_for_calls.append(timeout)
            if len(wait_for_calls) == 1:
                # The outer communicate() wait — simulate the original hang.
                coro.close()
                raise asyncio.TimeoutError()
            # The grace-period wait on proc.wait() — let it resolve normally,
            # as if the child honored SIGTERM and exited promptly.
            return await coro

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))

        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)
        monkeypatch.setattr(ask.os, "killpg", fake_killpg)

        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(ask._run_subprocess(
                ["some", "cmd"], timeout_s=5, kill_group=True))

        assert killpg_calls == [(9999, signal.SIGTERM)]
        assert fake_proc.killed is False, \
            "kill_group path must not also call proc.kill() directly"
        assert fake_proc.waited is True, "must await wait() to reap the child"

    def test_kill_group_term_then_kill_when_child_ignores_term(self, monkeypatch):
        """If the child does not exit within the grace period after SIGTERM,
        the group must be force-killed with SIGKILL as a fallback — TERM
        then KILL, not TERM alone."""
        fake_proc = FakeProc(pid=9999)
        killpg_calls = []

        async def fake_exec(*args, **kwargs):
            return fake_proc

        async def fake_wait_for(coro, timeout):
            # Both the outer communicate() wait and the grace-period wait
            # on proc.wait() time out, as if the child ignores SIGTERM.
            coro.close()
            raise asyncio.TimeoutError()

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))

        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)
        monkeypatch.setattr(ask.os, "killpg", fake_killpg)

        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(ask._run_subprocess(
                ["some", "cmd"], timeout_s=5, kill_group=True))

        assert killpg_calls == [(9999, signal.SIGTERM), (9999, signal.SIGKILL)]
        assert fake_proc.killed is False, \
            "kill_group path must not also call proc.kill() directly"
        assert fake_proc.waited is True, "must await wait() after killpg to reap it"

    def test_kill_group_swallows_process_lookup_error(self, monkeypatch):
        """The group can already be gone (child exited right as the timeout
        fired) — killpg raising ProcessLookupError, at either the SIGTERM or
        the fallback SIGKILL call, must not crash the timeout handling, and
        the TimeoutError must still propagate."""
        fake_proc = FakeProc(pid=9999)

        async def fake_exec(*args, **kwargs):
            return fake_proc

        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()

        def fake_killpg(pgid, sig):
            raise ProcessLookupError()

        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)
        monkeypatch.setattr(ask.os, "killpg", fake_killpg)

        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(ask._run_subprocess(
                ["some", "cmd"], timeout_s=5, kill_group=True))

        assert fake_proc.waited is True, \
            "must still reap the child after a swallowed ProcessLookupError"


class TestFetchRemoteText:
    def test_success_returns_cleaned_text(self, monkeypatch):
        async def fake_exec(*args, **kwargs):
            return FakeProc(stdout=b"a mai tai has rum, lime, and orgeat\n")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        result = asyncio.run(ask._fetch_remote_text("what is a mai tai"))
        assert result["model"] == "ask-bird"
        assert result["response"] == "a mai tai has rum, lime, and orgeat"
        assert "error" not in result

    def test_empty_output_is_no_text_not_error(self, monkeypatch):
        async def fake_exec(*args, **kwargs):
            return FakeProc(stdout=b"")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        result = asyncio.run(ask._fetch_remote_text("do the funny voice"))
        assert result["model"] == "no-text"
        assert "error" not in result

    def test_nonzero_returncode_is_error_not_no_text(self, monkeypatch):
        """A non-zero ssh/ask-bird exit must not be misreported as a
        successful no-text answer — regression test for I2."""
        async def fake_exec(*args, **kwargs):
            return FakeProc(
                stdout=b"",
                stderr=b"ssh: connect to host nigel.local port 22: No route to host",
                returncode=255,
            )
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        result = asyncio.run(ask._fetch_remote_text("what is a mai tai"))
        assert result["model"] == "error"
        assert "error" in result
        assert "255" in result["error"]
        assert "No route to host" in result["error"]

    def test_timeout_returns_timeout_model(self, monkeypatch):
        fake_proc = FakeProc()
        async def fake_exec(*args, **kwargs):
            return fake_proc
        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)
        result = asyncio.run(ask._fetch_remote_text("what is a mai tai"))
        assert result["model"] == "timeout"
        assert "error" in result
        assert fake_proc.killed is True, \
            "a stalled remote ask-bird must be killed, not left running"
        assert fake_proc.waited is True

    def test_subprocess_exception_returns_error_model(self, monkeypatch):
        async def fake_exec(*args, **kwargs):
            raise FileNotFoundError("ssh not found")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        result = asyncio.run(ask._fetch_remote_text("what is a mai tai"))
        assert result["model"] == "error"
        assert "ssh not found" in result["error"]

    def test_question_is_shell_quoted(self, monkeypatch):
        """A question containing a single quote must not break out of the
        remote command — regression test for the injection-shaped bug in the
        original /nigel/ask-with-alexa SSH call this pipeline replaces."""
        captured = {}
        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return FakeProc(stdout=b"ok\n")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        asyncio.run(ask._fetch_remote_text("nigel's favorite rum"))
        remote_cmd = captured["args"][2]
        assert shlex.quote("nigel's favorite rum") in remote_cmd
        assert "NIGEL_ASK_TEXT_ONLY=1" in remote_cmd


class TestSynthesizeAndPlay:
    """Direct tests of _synthesize_and_play() — every other test in this
    file monkeypatches it away entirely, so its own logic (the
    _NIGEL_VOICE guard, the returncode/WAV-exists check, and the
    read_nigel_conf() -> play_wav() kwarg wiring) was previously
    unexercised."""

    def test_returns_not_found_error_without_subprocess_call(self, monkeypatch):
        monkeypatch.setattr(ask, "_NIGEL_VOICE", None)
        called = {"exec": False}

        async def fake_exec(*args, **kwargs):
            called["exec"] = True
            return FakeProc()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        result = asyncio.run(ask._synthesize_and_play("some text", esp32="fake-esp32"))

        assert result == "nigel-voice not found on this machine"
        assert called["exec"] is False

    def test_renders_to_a_private_path_and_plays_exactly_that(self, monkeypatch):
        """nigel-voice must be pointed at a per-call output path, and play_wav
        must be handed that same path and the passed-in esp32.

        The private path is the regression guard. nigel-voice wipes its output
        before writing, so while everything shared the default /tmp/bird_out.wav
        a second render would delete audio that was still playing — or, now that
        playback is queued, still waiting to play.

        Beak parameters are deliberately NOT passed: play_wav resolves them from
        nigel.conf. Passing a subset is what left the pool routines and the
        annoying-mode squawk running on stale hardcoded defaults.
        """
        monkeypatch.setattr(ask, "_NIGEL_VOICE", "/fake/path/nigel-voice")

        exec_env = {}

        async def fake_exec(*args, **kwargs):
            exec_env.update(kwargs.get("env") or {})
            return FakeProc(returncode=0)
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        monkeypatch.setattr(ask.os.path, "exists", lambda path: True)

        play_calls = []

        async def fake_play_wav(esp32, wav_path, **kwargs):
            play_calls.append((esp32, wav_path, kwargs))
        monkeypatch.setattr(ask, "play_wav", fake_play_wav)

        result = asyncio.run(
            ask._synthesize_and_play("a mai tai has rum", esp32="fake-esp32"))

        assert result is None
        assert len(play_calls) == 1
        esp32_arg, wav_path, kwargs = play_calls[0]
        assert esp32_arg == "fake-esp32"

        rendered = exec_env["NIGEL_VOICE_OUT"]
        assert rendered != ask.SYNTH_WAV, \
            "must not render to the shared default path"
        assert wav_path == rendered, "must play exactly what it rendered"
        assert kwargs == {}, "beak params are play_wav's job to resolve"


class TestAskPipelineRemoteBranch:
    def test_synthesizes_and_plays_on_real_answer(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: True)
        monkeypatch.setattr(ask, "_log_qa", lambda *a, **kw: None)
        async def fake_fetch(question):
            return {"response": "a mai tai has rum", "duration_ms": 10.0, "model": "ask-bird"}
        synth_calls = []
        async def fake_synth(text, esp32):
            synth_calls.append((text, esp32))
            return None
        monkeypatch.setattr(ask, "_fetch_remote_text", fake_fetch)
        monkeypatch.setattr(ask, "_synthesize_and_play", fake_synth)
        result = asyncio.run(ask.ask_pipeline("what is a mai tai", esp32="fake-esp32"))
        assert result["response"] == "a mai tai has rum"
        assert synth_calls == [("a mai tai has rum", "fake-esp32")]

    def test_skips_synthesis_without_esp32(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: True)
        monkeypatch.setattr(ask, "_log_qa", lambda *a, **kw: None)
        async def fake_fetch(question):
            return {"response": "a mai tai has rum", "duration_ms": 10.0, "model": "ask-bird"}
        synth_calls = []
        async def fake_synth(text, esp32):
            synth_calls.append((text, esp32))
            return None
        monkeypatch.setattr(ask, "_fetch_remote_text", fake_fetch)
        monkeypatch.setattr(ask, "_synthesize_and_play", fake_synth)
        result = asyncio.run(ask.ask_pipeline("what is a mai tai"))  # no esp32
        assert synth_calls == []
        assert result["response"] == "a mai tai has rum"

    def test_synthesis_failure_surfaces_as_error_but_keeps_text(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: True)
        async def fake_fetch(question):
            return {"response": "a mai tai has rum", "duration_ms": 10.0, "model": "ask-bird"}
        async def fake_synth(text, esp32):
            return "nigel-voice failed: no ffmpeg"
        monkeypatch.setattr(ask, "_fetch_remote_text", fake_fetch)
        monkeypatch.setattr(ask, "_synthesize_and_play", fake_synth)
        result = asyncio.run(ask.ask_pipeline("what is a mai tai", esp32="fake-esp32"))
        assert result["error"] == "nigel-voice failed: no ffmpeg"
        assert result["response"] == "a mai tai has rum"

    def test_no_text_response_skips_synthesis(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: True)
        monkeypatch.setattr(ask, "_log_qa", lambda *a, **kw: None)
        async def fake_fetch(question):
            return {
                "response": "Nigel would answer with a pre-recorded clip for that — no text in dev mode.",
                "duration_ms": 10.0,
                "model": "no-text",
            }
        synth_calls = []
        async def fake_synth(text, esp32):
            synth_calls.append((text, esp32))
            return None
        monkeypatch.setattr(ask, "_fetch_remote_text", fake_fetch)
        monkeypatch.setattr(ask, "_synthesize_and_play", fake_synth)
        result = asyncio.run(ask.ask_pipeline("do the funny voice", esp32="fake-esp32"))
        assert synth_calls == []
        assert result["model"] == "no-text"

    def test_disabled_pipeline_returns_stub_without_touching_ssh(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: False)
        result = asyncio.run(ask.ask_pipeline("what is a mai tai", esp32="fake-esp32"))
        assert result["model"] == "stub"


class TestAskPipelineLocalBranch:
    """The Dell-prod path: ask_pipeline() shells out to the local ask-bird
    binary directly (no SSH). Regression coverage for I1 — a hung ask-bird
    process must be killed, not left running to speak its answer later on
    top of whatever runs next."""

    def test_kills_process_and_returns_timeout_dict_on_hang(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: False)
        monkeypatch.setattr(ask, "_ASK_BIRD", "/fake/ask-bird")

        fake_proc = FakeProc()
        async def fake_exec(*args, **kwargs):
            return fake_proc
        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)

        result = asyncio.run(ask.ask_pipeline("what is a mai tai"))

        assert result["model"] == "timeout"
        assert "error" in result
        assert fake_proc.killed is True, \
            "a stalled local ask-bird must be killed, not left running"
        assert fake_proc.waited is True

    def test_success_returns_cleaned_response(self, monkeypatch):
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: False)
        monkeypatch.setattr(ask, "_ASK_BIRD", "/fake/ask-bird")
        monkeypatch.setattr(ask, "_log_qa", lambda *a, **kw: None)

        async def fake_exec(*args, **kwargs):
            return FakeProc(stdout=b"a mai tai has rum, lime, and orgeat\n")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        result = asyncio.run(ask.ask_pipeline("what is a mai tai"))

        assert result["model"] == "ask-bird"
        assert result["response"] == "a mai tai has rum, lime, and orgeat"
        assert "error" not in result

    def test_nonzero_returncode_still_returns_stdout_text(self, monkeypatch):
        """Documents existing behavior, unchanged by the refactor: the local
        branch (unlike the SSH branch) never inspected returncode — it always
        used stdout as-is. The refactor must not change that shape."""
        monkeypatch.setattr(ask, "_ask_bird_enabled", lambda: True)
        monkeypatch.setattr(ask, "_use_remote_ask_bird", lambda: False)
        monkeypatch.setattr(ask, "_ASK_BIRD", "/fake/ask-bird")
        monkeypatch.setattr(ask, "_log_qa", lambda *a, **kw: None)

        async def fake_exec(*args, **kwargs):
            return FakeProc(stdout=b"a mai tai has rum\n", returncode=1)
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        result = asyncio.run(ask.ask_pipeline("what is a mai tai"))

        assert result["model"] == "ask-bird"
        assert result["response"] == "a mai tai has rum"
        assert "error" not in result


class TestSynthesizeAndPlayTimeout:
    """_synthesize_and_play's nigel-voice call is the third _run_subprocess
    caller named in the audit (I1) — same kill-on-timeout requirement."""

    def test_kills_nigel_voice_process_on_hang(self, monkeypatch):
        monkeypatch.setattr(ask, "_NIGEL_VOICE", "/fake/path/nigel-voice")

        fake_proc = FakeProc()
        async def fake_exec(*args, **kwargs):
            return fake_proc
        async def fake_wait_for(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.asyncio, "wait_for", fake_wait_for)

        result = asyncio.run(
            ask._synthesize_and_play("a mai tai has rum", esp32="fake-esp32"))

        assert result == "nigel-voice synthesis timed out after 30s"
        assert fake_proc.killed is True, \
            "a stalled nigel-voice process must be killed, not left running"
        assert fake_proc.waited is True
