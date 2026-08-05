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
import re
import shlex
import shutil
import signal
import sys
import time
from datetime import datetime

from .audio import play_wav, playback_generation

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


async def _synthesize(text: str) -> tuple[str | None, str | None]:
    """Render *text* to a fresh temp WAV via nigel-voice. Returns
    (wav_path, error) — never raises; wav_path is None iff error is not.

    Split out of _synthesize_and_play so Speak n Spell can render chunks
    ahead of playback (see speak_synthesize_job()) without also playing them.
    """
    if _NIGEL_VOICE is None:
        return None, "nigel-voice not found on this machine"

    # Render to a per-call path rather than nigel-voice's shared default.
    # nigel-voice wipes its output before writing, so two overlapping calls
    # would have the second one delete the first's audio mid-playback — and
    # playback is queued now, so "mid-playback" includes sitting in the queue.
    out_wav = f"{SYNTH_WAV[:-4]}_{os.getpid()}_{int(time.time() * 1000)}.wav"

    try:
        returncode, _, stderr = await _run_subprocess(
            [_NIGEL_VOICE, text], timeout_s=30,
            env={**os.environ, "NIGEL_VOICE_OUT": out_wav},
            stdout=asyncio.subprocess.DEVNULL,
        )
    except asyncio.TimeoutError:
        return None, "nigel-voice synthesis timed out after 30s"
    except Exception as e:
        logger.exception("local nigel-voice synthesis failed")
        return None, str(e)

    if returncode != 0 or not os.path.exists(out_wav):
        stderr_text = stderr.decode("utf-8", errors="replace") if stderr else ""
        return None, f"nigel-voice failed: {stderr_text[:200] or 'no output WAV'}"

    return out_wav, None


def _remove_synth_artifacts(wav_path: str):
    """Delete a rendered WAV and the sidecar files nigel-voice writes
    alongside it (.tts.wav, .prompt.txt) — see NIGEL_VOICE_OUT in
    nigel-voice. Safe to call even if some/all are already gone."""
    for path in (wav_path, f"{wav_path[:-4]}.tts.wav", f"{wav_path[:-4]}.prompt.txt"):
        try:
            os.remove(path)
        except OSError:
            pass


async def _synthesize_and_play(text: str, esp32) -> str | None:
    """Synthesize *text* locally via nigel-voice and play it through the
    existing playback path. Returns an error string on failure, None on
    success — never raises. Kept separate from the text-fetch step so a
    synthesis/playback failure is diagnosable independently of a successful
    Dell round trip (was it the network, the Dell, synthesis, or playback?).
    """
    out_wav, error = await _synthesize(text)
    if error:
        return error

    try:
        # No beak arguments — play_wav reads them from nigel.conf.
        await play_wav(esp32, out_wav)
    except Exception as e:
        logger.exception("local playback failed")
        return f"playback failed: {e}"
    finally:
        _remove_synth_artifacts(out_wav)

    return None


# ── Speak n Spell ──
# Say arbitrary text verbatim, bypassing ask_pipeline()'s LLM/routing/cache
# layer entirely. Single-job state (not a job-ID registry) because this
# dashboard is single-operator — see docs/superpowers/specs/
# 2026-08-05-speak-n-spell-design.md.

_speak_job = {"state": "idle", "done": 0, "total": 0, "chunks": [], "error": None}

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _split_speech_chunks(text: str) -> list[str]:
    """Split *text* into sentence-sized chunks for sequential synthesis.

    Falls back to the whole trimmed string as a single chunk when there's no
    terminal punctuation to split on (e.g. a short phrase with no period).
    """
    stripped = text.strip()
    if not stripped:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(stripped) if p.strip()]
    return parts or [stripped]


def _speak_cleanup_job():
    """Delete any WAV files (and their nigel-voice sidecar files) belonging
    to the current job and clear the list. Safe to call when there's
    nothing to clean."""
    for path in _speak_job["chunks"]:
        _remove_synth_artifacts(path)
    _speak_job["chunks"] = []


def speak_prepare(text: str) -> tuple[int, dict]:
    """Start a new speak-n-spell job for *text*: split it into chunks and
    mark the job "synthesizing". Returns (chunk count, job dict).

    Synthesis itself is NOT run here — pass the returned job dict to
    speak_synthesize_job() as a detached background task right after, so the
    HTTP handler can return the chunk count immediately while rendering
    continues in the background. Discards any WAVs left over from a
    previous prepared-but-unplayed job.

    Returns the job dict rather than requiring the caller to read the
    _speak_job global: asyncio.create_task() schedules a coroutine but does
    not run its body immediately, so if speak_synthesize_job() read the
    global itself when it first got scheduling time, two prepare() calls in
    quick succession could both end up with their tasks reading the SAME
    (second) job — neither task's identity guard would ever fire, since both
    agree with the current global, and both would render into one job's
    chunks list. Capturing the dict here, at call time, eliminates that race
    by construction rather than narrowing its window.
    """
    global _speak_job
    _speak_cleanup_job()
    chunks = _split_speech_chunks(text)
    job = {
        "state": "synthesizing", "done": 0, "total": len(chunks),
        "chunks": [], "error": None, "pending": chunks,
    }
    _speak_job = job
    return len(chunks), job


