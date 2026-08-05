"""Tests for the switch-test module: parsing, verdicts, and the async runner."""
import asyncio
import pytest
from nigel_api import switchtest
from nigel_api.switchtest import parse_status, verdict, field_int


class TestParseStatus:
    def test_parses_key_value_tokens(self):
        line = ("OK: eye=open raw=1 pin=32 edges=2 held_ms=4230536 phase=idle "
                "pulses=1 closed=110 cycles=1 closed_sw=yes closed_raw=1 "
                "closed_pin=25 want=1 result=timeout cycle_ms=0 debounce_ms=5")
        d = parse_status(line)
        assert d["eye"] == "open"
        assert d["edges"] == "2"
        assert d["pulses"] == "1"
        assert d["closed"] == "110"
        assert d["phase"] == "idle"

    def test_parses_limit_status(self):
        d = parse_status("OK: body=open raw=1 pin=33 edges=0 held_ms=1 last_edge_us=0 debounce_ms=5")
        assert d["body"] == "open"
        assert d["edges"] == "0"

    def test_ignores_tokens_without_equals(self):
        d = parse_status("OK: eye blink n=3 pwm=180 timeout=6000ms")
        assert d["n"] == "3"
        assert "eye" not in d  # bare word, not key=value

    def test_empty_line(self):
        assert parse_status("") == {}


class TestVerdict:
    def test_at_threshold_is_ok(self):
        assert verdict(6, ok_at=6) == "ok"

    def test_above_threshold_is_ok(self):
        assert verdict(60, ok_at=6) == "ok"

    def test_below_threshold_but_nonzero_is_low(self):
        assert verdict(3, ok_at=6) == "low"

    def test_zero_is_fail(self):
        assert verdict(0, ok_at=6) == "fail"

    def test_negative_is_fail(self):
        # counter wrapped or firmware rebooted mid-test
        assert verdict(-5, ok_at=6) == "fail"


class TestFieldInt:
    def test_reads_int(self):
        assert field_int({"edges": "14"}, "edges") == 14

    def test_missing_key_is_zero(self):
        assert field_int({}, "edges") == 0

    def test_malformed_value_is_zero(self):
        assert field_int({"edges": "n/a"}, "edges") == 0


