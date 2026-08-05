"""Routine registry — callable routines by name for modes, API, and ask-bird."""

import asyncio
import json
import logging
import os
import random
import subprocess
from typing import Awaitable, Callable

from .ask import _run_subprocess

logger = logging.getLogger(__name__)

RoutineFunc = Callable[..., Awaitable[None]]

# Prod locations of the pool cache and its background refresher. Module-level
# (rather than inlined at the call sites) so tests can point them at a tmp
# dir instead of the real ~/.nigel_cache.
RECOMMEND_CACHE = "~/.nigel_cache/recommend_cache.json"
POOL_REFRESH_SCRIPT = "~/.local/bin/refresh_nigel_pool.py"

# Ceiling on one speak-pi invocation (TTS render + queued playback). Generous
# because playback is serialized API-side and a clip legitimately waits for
# the ones ahead of it; this exists so a hung TTS cannot stall the auto-daemon
# loop forever, not to bound normal latency. speak-pi's own beakplay shells
# out to curl with --max-time 180, so a legitimately queued clip can already
# take close to that long before speak-pi returns; 60 could kill it mid-queue.
# 200 gives that curl budget plus render/queue slack while still bounding a
# real hang.
SPEAK_PI_TIMEOUT_S = 200


class RoutineManager:
    """Registry of named routines that can be called from daemons, API, or ask-bird.

    Each routine is an async callable registered by name. Daemons, API endpoints,
    and (via curl) ask-bird can all call the same routine the same way.
    """

    def __init__(self):
        self._routines: dict[str, RoutineFunc] = {}
        self._pool_routines: dict[str, dict] = {}  # pool_name -> cached info

    def register(self, name: str, func: RoutineFunc):
        """Register an async callable as a named routine."""
        self._routines[name] = func
        logger.info("Routine registered: %s", name)

    def register_pool_routine(self, pool_name: str, esp32=None, play_wav_func=None):
        """Register a pool-backed routine that reads from recommend_cache,
        plays the WAV, and refreshes.

        This creates a callable that:
        1. Reads a random entry from the pool in recommend_cache.json
        2. Plays the WAV with beak sync
        3. Fires pool_refresh_bg in background
        """
        async def _call():
            cache_path = os.path.expanduser(RECOMMEND_CACHE)
            try:
                with open(cache_path) as f:
                    cache = json.load(f)
            except Exception:
                logger.warning("Pool routine '%s': cannot read cache", pool_name)
                return

            pool = cache.get(pool_name, [])
            if not isinstance(pool, list) or len(pool) == 0:
                logger.warning("Pool routine '%s': empty pool", pool_name)
                return

            entry = random.choice(pool)

            # Entry is a WAV path (output_format: wav) or text
            if isinstance(entry, str) and os.path.exists(entry):
                # It's a WAV file — play it. No beak arguments: play_wav reads
                # them from nigel.conf. This used to pass beak_offset alone,
                # which meant every routine chatty auto-mode fires ran at the
                # hardcoded threshold_pct of 75 while the tuned value was 70 —
                # right code path, wrong settings.
                if play_wav_func and esp32:
                    try:
                        await play_wav_func(esp32, entry, quick=True)
                    except Exception as e:
                        logger.warning("Pool routine '%s': play failed: %s",
                                       pool_name, e)
                else:
                    # No fallback player here on purpose. There used to be a
                    # bare paplay call, which would have played this routine
                    # with a completely still beak — the exact silent-degradation
                    # failure the old beakplay was rewritten to stop. If a pool
                    # routine is ever registered without these, that is a wiring
                    # bug and should be loud.
                    logger.error(
                        "Pool routine '%s' registered without esp32/play_wav_func "
                        "— refusing to play '%s' with no beak sync",
                        pool_name, os.path.basename(entry))
            else:
                # Text entry — shell out to speak-pi. Bounded and killed on
                # timeout like every sibling path: this used to await the
                # child with no timeout at all, so one hung TTS stalled the
                # auto-daemon loop forever. kill_group=True because speak-pi
                # is a shell script that execs edge_tts then beakplay —
                # killing just the shell would leave those grandchildren
                # running to speak the routine late over other audio. On
                # timeout the whole group gets SIGTERM first (with a 1s
                # grace period) so speak-pi's own EXIT trap gets to run and
                # clean up its tmp files, falling back to SIGKILL only if it
                # doesn't exit in time.
                text = str(entry).strip()
                if text:
                    try:
                        await _run_subprocess(
                            ["speak-pi", text],
                            timeout_s=SPEAK_PI_TIMEOUT_S,
                            stdout=subprocess.DEVNULL,
                            kill_group=True,
                        )
                    except asyncio.TimeoutError:
                        logger.warning(
                            "Pool routine '%s': speak-pi timed out after %ss",
                            pool_name, SPEAK_PI_TIMEOUT_S)
                    except Exception as e:
                        logger.warning("Pool routine '%s': speak failed: %s",
                                       pool_name, e)

            # Fire background refresh. The used entry is passed by identity
            # (its exact value), not by index: an index captured here goes
            # stale if another refresher pops an earlier entry first, and the
            # refresher would then evict the wrong entry. The refresher
            # find-and-pops the matching entry under its lock and silently
            # no-ops if it is already gone.
            refresh_script = os.path.expanduser(POOL_REFRESH_SCRIPT)
            if os.path.exists(refresh_script):
                subprocess.Popen(
                    [refresh_script, pool_name, "--used-entry", str(entry)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

        # Store the pool info for reference
        name = pool_name.lstrip("_")
        self._pool_routines[name] = {"pool_name": pool_name}
        self.register(name, _call)
        logger.info("Pool routine registered: %s -> %s", name, pool_name)

    async def call(self, name: str, **kwargs):
        """Call a routine by name. Silently no-ops if not found."""
        func = self._routines.get(name)
        if func is None:
            logger.warning("Routine not found: %s", name)
            return
        await func(**kwargs)

    def list_names(self) -> list[str]:
        """Return all registered routine names."""
        return list(self._routines.keys())

    def list_pool_routines(self) -> list:
        """Return registered pool routines with pool names."""
        return [
            {"name": name, **info}
            for name, info in self._pool_routines.items()
        ]


async def _weather_routine():
    """Auto-mode weather routine: picks random tropical locale, fetches live weather,
    generates Nigel quip via LLM, speaks it. No caching.
    """
    weather_script = os.path.expanduser("~/.local/bin/nigel_weather.py")
    if not os.path.exists(weather_script):
        weather_script = os.path.expanduser("~/nigel-ask-bird/bin/nigel_weather.py")

    try:
        # _run_subprocess kills the child on timeout before re-raising —
        # wait_for alone abandons it to finish later and speak over whatever
        # runs next.
        _rc, stdout, _ = await _run_subprocess(
            ["python3", weather_script, "random"], timeout_s=20,
        )
        lines = stdout.decode().strip().split("\n")
        if not lines or not lines[0]:
            logger.warning("Weather routine: empty response")
            return

        weather_line = lines[0]

        _rc, stdout, _ = await _run_subprocess(
            [
                "hermes", "chat", "-s", "tiki-chatter",
                "-q", (
                    f"You are Nigel, a tiki-bar bartender parrot. "
                    f"The actual current weather just came in: {weather_line}. "
                    f"Reply with ONE short, witty sentence about the weather there "
                    f"— a tiki bartender's take. Mention the location name naturally. "
                    f"Be dry, in-character, maybe a bit grumpy about the humidity "
                    f"or pleased about the heat. Do NOT quote the sentence. "
                    f"One sentence only."
                ),
                "-Q",
            ],
            timeout_s=90,
        )
        lines = [l for l in stdout.decode().strip().split("\n") if l.strip()]
        line = lines[0] if lines else ""

        if not line or any(s in line for s in ("session_id", "API call failed", "HTTP 4", "HTTP 5")):
            line = f"Right then. {weather_line}. Not bad for a parrot, I suppose."

        line = line.replace("**", "").replace("*", "").replace("__", "")
        logger.info("Weather routine: %s", line)

        # Bounded like every other child await in this file — a TTS hung on
        # a network stall would otherwise block the auto-daemon loop forever.
        # The enclosing except asyncio.TimeoutError logs the timeout.
        await _run_subprocess(
            ["speak-pi", line],
            timeout_s=SPEAK_PI_TIMEOUT_S,
            stdout=subprocess.DEVNULL,
            kill_group=True,
        )

    except asyncio.TimeoutError:
        logger.warning("Weather routine timed out")
    except Exception as e:
        logger.warning("Weather routine failed: %s", e)
