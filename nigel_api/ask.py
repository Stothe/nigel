"""Ask-bird pipeline: get an answer and speak it.

On the Dell (prod), shells out to the local ask-bird binary, which handles
routines, caches, DB lookup, LLM, TTS, and audio playback in one process.

On Mac dev, there's no local Hermes/Kapu DB to dispatch against, so instead
of running a local binary, ask_pipeline() fetches the answer TEXT from the
Dell over SSH (ask-bird's NIGEL_ASK_TEXT_ONLY=1 mode — dispatch runs, but
TTS/playback/motor sync are skipped so nothing plays on the Dell), then
synthesizes and plays it locally via nigel-voice + play_wav().

Set NIGEL_ENABLE_ASK=1 to force-enable the pipeline on the Mac; set
NIGEL_DISABLE_ASK=1 to force the stub even on Linux. ask_pipeline() returns
a clear stub response when the pipeline is disabled. The rest of the API
(motor, audio, mode, config, daemons, routines) still works either way.
"""

import asyncio
import logging
import os
import shlex
import shutil
import signal
import sys
import time
from datetime import datetime

from .audio import play_wav

logger = logging.getLogger(__name__)


def _ask_bird_enabled() -> bool:
    """Whether to shell out to ask-bird from the API.

    On macOS the dev API defaults to off. Override with NIGEL_ENABLE_ASK=1
    to force-enable (useful when testing cache-hit paths on the Mac).
    On Linux (Dell prod) it's always on.
    """
    if os.environ.get("NIGEL_ENABLE_ASK", "").strip() == "1":
        return True
    if os.environ.get("NIGEL_DISABLE_ASK", "").strip() == "1":
        return False
    return sys.platform != "darwin"


def _use_remote_ask_bird() -> bool:
    """Whether to fetch the answer from the Dell over SSH instead of running
    a local ask-bird binary.

    True on macOS — there is no local Hermes/Kapu DB to dispatch against, so
    Mac dev always reaches across to the Dell for text once the pipeline is
    enabled (see _ask_bird_enabled()). False on Linux (Dell prod), where
    ask-bird runs locally end to end.
    """
    return sys.platform == "darwin"


REMOTE_ASK_BIRD_HOST = os.environ.get("NIGEL_REMOTE_ASK_BIRD_HOST", "nigel.local")
SYNTH_WAV = "/tmp/bird_out.wav"


# Resolve ask-bird at import time so the binary path is logged once. Even
# when disabled, knowing whether the binary exists is useful for diagnostics.
_ASK_BIRD = shutil.which("ask-bird") or os.path.expanduser("~/.local/bin/ask-bird")
if _ASK_BIRD and os.path.exists(_ASK_BIRD):
    logger.info("ask-bird binary: %s (enabled=%s)", _ASK_BIRD, _ask_bird_enabled())
else:
    _ASK_BIRD = None
    logger.info("ask-bird not found on this system")

_NIGEL_VOICE = shutil.which("nigel-voice") or os.path.expanduser("~/.local/bin/nigel-voice")
if not (_NIGEL_VOICE and os.path.exists(_NIGEL_VOICE)):
    logger.info("nigel-voice not found on this system — local synthesis will fail")
    _NIGEL_VOICE = None

HISTORY_LOG = os.path.expanduser("~/.nigel_cache/ask_history.log")

# Lines that should be excluded from the response text
WAV_CACHE_DIR = os.path.expanduser("~/.nigel_cache/wav_cache")
AUDIO_READY_MARKER = "AUDIO_READY"


def _is_wav_path(line: str) -> bool:
    """Check if a line is a WAV file path (not response text)."""
    stripped = line.strip()
    return stripped.startswith(WAV_CACHE_DIR) or stripped.endswith(".wav")


def _clean_response(stdout: str) -> str | None:
    """Extract the response text from ask-bird's stdout, filtering out noise.

    ask-bird outputs vary by dispatch path:
    - WAV paths for pool hits (greetings, taunts, stalling)
    - "AUDIO_READY" + answer for LLM hits
    - Recipe text for cache/DB hits
    - Nothing for routines (e.g. impersonation)
    """
    lines = stdout.splitlines()
    text_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == AUDIO_READY_MARKER:
            continue
        if _is_wav_path(stripped):
            continue
        # Skip "Audio:" lines from beakplay output (on stderr but
        # sometimes bleeds through)
        if stripped.startswith("Audio:") or stripped.startswith("Beak:"):
            continue
        if "Computing envelope" in stripped or "Starting audio" in stripped:
            continue
        if "Envelope:" in stripped or "Duration:" in stripped:
            continue
        if "Body:" in stripped or "[BODY]" in stripped:
            continue
        if stripped.startswith("threshold @") or stripped.startswith("Saving"):
            continue
        if "history..." in stripped or "completed" in stripped:
            continue
        if "API call failed" in stripped or "Provider returned error" in stripped:
            continue
        if stripped.startswith("HTTP 4") or stripped.startswith("HTTP 5"):
            continue
        text_lines.append(stripped)

    if text_lines:
        return " ".join(text_lines)
    return None


