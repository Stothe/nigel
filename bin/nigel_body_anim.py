#!/usr/bin/env python3
"""Body-only animation — random motor1 movements for N seconds.

Used by ask-bird during LLM cache-miss stalling to keep Nigel moving
while the LLM thinks. Takes duration in seconds as first argument.

Matches the body_runner pattern from nigel_beak_blink.py's body thread.
"""

import os
import socket
import sys
import time
import random

# NIGEL_ESP32_HOST is the real configuration — the service environment
# exports it everywhere this script runs, and the fallback below is only a
# last resort. It points at the local serial bridge (127.0.0.1), NOT a
# board hostname: the WiFi-era esp-1.local default was a trap that only
# worked because the env var always overrode it, and hardcoding a board
# went stale the moment the two boards were swapped — which happened again
# on 2026-08-01, keeping their hostnames, so the roles are the reverse of
# what the numbering suggests.
ESP32_IP = os.environ.get("NIGEL_ESP32_HOST", "127.0.0.1")
ESP32_PORT = int(os.environ.get("NIGEL_ESP32_PORT", "5000"))


def _send(cmd: str) -> None:
    """Fire-and-forget motor command — best effort, no retry."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(2)
        s.connect((ESP32_IP, ESP32_PORT))
        s.sendall((cmd + "\n").encode())
        s.recv(1024)
    except Exception:
        pass
    finally:
        try:
            s.close()
        except OSError:
            pass


def main() -> None:
    duration = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    end = time.time() + duration

    while time.time() < end:
        direction = random.choice(["forward", "backward"])
        pwm = random.randint(60, 200)
        dur = random.uniform(0.3, 3.0)

        remaining = end - time.time()
        dur = min(dur, max(0.2, remaining - 0.2))
        if dur < 0.2:
            break

        _send(f"motor1:{direction}:{pwm}")
        time.sleep(dur)
        _send("motor1:stop:0")

        pause = random.uniform(0.5, 3.0)
        remaining = end - time.time()
        pause = min(pause, max(0.2, remaining - 0.2))
        if pause < 0.2:
            break
        time.sleep(pause)

    _send("motor1:stop:0")


if __name__ == "__main__":
    main()