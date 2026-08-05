#!/usr/bin/env python3
"""Sweep blink PWM on the bench board and measure lid-cycle time.

Answers one question: does blink PWM visibly change lid speed, or does the
mechanism run at essentially one speed once it moves at all? The firmware
measures each counted blink itself (cycle_ms in eye:status), so the numbers
are ISR-grade — WiFi latency never touches them.

Usage (from repo root, board defaults to esp-2 (bench) via NIGEL_ESP32_HOST):

    bin/blink_pwm_sweep.py
    bin/blink_pwm_sweep.py --pwms 140,160,180,200,225,255 --reps 3

Notes:
  * PWMs above 180 are honest only after the closed contact has been seen
    this boot; the sweep primes the cap first with eye:blink:1:180 (a
    capped counted blink — eye:close itself is refused while unseen), then
    re-references to true open.
  * A PWM too low to complete a cycle ends as firmware result=timeout; the
    firmware stops the motor itself, the sweep re-parks and moves on.
  * result/cycle_ms are sticky on the firmware, so a refused eye:blink
    command (ERR response) is recorded as (None, "rejected") rather than
    polling status and echoing the previous rep's numbers.
"""
import argparse
import asyncio
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from nigel_api.esp32 import ESP32Connection  # noqa: E402


def parse_eye_status(line: str) -> dict:
    """'OK: eye=open phase=idle ... cycle_ms=312' -> {'eye': 'open', ...}"""
    fields = {}
    for token in line.split():
        key, sep, value = token.partition("=")
        if sep:
            fields[key] = value
    return fields


async def wait_idle(esp, timeout: float = 4.0):
    """Poll eye:status until phase=idle; the parsed fields, or None on timeout."""
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        await asyncio.sleep(0.1)
        fields = parse_eye_status(await esp.send_cmd("eye:status"))
        if fields.get("phase") == "idle":
            return fields
    return None


async def sweep(esp, pwms, reps, settle: float = 1.5):
    """Counted blinks at each PWM; [(pwm, [(cycle_ms | None, result), ...])].

    cycle_ms is None whenever the blink did not complete cleanly (firmware
    result=timeout/aborted, host gave up polling: 'host_timeout', or the
    command itself was refused by the firmware: 'rejected').
    """
    # Lift the post-reboot 180 cap: eye:close is refused while the closed
    # switch has never fired, so prime with a capped counted blink instead —
    # eye:blink:1:180 is legal under the cap and a full cycle necessarily
    # crosses the closed contact (SWITCHES_AND_MOTION_PRIMITIVES.md).
    prime_resp = await esp.send_cmd("eye:blink:1:180")
    if prime_resp.startswith("OK:"):
        await wait_idle(esp)
        await esp.send_cmd("eye:open")
        await wait_idle(esp)
    else:
        print(f"cap priming refused: {prime_resp}", file=sys.stderr)

    rows = []
    for pwm in pwms:
        measurements = []
        for _ in range(reps):
            resp = await esp.send_cmd(f"eye:blink:1:{pwm}")
            if not resp.startswith("OK:"):
                # result/cycle_ms are sticky on the firmware — a rejected
                # command leaves the previous rep's values in place, so a
                # refused blink must never fall through to the status poll.
                measurements.append((None, "rejected"))
                continue
            fields = await wait_idle(esp)
            if fields is None:
                await esp.send_cmd("eye:stop")
                measurements.append((None, "host_timeout"))
            elif fields.get("result") == "done":
                measurements.append((int(fields.get("cycle_ms", "0")), "done"))
            else:
                measurements.append((None, fields.get("result", "?")))
            # Re-park so every rep starts from the same open reference.
            await esp.send_cmd("eye:open")
            await wait_idle(esp)
            await asyncio.sleep(settle)
        rows.append((pwm, measurements))
    return rows


def print_table(rows):
    print(f"{'PWM':>4}  {'cycle_ms per rep':<24} {'median':>7}  results")
    for pwm, measurements in rows:
        times = [ms for ms, _ in measurements if ms is not None]
        per_rep = ", ".join(str(ms) if ms is not None else "-"
                            for ms, _ in measurements)
        median = f"{statistics.median(times):.0f}" if times else "-"
        results = ",".join(result for _, result in measurements)
        print(f"{pwm:>4}  {per_rep:<24} {median:>7}  {results}")


async def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pwms", default="140,160,180,200,225,255",
                        help="comma-separated PWM values (default: %(default)s)")
    parser.add_argument("--reps", type=int, default=3,
                        help="blinks per PWM (default: %(default)s)")
    parser.add_argument("--settle", type=float, default=1.5,
                        help="seconds between reps (default: %(default)s)")
    args = parser.parse_args()
    pwms = [int(p) for p in args.pwms.split(",")]

    esp = ESP32Connection()
    print(f"Board: {esp.host}:{esp.port}")
    if not (await esp.send_cmd("ping")).startswith("OK:"):
        print("Board unreachable — is it powered and on WiFi?", file=sys.stderr)
        return 1
    rows = await sweep(esp, pwms, args.reps, args.settle)
    print_table(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
