"""Web-triggered switch health check.

Drives the eye and body motors over the ESP32 TCP connection and judges the
three motion switches (eye pulser GPIO 32, eye closed GPIO 25, body limit
GPIO 33) from status-counter deltas. Expected signatures are measured values
from docs/electronics/SWITCHES_AND_MOTION_PRIMITIVES.md.
"""
import asyncio
import re
import time

_KV_RE = re.compile(r"(\w+)=(\S+)")


def parse_status(line: str) -> dict:
    """Extract key=value tokens from a firmware response line.

    Unknown keys pass through untouched so firmware field additions
    don't break the test.
    """
    return dict(_KV_RE.findall(line))


def field_int(d: dict, key: str) -> int:
    try:
        return int(d.get(key, 0))
    except ValueError:
        return 0


def verdict(delta: int, ok_at: int) -> str:
    if delta >= ok_at:
        return "ok"
    if delta > 0:
        return "low"
    return "fail"


# Waits are module constants so tests can zero them.
EYE_POLL_S = 0.5      # eye:status poll interval while the blink runs
EYE_POLL_TRIES = 16   # 16 × 0.5 s = 8 s, past the firmware's 6 s blink timeout
BODY_WAIT_S = 4.5     # body:run is 4000 ms; wait it out plus margin

# Thresholds and expected signatures (docs/electronics/SWITCHES_AND_MOTION_PRIMITIVES.md)
EYE_OPEN_OK = 4
EYE_CLOSED_OK = 6
BODY_OK = 3
EXPECTED_EYE_OPEN = "≥4 pulses over 3 blinks (~2/lid cycle)"
EXPECTED_EYE_CLOSED = "≥6 contacts over 3 blinks (~2/lid cycle)"
EXPECTED_BODY = "≥3 edges per 4 s run (~1.6–1.8/s at PWM 255)"

JOB = {
    "state": "idle",
    "phase": "",
    "started_at": 0.0,
    "results": {},
    "log": [],
    "error": None,
}


async def _cmd(conn, command: str) -> str:
    """Send a command, log it, and raise if the firmware didn't say OK.

    The real send_cmd() never raises — connection failures come back as
    "ERR: ..." strings (see esp32.py), so this is the only place that turns a
    dead link into an exception run()'s except clause can act on.
    """
    JOB["log"].append(f">>> {command}")
    resp = await conn.send_cmd(command)
    JOB["log"].append(resp)
    if not resp.startswith("OK"):
        raise RuntimeError(f"{command} -> {resp}")
    return resp


async def run(esp32, daemon_mgr, restore_mode: str) -> None:
    """Run the switch test. Mutates JOB; never raises except on cancellation.

    Caller is responsible for the one-at-a-time guard (main.py holds the
    task handle and 409s while it's still running).

    Daemons are in-process asyncio tasks driving the same motors this test
    measures, so they are fully stopped for the test's duration via
    daemon_mgr.stop_all() and restored afterwards via
    daemon_mgr.sync_to_mode(restore_mode) — the same mechanism
    /nigel/daemon/restart uses. restore_mode is the mode captured by the
    caller before the test started.
    """
    JOB.update(state="running", phase="starting", started_at=time.time(),
               results={}, log=[], error=None)
    try:
        try:
            await daemon_mgr.stop_all()  # daemons drive the same motors the test measures
        except Exception as e:
            JOB.update(state="error", phase="error", error=str(e))
            return

        async with esp32.persistent() as conn:
            JOB["phase"] = "baseline"
            base_eye = parse_status(await _cmd(conn, "eye:status"))
            base_limit = parse_status(await _cmd(conn, "limit:status"))

            JOB["phase"] = "eye blink"
            await _cmd(conn, "eye:blink:3:180")
            end_eye = base_eye
            for _ in range(EYE_POLL_TRIES):
                await asyncio.sleep(EYE_POLL_S)
                end_eye = parse_status(await _cmd(conn, "eye:status"))
                if end_eye.get("phase") == "idle":
                    break

            open_delta = max(
                field_int(end_eye, "pulses") - field_int(base_eye, "pulses"),
                field_int(end_eye, "edges") - field_int(base_eye, "edges"),
            )
            closed_delta = field_int(end_eye, "closed") - field_int(base_eye, "closed")
            JOB["results"]["eye_open"] = {
                "verdict": verdict(open_delta, EYE_OPEN_OK),
                "observed": open_delta,
                "expected": EXPECTED_EYE_OPEN,
            }
            JOB["results"]["eye_closed"] = {
                "verdict": verdict(closed_delta, EYE_CLOSED_OK),
                "observed": closed_delta,
                "expected": EXPECTED_EYE_CLOSED,
            }

            JOB["phase"] = "body forward"
            await _cmd(conn, "body:run:forward:255:4000")
            await asyncio.sleep(BODY_WAIT_S)
            mid_limit = parse_status(await _cmd(conn, "limit:status"))

            JOB["phase"] = "body backward"
            await _cmd(conn, "body:run:backward:255:4000")
            await asyncio.sleep(BODY_WAIT_S)
            end_limit = parse_status(await _cmd(conn, "limit:status"))

            fwd = field_int(mid_limit, "edges") - field_int(base_limit, "edges")
            bwd = field_int(end_limit, "edges") - field_int(mid_limit, "edges")
            JOB["results"]["body_limit"] = {
                "verdict": verdict(min(fwd, bwd), BODY_OK),
                "observed_fwd": fwd,
                "observed_bwd": bwd,
                "expected": EXPECTED_BODY,
            }
        JOB.update(state="done", phase="done")
    except asyncio.CancelledError:
        JOB.update(state="error", phase="error", error="cancelled")
        raise
    except Exception as e:
        JOB.update(state="error", phase="error", error=str(e))
        try:
            await esp32.send_cmd("motor1:stop:0")
        except Exception:
            pass  # best effort — the firmware's own run timeout also stops it
    finally:
        try:
            await daemon_mgr.sync_to_mode(restore_mode)
        except Exception:
            pass  # best effort — daemon may recover on its own