async def speak_synthesize_job(job: dict):
    """Background task: render every chunk speak_prepare() queued into
    *job*, in order, updating it as each one lands. Never raises — a
    synthesis failure is recorded into the job's "error" field instead, and
    the loop stops there rather than skipping ahead to later chunks.

    Takes the job dict as an explicit parameter — captured by the CALLER at
    speak_prepare() time — rather than reading the _speak_job module global
    when this coroutine's body first runs. See speak_prepare()'s docstring
    for why reading the global here instead would reopen the exact race
    this signature exists to close.

    After each chunk renders, also checks whether this job has since been
    superseded (job is not _speak_job). If so, nothing will ever read this
    job's chunks list again — the WAV just rendered, and any already
    collected, would otherwise leak on disk forever — so it cleans those up
    and stops rather than wasting further synthesis on a job nobody will
    play.
    """
    for chunk_text in job["pending"]:
        wav_path, error = await _synthesize(chunk_text)
        if job is not _speak_job:
            if wav_path:
                _remove_synth_artifacts(wav_path)
            for leftover in job["chunks"]:
                _remove_synth_artifacts(leftover)
            return
        if error:
            job["state"] = "error"
            job["error"] = error
            return
        job["chunks"].append(wav_path)
        job["done"] += 1
    job["state"] = "ready"


def speak_status() -> dict:
    """Snapshot of the current job for polling. Omits internal fields
    (`chunks` full paths, `pending`) that the frontend has no use for."""
    return {
        "state": _speak_job["state"],
        "done": _speak_job["done"],
        "total": _speak_job["total"],
        "error": _speak_job["error"],
    }


def _speak_finish(job: dict):
    """Clean up and reset *job* to idle — but only if it's still the
    current job. If a newer speak_prepare() has already superseded it
    (reassigned _speak_job to a different dict), touching the global here
    would corrupt the new job's in-progress state instead of resetting the
    one that actually just finished playing.
    """
    global _speak_job
    if job is not _speak_job:
        return
    _speak_cleanup_job()
    _speak_job["state"] = "idle"
    _speak_job["done"] = 0
    _speak_job["total"] = 0


def _speak_finish_after_success(job: dict):
    """Handle end-of-job bookkeeping after a FULLY successful play — the
    only exit path from speak_play() that keeps the rendered WAVs around
    instead of deleting them, so the same prepared script can be replayed
    immediately without re-synthesizing.

    If *job* is still the current job, reset its state back to "ready"
    (leaving chunks/done/total untouched — they're still valid, the audio
    is still on disk and still fully rendered) rather than resetting to
    idle and deleting files the way _speak_finish() does. The next
    speak_prepare() call will clean these WAVs up via
    _speak_cleanup_job(), same as it already does for any unplayed
    prepared job — no separate cleanup path is needed.

    If *job* has since been superseded (a new speak_prepare() landed while
    this one was playing), there is no "ready" state left to restore it
    to — nothing will ever read or play this job again, and nothing else
    will ever clean up its files, so they'd leak on disk forever. Clean
    them up directly here instead, mirroring how speak_synthesize_job()
    cleans up a superseded job's own renders.
    """
    if job is not _speak_job:
        for wav_path in job["chunks"]:
            _remove_synth_artifacts(wav_path)
        return
    job["state"] = "ready"


async def speak_play(esp32) -> dict:
    """Play the current job's prepared chunks in order.

    Requires _speak_job["state"] == "ready" — the /nigel/speak/play endpoint
    is expected to check speak_status() first and reject with 409 before
    calling this, but this function also guards it directly since it never
    raises either way.

    Bails early if /nigel/audio/stop lands mid-sequence: play_wav() silently
    drops the one clip that was interrupted or queued rather than raising,
    so without checking playback_generation() between chunks a stop would
    only cut whichever chunk was playing at that instant and the loop would
    sail on into the next one.

    Captures the job dict once at the start and operates on it (job["chunks"])
    for the rest of the function, then hands it to a finish helper at every
    exit path rather than resetting the _speak_job global directly. If a
    speak_prepare() call lands while this loop is mid-flight, _speak_job gets
    reassigned to a new dict — resetting/cleaning up via the global at that
    point would stomp the NEW job's in-progress state instead of the one that
    actually just finished playing.

    The stop-detected and playback-exception exit paths call _speak_finish()
    — clean up the WAVs and reset to "idle", as before. The success exit
    path calls _speak_finish_after_success() instead: it leaves the WAVs on
    disk and resets state to "ready" (rather than "idle") so the same
    prepared script can be replayed immediately without re-synthesizing.
    """
    if _speak_job["state"] != "ready":
        return {"ok": False, "error": f"nothing ready to play (state={_speak_job['state']})"}

    job = _speak_job
    t0 = time.time()
    generation = playback_generation()

    for wav_path in job["chunks"]:
        if playback_generation() != generation:
            _speak_finish(job)
            return {"ok": False, "error": "stopped"}
        try:
            await play_wav(esp32, wav_path)
        except Exception as e:
            logger.exception("speak_play: playback failed")
            _speak_finish(job)
            return {"ok": False, "error": f"playback failed: {e}"}

    duration_ms = (time.time() - t0) * 1000
    _speak_finish_after_success(job)
    return {"ok": True, "duration_ms": duration_ms}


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