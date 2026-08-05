"""Nigel mode state machine — single source of truth."""
import os
import logging
from datetime import datetime, timezone
from pydantic import BaseModel

from .config import read_timeouts, MtimeCache

logger = logging.getLogger(__name__)

CACHE_DIR = os.path.expanduser("~/.nigel_cache")
MODE_FILE = os.path.join(CACHE_DIR, "mode")
ACTIVITY_FILE = os.path.join(CACHE_DIR, "mode_last_activity")

VALID_MODES = {"awake", "idle", "annoying", "auto"}

# Default fallback chain (mode -> fallback on timeout)
FALLBACK = {
    "idle": "awake",
    "annoying": "idle",
    "auto": "idle",
}

DEFAULT_TIMEOUTS = {
    "idle": 14400,
    "annoying": 1800,
    "auto": 1800,
}


class ModeState(BaseModel):
    mode: str
    time_remaining: int | None = None
    fallback: str | None = None


def _read_mode() -> str:
    if os.path.exists(MODE_FILE):
        return open(MODE_FILE, "r").read().strip()
    return "awake"


def _write_mode(mode: str):
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(MODE_FILE, "w") as f:
        f.write(mode + "\n")


def _read_timeouts() -> dict:
    """Effective per-mode timeout dict.

    Base is DEFAULT_TIMEOUTS: 'auto' has no field on config.TimeoutsConfig
    (it isn't exposed by the /nigel/config/timeouts endpoint either) so it
    always keeps its DEFAULT_TIMEOUTS value. idle/annoying are layered on top
    from timeouts.conf via config.read_timeouts() — the shared, corruption-
    guarded, mtime-cached reader also used by /nigel/config, so this used to
    be two independent parsers of the same file that could drift (one
    unguarded, here) and now is one.
    """
    timeouts = dict(DEFAULT_TIMEOUTS)
    timeouts.update(read_timeouts().model_dump())
    return timeouts


def _load_last_activity() -> float | None:
    if os.path.exists(ACTIVITY_FILE):
        try:
            return float(open(ACTIVITY_FILE, "r").read().strip())
        except (ValueError, OSError):
            return None
    return None


# mode_last_activity is re-read every 5s forever by the mode-timeout loop as
# well as on every mode endpoint hit, so it's mtime-cached like timeouts.conf
# (see config.MtimeCache).
_activity_cache = MtimeCache(lambda: ACTIVITY_FILE, _load_last_activity)


def _read_last_activity() -> float | None:
    return _activity_cache.get()


def _write_last_activity():
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(ACTIVITY_FILE, "w") as f:
        f.write(str(int(datetime.now(timezone.utc).timestamp())) + "\n")
    _activity_cache.invalidate()


class ModeManager:
    """Manages the mode state machine and timeout checking."""

    def __init__(self):
        self._mode = _read_mode()

    @property
    def mode(self) -> str:
        return self._mode

    async def set_mode(self, new_mode: str) -> ModeState:
        """Set mode, write files, update activity timestamp."""
        new_mode = new_mode.lower()
        if new_mode not in VALID_MODES:
            raise ValueError(
                f"Invalid mode: {new_mode}. Valid: {', '.join(sorted(VALID_MODES))}"
            )

        self._mode = new_mode
        _write_mode(new_mode)
        _write_last_activity()
        logger.info(f"Mode -> {new_mode}")
        return await self.get_state()

    async def get_state(self) -> ModeState:
        """Get current mode with timeout info."""
        timeout = _read_timeouts().get(self._mode, 0)
        fallback = FALLBACK.get(self._mode) if timeout > 0 else None

        if timeout > 0:
            last = _read_last_activity()
            if last:
                elapsed = int(datetime.now(timezone.utc).timestamp()) - int(last)
                remaining = max(0, timeout - elapsed)
            else:
                remaining = timeout
        else:
            remaining = None

        return ModeState(mode=self._mode, time_remaining=remaining, fallback=fallback)

    async def touch(self):
        """Refresh activity timestamp (called on user interaction)."""
        _write_last_activity()

    async def check_timeout(self):
        """Check if current mode has timed out.

        Returns:
            The fallback mode to transition to, or None if no timeout.
        """
        state = await self.get_state()
        if state.time_remaining is not None and state.time_remaining <= 0 and state.fallback:
            logger.info("Mode '%s' timed out -> '%s'", self._mode, state.fallback)
            return state.fallback
        return None