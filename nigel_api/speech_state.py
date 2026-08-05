"""Shared 'Nigel is speaking right now' flag.

Speech and idle animation both drive the SAME head motor — motor2, where
forward opens the beak and backward blinks the eyes. So a blink fired
mid-sentence physically steals the beak, and beak sync visibly hitches.

Rather than interleave them, playback raises this flag and the animation
daemons hold off until it drops. Kept in its own module so ``audio`` and
``daemon_manager`` can both use it without importing each other.

Counter-based rather than boolean so overlapping playbacks (or a nested
routine) can't have the inner one clear the flag while the outer is still
talking.
"""
import contextlib
import logging

logger = logging.getLogger(__name__)

_depth = 0


def is_speaking() -> bool:
    """True while any playback is in flight."""
    return _depth > 0


@contextlib.contextmanager
def speaking():
    """Mark Nigel as speaking for the duration of the block."""
    global _depth
    _depth += 1
    try:
        yield
    finally:
        _depth = max(0, _depth - 1)


def reset() -> None:
    """Force-clear the flag. For error recovery only — if a crash ever leaves
    the counter raised, the daemons would stay silent forever."""
    global _depth
    if _depth:
        logger.warning("speech_state: force-clearing a stuck counter (%d)", _depth)
    _depth = 0
