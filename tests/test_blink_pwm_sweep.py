"""Tests for the PWM sweep dev tool.

bin/ is not a package, so the script is loaded by file path. Only the pure
sequencing/parsing logic is tested; the live sweep runs against esp-1.
"""
import asyncio
import importlib.util
import pathlib

_SCRIPT = pathlib.Path(__file__).parent.parent / "bin" / "blink_pwm_sweep.py"
_spec = importlib.util.spec_from_file_location("blink_pwm_sweep", _SCRIPT)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)

IDLE_DONE = (
    "OK: eye=open raw=1 pin=32 edges=1 held_ms=5 phase=idle pulses=1 "
    "closed=1 cycles=1 closed_sw=yes closed_raw=1 closed_pin=25 want=0 "
    "result=done cycle_ms=312 debounce_ms=5"
)
IDLE_TIMEOUT = IDLE_DONE.replace("result=done", "result=timeout")
RUNNING = IDLE_DONE.replace("phase=idle", "phase=running")


class FakeESP32:
    def __init__(self, status_script=None, default_status=IDLE_DONE):
        self.commands = []
        self.status_script = list(status_script or [])
        self.default_status = default_status

    async def send_cmd(self, cmd):
        self.commands.append(cmd)
        if cmd == "eye:status":
            if self.status_script:
                return self.status_script.pop(0)
            return self.default_status
        return "OK: ack"


def test_parse_eye_status():
    fields = sweep_mod.parse_eye_status(IDLE_DONE)
    assert fields["phase"] == "idle"
    assert fields["cycle_ms"] == "312"
    assert fields["result"] == "done"


def test_sweep_records_cycle_ms_per_rep():
    esp = FakeESP32()
    rows = asyncio.run(sweep_mod.sweep(esp, pwms=[200, 255], reps=2, settle=0))
    assert [pwm for pwm, _ in rows] == [200, 255]
    for _, reps in rows:
        assert reps == [(312, "done"), (312, "done")]
    # cap priming (eye:blink:1:180, not eye:close, which the firmware
    # refuses while the closed switch is unseen) happened before the sweep
    assert esp.commands[0] == "eye:blink:1:180"
    prime_idx = esp.commands.index("eye:blink:1:180")
    first_sweep_blink = next(i for i, c in enumerate(esp.commands)
                             if c.startswith("eye:blink") and i != prime_idx)
    assert prime_idx < first_sweep_blink
    assert "eye:blink:1:200" in esp.commands
    assert "eye:blink:1:255" in esp.commands


class RejectingESP32(FakeESP32):
    """Refuses eye:blink commands above a threshold PWM, as the firmware
    does when the closed switch is unseen and blink PWM is cap-limited."""

    def __init__(self, max_pwm=180, **kwargs):
        super().__init__(**kwargs)
        self.max_pwm = max_pwm

    async def send_cmd(self, cmd):
        self.commands.append(cmd)
        if cmd.startswith("eye:blink:"):
            pwm = int(cmd.rsplit(":", 1)[-1])
            if pwm > self.max_pwm:
                return f"ERR: blink pwm max {self.max_pwm} until closed switch seen"
        if cmd == "eye:status":
            if self.status_script:
                return self.status_script.pop(0)
            return self.default_status
        return "OK: ack"


def test_sweep_records_rejected_when_blink_refused():
    # max_pwm=180 lets the eye:blink:1:180 primer through (lifting the cap
    # would normally raise it, but the fake keeps it fixed to force a
    # rejection on the sweep's own 255 command below).
    esp = RejectingESP32(max_pwm=180)
    rows = asyncio.run(sweep_mod.sweep(esp, pwms=[255], reps=2, settle=0))
    assert rows[0] == (255, [(None, "rejected"), (None, "rejected")])
    assert esp.commands.count("eye:blink:1:255") == 2
    # a rejected command must not be followed by a status poll/re-park —
    # sticky firmware result/cycle_ms would otherwise be misread as success.
    # Only the cap-priming sequence (blink:1:180, status, open, status)
    # touches eye:status/eye:open; nothing follows either rejected rep.
    assert esp.commands == [
        "eye:blink:1:180", "eye:status", "eye:open", "eye:status",
        "eye:blink:1:255", "eye:blink:1:255",
    ]


def test_sweep_firmware_timeout_recorded_without_cycle_ms():
    esp = FakeESP32(default_status=IDLE_TIMEOUT)
    rows = asyncio.run(sweep_mod.sweep(esp, pwms=[140], reps=1, settle=0))
    assert rows[0][1] == [(None, "timeout")]


def test_sweep_host_timeout_path_with_eye_stop(monkeypatch):
    """Exercise the host_timeout path: wait_idle returns None, eye:stop sent."""
    esp = FakeESP32(default_status=RUNNING)
    # Monkeypatch wait_idle to use a short timeout so the test runs fast.
    original = sweep_mod.wait_idle
    monkeypatch.setattr(sweep_mod, "wait_idle",
                       lambda esp, timeout=0.2: original(esp, timeout))

    rows = asyncio.run(sweep_mod.sweep(esp, pwms=[140], reps=1, settle=0))

    # Should record (None, "host_timeout") for each rep when wait_idle times out.
    assert rows[0] == (140, [(None, "host_timeout")])
    # Verify that eye:stop was sent when timeout occurred.
    assert "eye:stop" in esp.commands