class FakeESP32:
    """Stands in for both ESP32Connection and its persistent() connection.

    The real send_cmd() never raises (esp32.py) — it returns "ERR: ..."
    strings on failure. `responder` should mirror that: return an "ERR: ..."
    string for a simulated dead link, or raise only to simulate a connect-time
    failure (via a subclass overriding __aenter__, which is where the real
    persistent connection's socket.connect() can actually raise).
    """
    def __init__(self, responder, events=None):
        self.responder = responder
        self.sent = []
        self.events = events if events is not None else []

    def persistent(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def send_cmd(self, cmd):
        self.sent.append(cmd)
        self.events.append(("cmd", cmd))
        return self.responder(cmd)


class FakeDaemonMgr:
    """Records stop_all()/sync_to_mode() calls (the real no-op-free contract)."""
    def __init__(self, events=None):
        self.stop_all_called = False
        self.restore_calls = []
        self.events = events if events is not None else []

    async def stop_all(self):
        self.stop_all_called = True
        self.events.append(("stop_all",))

    async def sync_to_mode(self, mode):
        self.restore_calls.append(mode)
        self.events.append(("sync_to_mode", mode))


def healthy_responder():
    """Simulates a bird with all three switches alive."""
    calls = {"eye": 0, "limit": 0}

    def respond(cmd):
        if cmd.startswith("eye:blink"):
            return "OK: eye blink n=3 pwm=180 timeout=6000ms"
        if cmd.startswith("body:run"):
            return "OK: run forward pwm=255 for 4000ms"
        if cmd == "eye:status":
            calls["eye"] += 1
            if calls["eye"] == 1:  # baseline
                return "OK: eye=open raw=1 pin=32 edges=2 phase=idle pulses=1 closed=100"
            return "OK: eye=open raw=1 pin=32 edges=14 phase=idle pulses=7 closed=160"
        if cmd == "limit:status":
            calls["limit"] += 1
            edges = {1: 0, 2: 7}.get(calls["limit"], 14)
            return f"OK: body=open raw=1 pin=33 edges={edges} debounce_ms=5"
        return "OK:"

    return respond


@pytest.fixture(autouse=True)
def fast_waits(monkeypatch):
    monkeypatch.setattr(switchtest, "EYE_POLL_S", 0.0)
    monkeypatch.setattr(switchtest, "BODY_WAIT_S", 0.0)


class TestRunner:
    def test_healthy_bird_all_ok(self):
        events = []
        esp = FakeESP32(healthy_responder(), events)
        dm = FakeDaemonMgr(events)
        asyncio.run(switchtest.run(esp, dm, "idle"))
        assert switchtest.JOB["state"] == "done"
        r = switchtest.JOB["results"]
        assert r["eye_open"]["verdict"] == "ok"        # max(Δpulses=6, Δedges=12) ≥ 4
        assert r["eye_open"]["observed"] == 12
        assert r["eye_closed"]["verdict"] == "ok"      # Δclosed=60 ≥ 6
        assert r["eye_closed"]["observed"] == 60
        assert r["body_limit"]["verdict"] == "ok"      # 7 fwd, 7 bwd, both ≥ 3
        assert r["body_limit"]["observed_fwd"] == 7
        assert r["body_limit"]["observed_bwd"] == 7
        assert dm.stop_all_called
        assert dm.restore_calls == ["idle"]            # restored to the mode passed in
        assert switchtest.JOB["log"]                    # raw lines captured
        # stop_all must happen before any motor command is sent
        stop_idx = events.index(("stop_all",))
        first_cmd_idx = next(i for i, e in enumerate(events) if e[0] == "cmd")
        assert stop_idx < first_cmd_idx

    def test_dead_switches_fail(self):
        def dead(cmd):
            if cmd == "eye:status":
                return "OK: eye=open raw=1 pin=32 edges=2 phase=idle pulses=1 closed=100"
            if cmd == "limit:status":
                return "OK: body=open raw=1 pin=33 edges=0 debounce_ms=5"
            return "OK:"
        esp = FakeESP32(dead)
        dm = FakeDaemonMgr()
        asyncio.run(switchtest.run(esp, dm, "idle"))
        r = switchtest.JOB["results"]
        assert r["eye_open"]["verdict"] == "fail"
        assert r["eye_closed"]["verdict"] == "fail"
        assert r["body_limit"]["verdict"] == "fail"
        assert switchtest.JOB["state"] == "done"        # a failed switch is still a completed test

    def test_worse_direction_wins_for_body(self):
        calls = {"limit": 0}
        def one_sided(cmd):
            if cmd == "eye:status":
                return "OK: eye=open raw=1 pin=32 edges=20 phase=idle pulses=10 closed=200"
            if cmd == "limit:status":
                calls["limit"] += 1
                edges = {1: 0, 2: 7}.get(calls["limit"], 7)  # fwd Δ7, bwd Δ0
                return f"OK: body=open raw=1 pin=33 edges={edges}"
            return "OK:"
        esp = FakeESP32(one_sided)
        asyncio.run(switchtest.run(esp, FakeDaemonMgr(), "idle"))
        assert switchtest.JOB["results"]["body_limit"]["verdict"] == "fail"

    def test_esp32_connect_failure_sets_error_state_and_restores_daemon(self):
        """Connect-time failure remains realistic: the real persistent connection's
        __aenter__ calls socket.connect() unguarded, so it can raise directly
        (e.g. ECONNREFUSED) even though send_cmd() itself never does."""
        class RaisingESP32(FakeESP32):
            async def __aenter__(self):
                raise ConnectionRefusedError("connection reset")

        esp = RaisingESP32(healthy_responder())
        dm = FakeDaemonMgr()
        asyncio.run(switchtest.run(esp, dm, "idle"))
        assert switchtest.JOB["state"] == "error"
        assert "connection reset" in switchtest.JOB["error"]
        assert dm.restore_calls == ["idle"]             # daemon restored on the way out
        assert "motor1:stop:0" in esp.sent               # motors stopped on the way out

    def test_dead_link_mid_test_produces_error_state(self):
        """The real send_cmd() never raises — a dead link returns 'ERR: ...'
        strings. _cmd must treat a non-OK response as a failure, not as
        zero-deltas that silently read as three dead switches."""
        def flaky(cmd):
            if cmd == "eye:status":
                return "OK: eye=open raw=1 pin=32 edges=2 phase=idle pulses=1 closed=100"
            if cmd.startswith("eye:blink"):
                return "ERR: connection reset"
            return "OK:"
        esp = FakeESP32(flaky)
        dm = FakeDaemonMgr()
        asyncio.run(switchtest.run(esp, dm, "idle"))
        assert switchtest.JOB["state"] == "error"
        assert "eye:blink:3:180" in switchtest.JOB["error"]   # names the failing command
        assert "ERR: connection reset" in switchtest.JOB["error"]
        assert dm.restore_calls == ["idle"]

    def test_concurrent_guard_is_callers_job_but_state_resets(self):
        # run() called twice sequentially must fully reset results/log/error
        esp = FakeESP32(healthy_responder())
        asyncio.run(switchtest.run(esp, FakeDaemonMgr(), "idle"))
        first_log_len = len(switchtest.JOB["log"])
        esp2 = FakeESP32(healthy_responder())
        asyncio.run(switchtest.run(esp2, FakeDaemonMgr(), "idle"))
        assert len(switchtest.JOB["log"]) == first_log_len  # not doubled

    def test_daemon_stop_all_error_sets_error_state_and_restores(self):
        """If stop_all() raises, run() must not propagate, must set error state,
        and must still restore via sync_to_mode()."""
        class BrokenDaemonMgr(FakeDaemonMgr):
            async def stop_all(self):
                raise RuntimeError("daemon stop failed")

        esp = FakeESP32(healthy_responder())
        dm = BrokenDaemonMgr()
        # run() must not raise even though stop_all() does
        asyncio.run(switchtest.run(esp, dm, "idle"))
        assert switchtest.JOB["state"] == "error"
        assert "daemon stop failed" in switchtest.JOB["error"]
        assert dm.restore_calls == ["idle"]  # daemon must be restored in finally even if stop failed

    def test_daemon_restore_error_does_not_escape(self):
        """If sync_to_mode() raises in finally, run() must not propagate the exception."""
        class BrokenRestoreDaemonMgr(FakeDaemonMgr):
            async def sync_to_mode(self, mode):
                raise RuntimeError("daemon restore failed")

        esp = FakeESP32(healthy_responder())
        dm = BrokenRestoreDaemonMgr()
        # run() must not raise even though sync_to_mode() does
        asyncio.run(switchtest.run(esp, dm, "idle"))
        # Test completed successfully; the exception in restore was swallowed
        assert switchtest.JOB["state"] == "done"  # test itself succeeded

    def test_eye_poll_loop_exercises_multiple_iterations(self):
        """Verify the eye-poll loop waits for phase=idle instead of returning on first poll."""
        calls = {"eye": 0}

        def multi_poll(cmd):
            if cmd == "eye:status":
                calls["eye"] += 1
                if calls["eye"] == 1:  # baseline
                    return "OK: eye=open raw=1 pin=32 edges=2 phase=idle pulses=1 closed=100"
                if calls["eye"] == 2:  # first poll: still running (phase != idle)
                    return "OK: eye=open raw=1 pin=32 edges=6 phase=running pulses=3 closed=120"
                # subsequent polls: idle
                return "OK: eye=open raw=1 pin=32 edges=14 phase=idle pulses=7 closed=160"
            if cmd == "limit:status":
                return "OK: body=open raw=1 pin=33 edges=7 debounce_ms=5"
            if cmd.startswith("eye:blink"):
                return "OK: eye blink n=3 pwm=180 timeout=6000ms"
            if cmd.startswith("body:run"):
                return "OK: run forward pwm=255 for 4000ms"
            return "OK:"

        esp = FakeESP32(multi_poll)
        asyncio.run(switchtest.run(esp, FakeDaemonMgr(), "idle"))
        # Verify the loop iterated more than once (baseline + first poll where phase=running + second poll where phase=idle)
        assert calls["eye"] >= 3, f"expected at least 3 eye:status calls, got {calls['eye']}"
        assert switchtest.JOB["results"]["eye_open"]["observed"] == 12
        assert switchtest.JOB["state"] == "done"

    def test_cancellation_leaves_error_state_and_propagates(self):
        """Cancelling the task mid-run must not leave JOB stuck at 'running' —
        state must land on 'error' and CancelledError must still propagate so
        the wrapping asyncio.Task correctly reports as cancelled."""
        class SlowESP32(FakeESP32):
            async def send_cmd(self, cmd):
                self.sent.append(cmd)
                await asyncio.sleep(10)  # never completes before cancellation
                return self.responder(cmd)

        esp = SlowESP32(healthy_responder())
        dm = FakeDaemonMgr()

        async def scenario():
            task = asyncio.create_task(switchtest.run(esp, dm, "idle"))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        assert switchtest.JOB["state"] == "error"
        assert switchtest.JOB["error"] == "cancelled"
        assert dm.restore_calls == ["idle"]  # daemon still restored on cancellation
