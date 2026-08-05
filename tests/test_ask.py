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


class TestSynthesize:
    """_synthesize() is _synthesize_and_play() with the play_wav() call and
    the finally-block cleanup removed — it's the piece Speak n Spell reuses
    to render chunks ahead of playback (see speak_synthesize_job())."""

    def test_returns_not_found_error_without_subprocess_call(self, monkeypatch):
        monkeypatch.setattr(ask, "_NIGEL_VOICE", None)
        called = {"exec": False}

        async def fake_exec(*args, **kwargs):
            called["exec"] = True
            return FakeProc()
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)

        wav_path, error = asyncio.run(ask._synthesize("some text"))

        assert wav_path is None
        assert error == "nigel-voice not found on this machine"
        assert called["exec"] is False

    def test_renders_to_a_private_path_and_returns_it(self, monkeypatch):
        monkeypatch.setattr(ask, "_NIGEL_VOICE", "/fake/path/nigel-voice")

        exec_env = {}

        async def fake_exec(*args, **kwargs):
            exec_env.update(kwargs.get("env") or {})
            return FakeProc(returncode=0)
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.os.path, "exists", lambda path: True)

        wav_path, error = asyncio.run(ask._synthesize("a mai tai has rum"))

        assert error is None
        rendered = exec_env["NIGEL_VOICE_OUT"]
        assert rendered != ask.SYNTH_WAV, \
            "must not render to the shared default path"
        assert wav_path == rendered

    def test_nonzero_returncode_is_an_error(self, monkeypatch):
        monkeypatch.setattr(ask, "_NIGEL_VOICE", "/fake/path/nigel-voice")

        async def fake_exec(*args, **kwargs):
            return FakeProc(returncode=1, stderr=b"synth blew up")
        monkeypatch.setattr(ask.asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(ask.os.path, "exists", lambda path: False)

        wav_path, error = asyncio.run(ask._synthesize("text"))

        assert wav_path is None
        assert "synth blew up" in error


class TestSplitSpeechChunks:
    def test_splits_on_sentence_boundaries(self):
        chunks = ask._split_speech_chunks("Hi there. How are you? Fine!")
        assert chunks == ["Hi there.", "How are you?", "Fine!"]

    def test_no_terminal_punctuation_is_one_chunk(self):
        assert ask._split_speech_chunks("a mai tai has rum") == ["a mai tai has rum"]

    def test_empty_and_whitespace_only_is_no_chunks(self):
        assert ask._split_speech_chunks("") == []
        assert ask._split_speech_chunks("   \n  ") == []

    def test_collapses_extra_whitespace_between_sentences(self):
        chunks = ask._split_speech_chunks("First.   \n  Second.")
        assert chunks == ["First.", "Second."]


class TestSpeakPrepareAndSynthesize:
    def setup_method(self):
        # Every test starts from a clean idle job, regardless of test order.
        ask._speak_job = {"state": "idle", "done": 0, "total": 0,
                          "chunks": [], "error": None}

    def test_prepare_returns_chunk_count_and_job_and_sets_synthesizing(self):
        total, job = ask.speak_prepare("Hi there. How are you?")
        assert total == 2
        assert job is ask._speak_job
        status = ask.speak_status()
        assert status == {"state": "synthesizing", "done": 0, "total": 2, "error": None}

    def test_synthesize_job_renders_each_chunk_in_order_then_ready(self, monkeypatch):
        rendered = []
        async def fake_synth(text):
            rendered.append(text)
            return f"/tmp/fake_{len(rendered)}.wav", None
        monkeypatch.setattr(ask, "_synthesize", fake_synth)

        _, job = ask.speak_prepare("First. Second. Third.")
        asyncio.run(ask.speak_synthesize_job(job))

        assert rendered == ["First.", "Second.", "Third."]
        status = ask.speak_status()
        assert status == {"state": "ready", "done": 3, "total": 3, "error": None}

    def test_synthesize_job_stops_and_records_error_on_chunk_failure(self, monkeypatch):
        calls = []
        async def fake_synth(text):
            calls.append(text)
            if text == "Second.":
                return None, "nigel-voice failed: boom"
            return f"/tmp/fake_{len(calls)}.wav", None
        monkeypatch.setattr(ask, "_synthesize", fake_synth)

        _, job = ask.speak_prepare("First. Second. Third.")
        asyncio.run(ask.speak_synthesize_job(job))

        assert calls == ["First.", "Second."], \
            "must not attempt Third. after Second. fails"
        status = ask.speak_status()
        assert status == {"state": "error", "done": 1, "total": 3,
                          "error": "nigel-voice failed: boom"}

    def test_second_prepare_while_first_still_synthesizing_is_not_corrupted(self, monkeypatch):
        """Regression guard for the supersede race: speak_prepare()
        reassigns the _speak_job global to a brand-new dict rather than
        mutating the old one, so a stale in-flight task's writes must land
        on the orphaned old dict, not on the new job's status."""
        gate = asyncio.Event()
        async def fake_synth(text):
            if text == "Slow first chunk.":
                await gate.wait()
            return "/tmp/fake.wav", None
        monkeypatch.setattr(ask, "_synthesize", fake_synth)

        async def scenario():
            _, job1 = ask.speak_prepare("Slow first chunk.")
            stale_task = asyncio.create_task(ask.speak_synthesize_job(job1))
            await asyncio.sleep(0)  # let the stale task block on gate.wait()

            ask.speak_prepare("New chunk one. New chunk two.")
            gate.set()  # release the stale task now that it's superseded
            await stale_task

            return ask.speak_status()

        status = asyncio.run(scenario())
        assert status["total"] == 2, \
            "stale task's completion must not overwrite the new job's status"

    def test_superseded_job_cleans_up_its_own_rendered_wav(self, monkeypatch, tmp_path):
        """The supersede-race fix makes the stale task write into an
        orphaned dict nobody reads — but the WAV file it renders after being
        superseded is real, on disk, and must not leak forever."""
        gate = asyncio.Event()
        stale_wav = tmp_path / "stale_chunk.wav"

        async def fake_synth(text):
            if text == "Slow first chunk.":
                await gate.wait()
                stale_wav.write_bytes(b"fake wav data")
                return str(stale_wav), None
            return str(tmp_path / f"{text}.wav"), None
        monkeypatch.setattr(ask, "_synthesize", fake_synth)

        async def scenario():
            _, job1 = ask.speak_prepare("Slow first chunk.")
            stale_task = asyncio.create_task(ask.speak_synthesize_job(job1))
            await asyncio.sleep(0)  # let the stale task block on gate.wait()

            ask.speak_prepare("New chunk one. New chunk two.")
            gate.set()  # release the stale task now that it's superseded
            await stale_task

        asyncio.run(scenario())

        assert not stale_wav.exists(), \
            "WAV rendered by a superseded job's stale task must be cleaned up, not leaked"

    def test_two_back_to_back_prepares_before_either_task_starts_running_dont_collide(
        self, monkeypatch
    ):
        """Regression guard for the OTHER supersede race (finding 2): if
        speak_synthesize_job() read the _speak_job global itself instead of
        taking the job dict as a parameter, then scheduling two tasks
        back-to-back — via asyncio.create_task() — WITHOUT awaiting either
        first would let both tasks start running only once the event loop
        gets around to them, by which point _speak_job already points at
        job2. Both tasks would then agree "I am the current job" and both
        would render into job2["chunks"], doubling every chunk played.

        Deliberately does NOT use the asyncio.Event-gated ordering trick
        from the other supersede tests above — that trick forces task A to
        start and block before task B is even created, which guarantees
        task A captures the then-current (first) job and hides this exact
        bug. Here neither task has had a scheduling slot when both are
        created.
        """
        rendered = []
        async def fake_synth(text):
            rendered.append(text)
            return f"/tmp/fake_{text}.wav", None
        monkeypatch.setattr(ask, "_synthesize", fake_synth)

        async def scenario():
            _, job1 = ask.speak_prepare("Job one chunk.")
            task1 = asyncio.create_task(ask.speak_synthesize_job(job1))
            _, job2 = ask.speak_prepare("Job two chunk A. Job two chunk B.")
            task2 = asyncio.create_task(ask.speak_synthesize_job(job2))

            await task1
            await task2
            return job1, job2

        job1, job2 = asyncio.run(scenario())

        # job1 was superseded before its task got to run its loop body to
        # completion: it renders its one chunk, notices job1 is no longer
        # _speak_job on the very first iteration, cleans that render up, and
        # returns — without ever appending into job1["chunks"].
        assert job1["chunks"] == []
        assert job1["done"] == 0

        # job2 (the current job) must have rendered its own two chunks
        # exactly once each — not duplicated, not stolen by job1's task.
        assert job2["chunks"] == [
            "/tmp/fake_Job two chunk A..wav",
            "/tmp/fake_Job two chunk B..wav",
        ]
        assert job2["done"] == 2
        assert job2["state"] == "ready"

        status = ask.speak_status()
        assert status["total"] == 2 and status["done"] == 2 and status["state"] == "ready"


class TestSpeakPlay:
    def setup_method(self):
        ask._speak_job = {"state": "idle", "done": 0, "total": 0,
                          "chunks": [], "error": None}

    def test_rejects_when_not_ready(self):
        result = asyncio.run(ask.speak_play(esp32="fake-esp32"))
        assert result == {"ok": False, "error": "nothing ready to play (state=idle)"}

    def test_successful_play_keeps_files_and_resets_to_ready_for_replay(
        self, monkeypatch, tmp_path
    ):
        """New behavior: a fully successful play does NOT delete the WAVs
        or reset to idle. It resets state to "ready" and leaves
        chunks/done/total untouched, so clicking Play again immediately
        replays the same audio without re-synthesizing."""
        wav_a = tmp_path / "a.wav"
        wav_b = tmp_path / "b.wav"
        wav_a.write_bytes(b"fake wav a")
        wav_b.write_bytes(b"fake wav b")
        ask._speak_job = {"state": "ready", "done": 2, "total": 2,
                          "chunks": [str(wav_a), str(wav_b)], "error": None}

        played = []
        async def fake_play_wav(esp32, wav_path, **kwargs):
            played.append(wav_path)
        monkeypatch.setattr(ask, "play_wav", fake_play_wav)
        monkeypatch.setattr(ask, "playback_generation", lambda: 0)

        result = asyncio.run(ask.speak_play(esp32="fake-esp32"))

        assert played == [str(wav_a), str(wav_b)]
        assert result["ok"] is True
        assert result["duration_ms"] >= 0

        assert wav_a.exists(), "successful play must not delete the WAVs"
        assert wav_b.exists(), "successful play must not delete the WAVs"

        status = ask.speak_status()
        assert status == {"state": "ready", "done": 2, "total": 2, "error": None}

        # A second play right after should succeed again using the same
        # files — no re-synthesis needed.
        played.clear()
        result2 = asyncio.run(ask.speak_play(esp32="fake-esp32"))
        assert result2["ok"] is True
        assert played == [str(wav_a), str(wav_b)]

    def test_successful_but_superseded_play_cleans_up_its_own_files(
        self, monkeypatch, tmp_path
    ):
        """job1 finishes playing successfully, but a job2 prepare landed
        during playback. job1's WAVs are now orphaned — nothing will ever
        play or clean them up via the normal "ready" -> next-prepare path,
        since _speak_job no longer points at job1 — so the success path
        must clean them up itself rather than leaking them. job2's status
        must be left completely untouched."""
        job1_wav = tmp_path / "job1_chunk.wav"
        job1_wav.write_bytes(b"fake wav data")
        ask._speak_job = {"state": "ready", "done": 1, "total": 1,
                          "chunks": [str(job1_wav)], "error": None}
        monkeypatch.setattr(ask, "playback_generation", lambda: 0)

        gate = asyncio.Event()
        async def fake_play_wav(esp32, wav_path, **kwargs):
            await gate.wait()
        monkeypatch.setattr(ask, "play_wav", fake_play_wav)

        async def scenario():
            play_task = asyncio.create_task(ask.speak_play(esp32="fake-esp32"))
            await asyncio.sleep(0)  # let play_task start and block in play_wav

            # A new prepare() lands while job1 is still mid-playback.
            _, job2 = ask.speak_prepare("New job while playing.")

            gate.set()  # let the stalled playback finish
            result = await play_task
            return result, job2

        result, job2 = asyncio.run(scenario())

        assert result["ok"] is True
        assert not job1_wav.exists(), \
            "job1's own WAV is orphaned once superseded and must be cleaned up"

        # job2 must be left exactly as speak_prepare() set it.
        assert job2["state"] == "synthesizing"
        assert job2["done"] == 0
        assert job2["total"] == 1
        assert ask.speak_status() == {
            "state": "synthesizing", "done": 0, "total": 1, "error": None,
        }

    def test_stop_mid_sequence_aborts_remaining_chunks(self, monkeypatch):
        """A /nigel/audio/stop bumping the generation counter between chunks
        must stop the loop, not just the one clip that was interrupted."""
        ask._speak_job = {"state": "ready", "done": 3, "total": 3,
                          "chunks": ["/tmp/a.wav", "/tmp/b.wav", "/tmp/c.wav"],
                          "error": None}

        gen = {"value": 0}
        monkeypatch.setattr(ask, "playback_generation", lambda: gen["value"])

        played = []
        async def fake_play_wav(esp32, wav_path, **kwargs):
            played.append(wav_path)
            if wav_path == "/tmp/a.wav":
                gen["value"] += 1  # simulate a stop landing right after chunk 1
        monkeypatch.setattr(ask, "play_wav", fake_play_wav)
        monkeypatch.setattr(ask.os, "remove", lambda p: None)

        result = asyncio.run(ask.speak_play(esp32="fake-esp32"))

        assert played == ["/tmp/a.wav"], "must not play b.wav or c.wav after the stop"
        assert result == {"ok": False, "error": "stopped"}
        assert ask.speak_status()["state"] == "idle"

    def test_playback_exception_surfaces_as_error_and_resets_state(self, monkeypatch):
        ask._speak_job = {"state": "ready", "done": 1, "total": 1,
                          "chunks": ["/tmp/a.wav"], "error": None}
        monkeypatch.setattr(ask, "playback_generation", lambda: 0)

        async def failing_play_wav(esp32, wav_path, **kwargs):
            raise RuntimeError("esp32 gone")
        monkeypatch.setattr(ask, "play_wav", failing_play_wav)
        monkeypatch.setattr(ask.os, "remove", lambda p: None)

        result = asyncio.run(ask.speak_play(esp32="fake-esp32"))

        assert result == {"ok": False, "error": "playback failed: esp32 gone"}
        assert ask.speak_status()["state"] == "idle"

    def test_prepare_landing_mid_play_does_not_stomp_the_new_jobs_state(
        self, monkeypatch, tmp_path
    ):
        """Regression guard for finding 3: speak_play() must reset/clean up
        the job it actually captured, not whatever _speak_job happens to be
        by the time it finishes. If a speak_prepare() call lands while this
        play is still mid-loop, _speak_job gets reassigned to a new
        ("synthesizing") job — and the play task, on finishing, must leave
        that new job alone rather than stomping it back to idle/0/0."""
        job1_wav = tmp_path / "job1_chunk.wav"
        job1_wav.write_bytes(b"fake wav data")
        ask._speak_job = {"state": "ready", "done": 1, "total": 1,
                          "chunks": [str(job1_wav)], "error": None}
        monkeypatch.setattr(ask, "playback_generation", lambda: 0)

        gate = asyncio.Event()
        async def fake_play_wav(esp32, wav_path, **kwargs):
            await gate.wait()
        monkeypatch.setattr(ask, "play_wav", fake_play_wav)

        async def scenario():
            play_task = asyncio.create_task(ask.speak_play(esp32="fake-esp32"))
            await asyncio.sleep(0)  # let play_task start and block in play_wav

            # A new prepare() lands while the old job is still mid-playback.
            _, job2 = ask.speak_prepare("New job while playing.")

            gate.set()  # let the stalled playback finish
            result = await play_task
            return result, job2

        result, job2 = asyncio.run(scenario())

        assert result["ok"] is True
        # job2 — the now-current job — must still read exactly as
        # speak_prepare() left it: not stomped to idle/0/0 by the play
        # task's cleanup, which captured and must only ever touch job1.
        assert job2["state"] == "synthesizing"
        assert job2["done"] == 0
        assert job2["total"] == 1
        assert ask.speak_status() == {
            "state": "synthesizing", "done": 0, "total": 1, "error": None,
        }


class TestSpeakCleanupJob:
    def test_removes_wav_and_both_nigel_voice_sidecar_files(self, tmp_path):
        """nigel-voice writes THREE files per invocation derived from
        NIGEL_VOICE_OUT: the .wav itself, <base>.tts.wav, and
        <base>.prompt.txt (see ~/.local/bin/nigel-voice). Every chunk's WAV
        that ever lands in a job's "chunks" list drags those two sidecar
        files along with it, so _speak_cleanup_job() must delete all three
        per chunk — not just the .wav — or they leak forever on the
        long-running production box."""
        wav_path = tmp_path / "chunk_1234.wav"
        tts_path = tmp_path / "chunk_1234.tts.wav"
        prompt_path = tmp_path / "chunk_1234.prompt.txt"
        for p in (wav_path, tts_path, prompt_path):
            p.write_bytes(b"x")

        ask._speak_job = {"state": "ready", "done": 1, "total": 1,
                          "chunks": [str(wav_path)], "error": None}

        ask._speak_cleanup_job()

        assert not wav_path.exists()
        assert not tts_path.exists(), "the .tts.wav sidecar must also be removed"
        assert not prompt_path.exists(), "the .prompt.txt sidecar must also be removed"

    def test_safe_to_call_when_sidecar_files_are_already_gone(self, tmp_path):
        """Only the main .wav was ever created (e.g. nigel-voice never wrote
        the sidecars for some reason) — cleanup must not raise."""
        wav_path = tmp_path / "chunk_5678.wav"
        wav_path.write_bytes(b"x")

        ask._speak_job = {"state": "ready", "done": 1, "total": 1,
                          "chunks": [str(wav_path)], "error": None}

        ask._speak_cleanup_job()  # must not raise

        assert not wav_path.exists()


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