async def _run_subprocess(argv, timeout_s, env=None, stdout=asyncio.subprocess.PIPE,
                           kill_group=False):
    """Spawn *argv* and return (returncode, stdout, stderr), enforcing
    *timeout_s* on communicate().

    Shared by every subprocess call in this module (SSH to the Dell, the
    local ask-bird binary, nigel-voice) so the kill-on-timeout behavior only
    needs to be written once. On timeout, kills the child and awaits its
    exit — leaving it running would let a stalled process finish later and
    speak/write over whatever runs next — then re-raises asyncio.TimeoutError
    for the caller to turn into its own error dict. Other exceptions (e.g.
    FileNotFoundError from a missing binary) propagate unchanged; callers
    already catch broadly and build their own error dicts from them.

    kill_group: opt-in for children that are themselves shell scripts
    spawning their own children (e.g. speak-pi, which execs edge_tts then
    beakplay). Killing only the immediate process leaves those grandchildren
    running — they can still speak late over other audio. When True, the
    child is spawned in a new session (its own process group) and, on
    timeout, the whole group is sent SIGTERM first (via os.killpg) so a
    script's own `trap cleanup EXIT` gets a chance to run and remove its tmp
    files, then given a 1s grace period to exit; if it hasn't, the group is
    force-killed with SIGKILL. This mirrors the TERM-then-KILL idiom used
    for terminating children elsewhere in this codebase. A
    ProcessLookupError (group already gone) is swallowed at each killpg
    call. Default False — the ssh/ask-bird/nigel-voice callers are
    single-process and unaffected.
    """
    kwargs = {"stdout": stdout, "stderr": asyncio.subprocess.PIPE}
    if env is not None:
        kwargs["env"] = env
    if kill_group:
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
    try:
        stdout_data, stderr_data = await asyncio.wait_for(
            proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        if kill_group:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 1.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
        else:
            proc.kill()
            await proc.wait()
        raise
    return proc.returncode, stdout_data, stderr_data


async def _fetch_remote_text(question: str) -> dict:
    """Run ask-bird on the Dell in text-only mode over SSH and return the text.

    Mirrors ask_pipeline()'s local-subprocess contract: never raises, always
    returns a dict with "response", "duration_ms", "model", and — on
    timeout/failure — "error". model is "ask-bird" on a real text answer,
    "no-text" when dispatch matched a routine/pool hit with no text
    representation (expected, not a failure), "timeout" on an SSH/ask-bird
    hang, "error" on any other failure.
    """
    t0 = time.time()
    remote_cmd = f"env NIGEL_ASK_TEXT_ONLY=1 ask-bird {shlex.quote(question)}"
    try:
        returncode, stdout, stderr = await _run_subprocess(
            ["ssh", REMOTE_ASK_BIRD_HOST, remote_cmd], timeout_s=120)
    except asyncio.TimeoutError:
        duration_ms = (time.time() - t0) * 1000
        return {
            "response": "Sorry, I could not find an answer to that one.",
            "duration_ms": duration_ms,
            "model": "timeout",
            "error": f"ssh {REMOTE_ASK_BIRD_HOST} ask-bird timeout after 120s",
        }
    except Exception as e:
        duration_ms = (time.time() - t0) * 1000
        logger.exception("remote ask-bird SSH failed")
        return {
            "response": "Sorry, something went wrong.",
            "duration_ms": duration_ms,
            "model": "error",
            "error": str(e),
        }

    stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
    stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""

    if stderr_text:
        logger.debug("remote ask-bird stderr: %s", stderr_text[:500])

    duration_ms = (time.time() - t0) * 1000

    if returncode != 0:
        return {
            "response": "Sorry, something went wrong.",
            "duration_ms": duration_ms,
            "model": "error",
            "error": f"ssh {REMOTE_ASK_BIRD_HOST} ask-bird exited {returncode}: {stderr_text[:200]}",
        }

    response_text = _clean_response(stdout_text)

    if not response_text:
        return {
            "response": "Nigel would answer with a pre-recorded clip for that — no text in dev mode.",
            "duration_ms": duration_ms,
            "model": "no-text",
        }

    return {
        "response": response_text,
        "duration_ms": duration_ms,
        "model": "ask-bird",
    }


async def _synthesize_and_play(text: str, esp32) -> str | None:
    """Synthesize *text* locally via nigel-voice and play it through the
    existing playback path. Returns an error string on failure, None on
    success — never raises. Kept separate from the text-fetch step so a
    synthesis/playback failure is diagnosable independently of a successful
    Dell round trip (was it the network, the Dell, synthesis, or playback?).
    """
    if _NIGEL_VOICE is None:
        return "nigel-voice not found on this machine"

    # Render to a per-call path rather than nigel-voice's shared default.
    # nigel-voice wipes its output before writing, so two overlapping asks would
    # have the second one delete the first's audio mid-playback — and playback
    # is queued now, so "mid-playback" includes sitting in the queue.
    out_wav = f"{SYNTH_WAV[:-4]}_{os.getpid()}_{int(time.time() * 1000)}.wav"

    try:
        returncode, _, stderr = await _run_subprocess(
            [_NIGEL_VOICE, text], timeout_s=30,
            env={**os.environ, "NIGEL_VOICE_OUT": out_wav},
            stdout=asyncio.subprocess.DEVNULL,
        )
    except asyncio.TimeoutError:
        return "nigel-voice synthesis timed out after 30s"
    except Exception as e:
        logger.exception("local nigel-voice synthesis failed")
        return str(e)

    if returncode != 0 or not os.path.exists(out_wav):
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
        return f"nigel-voice failed: {stderr_text[:200] or 'no output WAV'}"

    try:
        # No beak arguments — play_wav reads them from nigel.conf.
        await play_wav(esp32, out_wav)
    except Exception as e:
        logger.exception("local playback failed")
        return f"playback failed: {e}"
    finally:
        for leftover in (out_wav, f"{out_wav[:-4]}.tts.wav",
                         f"{out_wav[:-4]}.prompt.txt"):
            try:
                os.remove(leftover)
            except OSError:
                pass

    return None


def _log_qa(question: str, response: str, duration_ms: float):
    """Log question and answer to ask_history.log."""
    try:
        os.makedirs(os.path.dirname(HISTORY_LOG), exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        entry = (
            f"[{timestamp}] Q: {question}\n"
            f"[{timestamp}] A: {response}  ({duration_ms:.0f}ms)\n\n"
        )
        with open(HISTORY_LOG, "a") as f:
            f.write(entry)
    except Exception as e:
        logger.warning("Failed to log Q&A: %s", e)


async def ask_pipeline(question: str, esp32=None) -> dict:
    """Full ask-bird pipeline: get an answer and (except on the Dell) speak it.

    On the Dell (prod), shells out to the local ask-bird binary, which
    handles routing, TTS, playback, and motor sync itself end to end — esp32
    is unused on this path.

    On Mac dev (when enabled — see _ask_bird_enabled()), fetches the answer
    TEXT from the Dell over SSH in text-only mode, then synthesizes and
    plays it locally via nigel-voice + play_wav(), using esp32 to target
    whichever board this dev instance is pointed at. Pass esp32=None to
    fetch text only (e.g. from tests that don't care about playback).

    Args:
        question: The user's question.
        esp32: ESP32Connection to play synthesized audio through (Mac dev
            remote branch only). None skips synthesis/playback.

    Returns:
        dict with keys: response, duration_ms, model, error (if any).
    """
    if not _ask_bird_enabled():
        return {
            "response": "ask-bird stub (ask-bird disabled on Mac dev API)",
            "duration_ms": 0.0,
            "model": "stub",
            "error": (
                "ask-bird disabled on Mac dev API. Test individual routines via "
                "/nigel/routine/<name> or play WAVs via /nigel/audio/play instead. "
                "Set NIGEL_ENABLE_ASK=1 to force-enable the full pipeline."
            ),
        }

    if _use_remote_ask_bird():
        result = await _fetch_remote_text(question)
        if result["model"] == "ask-bird" and esp32 is not None:
            synth_error = await _synthesize_and_play(result["response"], esp32)
            if synth_error:
                result = {**result, "error": synth_error}
        if "error" not in result:
            _log_qa(question, result["response"], result["duration_ms"])
        return result

    if _ASK_BIRD is None:
        return {
            "response": "ask-bird stub (ask-bird binary not found)",
            "duration_ms": 0.0,
            "model": "stub",
            "error": "ask-bird binary not found.",
        }

    t0 = time.time()

    try:
        _, stdout, stderr = await _run_subprocess(
            [_ASK_BIRD, question], timeout_s=120)
    except asyncio.TimeoutError:
        duration_ms = (time.time() - t0) * 1000
        return {
            "response": "Sorry, I could not find an answer to that one.",
            "duration_ms": duration_ms,
            "model": "timeout",
            "error": "ask-bird timeout after 120s",
        }
    except Exception as e:
        duration_ms = (time.time() - t0) * 1000
        logger.exception("ask-bird subprocess failed")
        return {
            "response": "Sorry, something went wrong.",
            "duration_ms": duration_ms,
            "model": "error",
            "error": str(e),
        }

    stdout_text = stdout.decode("utf-8", errors="replace") if stdout else ""
    stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""

    if stderr_text:
        logger.debug("ask-bird stderr: %s", stderr_text[:500])

    response_text = _clean_response(stdout_text)

    duration_ms = (time.time() - t0) * 1000

    if not response_text:
        return {
            "response": "Nigel played your request over the speakers.",
            "duration_ms": duration_ms,
            "model": "ask-bird",
        }
    _log_qa(question, response_text, duration_ms)

    return {
        "response": response_text,
        "duration_ms": duration_ms,
        "model": "ask-bird",
    }