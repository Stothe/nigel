"""Nigel API — consolidated control daemon for Nigel the bartender bird."""
import json
import os
import random
import time
import logging
import asyncio
import wave
from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .esp32 import ESP32Connection
from .modes import ModeManager
from .config import (
    read_nigel_conf,
    write_nigel_conf,
    read_timeouts,
    write_timeouts,
    read_idle_conf,
    write_idle_conf,
    read_annoying_conf,
    write_annoying_conf,
    read_auto_modes,
    write_auto_modes,
    AutoModeConfig,
    AutoModeSchema,
    AutoModeRoutine,
    NigelConfig,
    TimeoutsConfig,
    IdleConfig,
    AnnoyingConfig,
)
from . import bodycam, performance, switchtest
from .motor import MotorCommand
from .audio import (play_wav, stop_playback, talking_body_loop, drain_pending,
                    animate_until_speaking, animate_while_thinking, wav_duration)
from .routines import _weather_routine
from .daemon_manager import DaemonManager
from .ask import ask_pipeline, speak_prepare, speak_synthesize_job, speak_status, speak_play
from . import home_assistant, speech_state

logger = logging.getLogger(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

esp32 = ESP32Connection()
mode_mgr = ModeManager()
daemon_mgr = DaemonManager(esp32)
_timeout_check_task: asyncio.Task | None = None

# Strong references for detached ("fire and forget") background tasks. A
# bare asyncio.create_task() result with nothing else holding it can be
# garbage-collected mid-flight — asyncio itself only holds a weak reference.
# Keeping it here until the task finishes is what makes create_task-and-drop
# safe. See _fire_and_forget().
_background_tasks: set[asyncio.Task] = set()

app = FastAPI(title="Nigel API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve the dashboard UI
_static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(_static_dir):
    app.mount("/nigel/ui", StaticFiles(directory=_static_dir, html=True), name="ui")

# Redirect root to the dashboard
@app.get("/")
async def root():
    return RedirectResponse(url="/nigel/ui/")

START_TIME = time.time()


async def _check_timeout_loop():
    """Periodically check if the current mode has timed out."""
    logger.info("Timeout check loop started")
    try:
        while True:
            await asyncio.sleep(5)
            try:
                fallback = await mode_mgr.check_timeout()
                if fallback:
                    # Re-check that mode hasn't been manually changed since we
                    # computed the timeout — prevents race with manual mode
                    # switches via API or dashboard.
                    state = await mode_mgr.get_state()
                    if state.time_remaining is not None and state.time_remaining <= 0 and state.fallback:
                        logger.info("Mode timeout: '%s' -> '%s'",
                                    mode_mgr.mode, fallback)
                        await mode_mgr.set_mode(fallback)
                        await daemon_mgr.sync_to_mode(fallback)
            except Exception:
                logger.exception("Timeout check cycle failed, continuing")
    except asyncio.CancelledError:
        logger.info("Timeout check loop stopped")


def _find_pool_config() -> str | None:
    """Locate pool_config.json, checking the deployed copy first.

    ~/.local/bin/pool_config.json is what startup() registers pool routines
    from — bin/refresh_nigel_pool.py writes there too — so it's the
    deployed, currently-in-effect copy and is treated as authoritative.
    ~/.nigel_cache and the repo's bin/ are checked after it purely as
    fallbacks. startup() and available_pools() both call this
    single helper so the registered routines and the dashboard's pool list
    can never diverge by reading two different files.
    """
    for path in (
        os.path.expanduser("~/.local/bin/pool_config.json"),
        os.path.expanduser("~/.nigel_cache/pool_config.json"),
        os.path.expanduser("~/nigel-ask-bird/bin/pool_config.json"),
    ):
        if os.path.exists(path):
            return path
    return None


@app.on_event("startup")
async def startup():
    # Fire-and-forget: ESP32 reachability must never gate whether the API
    # comes up. /nigel/status already reports `connected` as live-polled
    # state, not a boot precondition (see esp32.py's connected property).
    _fire_and_forget(esp32.connect(), name="esp32-connect")

    # Register pool-based routines from pool_config.json
    pool_config_path = _find_pool_config()
    if pool_config_path:
        try:
            with open(pool_config_path) as f:
                pc = json.load(f)
            for pool_name in pc.get("pools", {}):
                daemon_mgr.routines.register_pool_routine(
                    pool_name, esp32=esp32, play_wav_func=play_wav
                )
            logger.info("Registered %d pool routines", len(daemon_mgr.routines.list_names()))
        except Exception as e:
            logger.warning("Failed to register pool routines: %s", e)

    # Register weather routine (no pool, real-time fetches)
    daemon_mgr.routines.register("weather", _weather_routine)

    # Seed a default "chatty" schema if none exist
    auto_cfg = read_auto_modes()
    if not auto_cfg.schemas:
        auto_cfg.schemas["chatty"] = AutoModeSchema(
            label="Chatty",
            timeout=3600,
            fallback="idle",
            routine_interval_min=60,
            routine_interval_max=300,
            motor_pwm_min=80,
            motor_pwm_max=200,
            motor_dur_min=0.3,
            motor_dur_max=1.5,
            blink_interval_min=8,
            blink_interval_max=20,
            double_blink_chance=0.15,
            blink_pwm=150,
            routines=[
                AutoModeRoutine(pool="_bartender_chat", label="Bartender Chat", weight=0.30),
                AutoModeRoutine(pool="_tiki_facts", label="Tiki Fact", weight=0.20),
                AutoModeRoutine(pool="_tiki_tall_tales", label="Tiki Tall Tale", weight=0.20),
                AutoModeRoutine(pool="_origin_stories", label="Origin Story", weight=0.15),
                AutoModeRoutine(pool="weather", label="Weather Report", weight=0.15),
            ],
        )
        write_auto_modes(auto_cfg)
        logger.info("Seeded default 'chatty' auto schema")

    # Don't restore annoying mode on startup
    if mode_mgr.mode == "annoying":
        await mode_mgr.set_mode("awake")
        logger.warning("Startup: downgraded 'annoying' -> 'awake' to avoid daemon crash loop")

    # If mode is "auto", check there's an active schema before restoring
    if mode_mgr.mode == "auto":
        auto_cfg = read_auto_modes()
        if not auto_cfg.active_schema or not auto_cfg.schemas.get(auto_cfg.active_schema):
            logger.warning("Startup: auto mode but no active/valid schema, falling back to awake")
            await mode_mgr.set_mode("awake")

    # Restore daemon state to match the mode file on disk
    await daemon_mgr.sync_to_mode(mode_mgr.mode)
    global _timeout_check_task
    _timeout_check_task = asyncio.create_task(_check_timeout_loop())


@app.on_event("shutdown")
async def shutdown():
    global _timeout_check_task
    if _timeout_check_task and not _timeout_check_task.done():
        _timeout_check_task.cancel()
        try:
            await _timeout_check_task
        except asyncio.CancelledError:
            pass
        _timeout_check_task = None
    await daemon_mgr.stop_all()
    await esp32.close()
    await home_assistant.close_client()


# ── Request Models ──


class AskRequest(BaseModel):
    question: str


class SpeakRequest(BaseModel):
    text: str


class EyeBlinkRequest(BaseModel):
    pwm: int = 150   # reliable full blink; 80-140 slow band; 255 overshoots
    count: int = 1


class BeakTestRequest(BaseModel):
    wav_path: str = ""
    """Optional explicit WAV path. Empty = auto-pick from cache or generate tone."""
    beak_offset: float = -0.15
    threshold_pct: int = 75
    beak_pwm: int = 255
    quick: bool = False


# ── ESP32 ──


@app.get("/nigel/ping")
async def ping():
    """Check if the ESP32 is reachable."""
    resp = await esp32.send_cmd("ping")
    return {"esp32": resp, "connected": esp32.connected}


# ── Mode ──


@app.get("/nigel/mode")
async def get_mode():
    return await mode_mgr.get_state()


@app.get("/nigel/speech/state")
async def get_speech_state():
    """Read-only: is Nigel speaking right now?

    Exists for out-of-process listeners (the wake word service) that must
    not trigger on Nigel's own voice. speech_state itself is in-process.
    """
    return {"speaking": speech_state.is_speaking()}


@app.post("/nigel/mode")
async def set_mode(mode: str):
    try:
        state = await mode_mgr.set_mode(mode)
        await daemon_mgr.sync_to_mode(mode)
        return state
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/nigel/touch")
async def touch():
    """Refresh activity timestamp — called on user interaction."""
    await mode_mgr.touch()
    return {"touched": True}


# ── Daemon ──


@app.get("/nigel/daemon")
async def daemon_status():
    """Show daemon process state."""
    return daemon_mgr.get_status()


@app.post("/nigel/daemon/pause")
async def pause_idle():
    """No-op, kept for API compatibility (see daemon_manager.pause_idle)."""
    await daemon_mgr.pause_idle()
    return daemon_mgr.get_status()


@app.post("/nigel/daemon/resume")
async def resume_idle():
    """No-op, kept for API compatibility (see daemon_manager.resume_idle)."""
    await daemon_mgr.resume_idle()
    return daemon_mgr.get_status()


# ── Config ──


@app.get("/nigel/config")
async def get_config():
    """Read all config (hot-reloaded from disk each call)."""
    return {
        "nigel": read_nigel_conf().model_dump(),
        "timeouts": read_timeouts().model_dump(),
        "idle": read_idle_conf().model_dump(),
        "annoying": read_annoying_conf().model_dump(),
    }


@app.put("/nigel/config/nigel")
async def update_nigel_config(patch: dict):
    """Merge the given fields into nigel.conf and return the result.

    This is a PARTIAL update: fields you leave out keep their current values.
    It used to take a whole NigelConfig, which meant a body like
    {"audio_volume": 0.8} — exactly what the volume slider sends — had pydantic
    fill in the absent fields with defaults, silently resetting every beak
    setting on every volume change.
    """
    current = read_nigel_conf().model_dump()
    unknown = [k for k in patch if k not in current]
    if unknown:
        raise HTTPException(status_code=400,
                            detail=f"Unknown field(s): {', '.join(unknown)}")
    current.update(patch)
    try:
        cfg = NigelConfig(**current)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    write_nigel_conf(cfg)
    return read_nigel_conf()


@app.put("/nigel/config/timeouts")
async def update_timeouts(cfg: TimeoutsConfig):
    """Write and return timeouts.conf."""
    write_timeouts(cfg)
    return read_timeouts()


@app.get("/nigel/config/idle")
async def get_idle_config():
    """Read idle daemon config."""
    return read_idle_conf()


@app.put("/nigel/config/idle")
async def update_idle_config(cfg: IdleConfig):
    """Write idle.conf and return the saved config."""
    write_idle_conf(cfg)
    return read_idle_conf()


@app.get("/nigel/config/annoying")
async def get_annoying_config():
    """Read annoying daemon config."""
    return read_annoying_conf()


@app.put("/nigel/config/annoying")
async def update_annoying_config(cfg: AnnoyingConfig):
    """Write annoying.conf and return the saved config."""
    write_annoying_conf(cfg)
    return read_annoying_conf()


# ── Daemon restart ──


@app.post("/nigel/daemon/restart")
async def restart_daemon():
    """Restart the current mode's daemon, re-reading config from disk."""
    await daemon_mgr.sync_to_mode(mode_mgr.mode)
    return {"restarted": True, "mode": mode_mgr.mode}


def _fire_and_forget(coro, name: str | None = None) -> asyncio.Task:
    """Schedule `coro` as a detached background task that survives GC.

    A bare `asyncio.create_task(coro)` whose result nobody keeps a reference
    to can be garbage-collected mid-flight — asyncio's own bookkeeping only
    holds a weak reference. Stashing the task in the module-level
    `_background_tasks` set, and having it remove itself via
    `add_done_callback` once it finishes, is what makes create-and-drop
    actually safe.

    Any exception the task raises is logged here. Without this, an
    unretrieved exception on a detached task surfaces only as an "exception
    was never retrieved" warning the next time the garbage collector happens
    to run — nowhere near the request that triggered it.
    """
    task = asyncio.create_task(coro, name=name)
    _background_tasks.add(task)

    def _on_done(t: asyncio.Task):
        _background_tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.warning("Background task %s failed", name or t.get_name(),
                            exc_info=t.exception())

    task.add_done_callback(_on_done)
    return task


# ── Ask ──


@app.post("/nigel/ask")
async def ask(req: AskRequest):
    """Ask Nigel a question. Full pipeline: LLM → TTS → audio playback → log.

    ESP32 connections are per-command (no persistent hold), so
    nigel_beak_blink.py and other scripts can connect freely.

    Returns JSON with response text and timing.
    """
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty")

    # Refresh activity timestamp — user interaction resets mode timeout
    await mode_mgr.touch()

    # Pause idle daemon during processing (avoids motor conflicts)
    await daemon_mgr.pause_idle()

    try:
        result = await ask_pipeline(question, esp32)
        # Narrow the eyes at whoever just asked. ask_pipeline has finished
        # playback by this point, so motor2 is free. Fired detached
        # (_fire_and_forget), not awaited: the squint hold runs 1.5-4.5s, and
        # awaiting it here left the dashboard on "Thinking..." with the Ask
        # button disabled long after Nigel had already finished speaking.
        # The try/except here only guards the roll and the task creation
        # itself; a failure inside the detached squint_beat() is caught and
        # logged by _fire_and_forget's own done-callback, not here. See
        # squint_beat() for how it coexists with the (no-op) idle-daemon
        # pause and with concurrent firmware lid commands.
        try:
            if random.random() < read_nigel_conf().squint_after_answer_chance:
                _fire_and_forget(daemon_mgr.squint_beat(), name="post-answer-squint")
        except Exception:
            logger.warning("Post-answer squint failed", exc_info=True)
        return result
    finally:
        try:
            await daemon_mgr.resume_idle()
        except Exception:
            logger.exception("Failed to resume idle daemon")


@app.post("/nigel/ask-with-alexa-tts")
async def ask_with_alexa_tts(req: AskRequest):
    """Ask Nigel a question, then have Alexa respond too.

    Uses the same text-fetch + local-synth pipeline as /nigel/ask (see
    ask_pipeline()) instead of a bespoke SSH+SCP round trip — the previous
    implementation copied a WAV rendered on the Dell back to this machine,
    which broke when the file path or timing didn't line up (the WAV either
    didn't exist yet or played through the wrong device).

    Creates the funny interaction: Nigel answers, then the office Echo
    responds with the actual time.

    Returns JSON with Nigel's response and Alexa's response.
    """
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty")

    await mode_mgr.touch()
    await daemon_mgr.pause_idle()

    try:
        nigel_result = await ask_pipeline(question, esp32)

        alexa_response = None
        if nigel_result["model"] == "ask-bird" and "time" in question.lower():
            try:
                from datetime import datetime
                import subprocess

                # Blink + body motion while thinking. The blink is the
                # firmware-counted primitive (eye:blink), not a host-timed
                # motor2:backward run — WiFi jitter is tens of ms and the lid
                # cycle is ~150 ms, so only the ESP32 can time it. Speed comes
                # from the idle config so dashboard tuning applies here too.
                try:
                    await asyncio.gather(
                        daemon_mgr.blink_eyes(read_idle_conf().blink_pwm),
                        esp32.send_cmd("body:run:forward:180:400")
                    )
                except Exception as e:
                    logger.warning("Gesture failed: %s", e)

                # Short pause after Nigel's main response
                await asyncio.sleep(0.2)

                # Get current time and Alexa volume
                now = datetime.now()
                time_str = now.strftime("It is %I:%M %p")

                saved_volume = None
                try:
                    saved_volume = await home_assistant.alexa_get_volume("office_2")
                except Exception:
                    saved_volume = 0.5  # Default fallback

                # Fire Alexa commands: save volume → crank to 90% → speak → restore
                logger.info("Queueing Alexa response: %s (saved volume: %.1f)", time_str, saved_volume)
                async def alexa_sequence():
                    try:
                        # Boost to 90%
                        await home_assistant.alexa_set_volume(volume=14, device="office_2")  # 14/15 ≈ 93%
                        await asyncio.sleep(0.1)
                        await home_assistant.alexa_speak(time_str)
                        await asyncio.sleep(1.5)  # Wait for Alexa to finish speaking
                        # Restore previous volume
                        old_volume_0_15 = int(saved_volume * 15)
                        await home_assistant.alexa_set_volume(volume=old_volume_0_15, device="office_2")
                    except Exception as e:
                        logger.warning("Alexa sequence failed: %s", e)

                alexa_task = asyncio.create_task(alexa_sequence())

                # Play pre-cached "Fine. Alexa, what time is it?" while Alexa preps
                logger.info("Nigel: Fine. Alexa, what time is it?")
                cached_ask = "/tmp/nigel_fine_ask_cached.wav"
                if os.path.exists(cached_ask):
                    try:
                        await play_wav(
                            esp32, cached_ask,
                            beak_offset=read_nigel_conf().beak_offset,
                            threshold_pct=read_nigel_conf().beak_threshold_pct,
                            beak_pwm=read_nigel_conf().beak_pwm,
                        )
                    except Exception as e:
                        logger.warning("Cached audio playback failed: %s", e)
                else:
                    logger.warning("Cached ask audio not found: %s", cached_ask)

                # Wait for Alexa to finish
                try:
                    await asyncio.wait_for(alexa_task, timeout=10.0)
                except asyncio.TimeoutError:
                    logger.warning("Alexa response timed out")
                except Exception as e:
                    logger.warning("Alexa response failed: %s", e)

                alexa_response = f"Alexa: {time_str}"
            except Exception as e:
                logger.warning("Alexa failed: %s", e)
                alexa_response = f"(error: {str(e)[:40]})"

        return {
            "nigel_response": nigel_result["response"],
            "alexa_response": alexa_response,
            "model": nigel_result["model"],
            "error": nigel_result.get("error"),
        }
    finally:
        try:
            await daemon_mgr.resume_idle()
        except Exception:
            logger.exception("Failed to resume idle daemon")


# ── Speak n Spell ──


@app.post("/nigel/speak/prepare")
async def speak_prepare_endpoint(req: SpeakRequest):
    """Start rendering *text* to speech verbatim, no LLM involved.

    Returns immediately with the chunk count; synthesis runs detached in the
    background and is polled via /nigel/speak/status. Starting a new prepare
    call discards any previously prepared-but-unplayed audio (see
    speak_prepare()'s docstring).
    """
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text must not be empty")

    await mode_mgr.touch()

    total, job = speak_prepare(text)
    _fire_and_forget(speak_synthesize_job(job), name="speak-synthesize")
    return {"total": total}


@app.get("/nigel/speak/status")
async def speak_status_endpoint():
    """Poll target for the prepare progress bar."""
    return speak_status()


@app.post("/nigel/speak/play")
async def speak_play_endpoint():
    """Play the prepared speak-n-spell audio. Requires a prior successful
    /nigel/speak/prepare — 409s if nothing is ready yet.
    """
    if speak_status()["state"] != "ready":
        raise HTTPException(status_code=409, detail="Nothing ready to play — prepare first")

    await mode_mgr.touch()

    await daemon_mgr.pause_idle()
    try:
        return await speak_play(esp32)
    finally:
        try:
            await daemon_mgr.resume_idle()
        except Exception:
            logger.exception("Failed to resume idle daemon")


# ── Motor ──


@app.post("/nigel/motor")
async def motor_control(cmd: MotorCommand):
    """Send a raw motor command to the ESP32."""
    esp32_cmd = cmd.to_esp32_cmd()
    resp = await esp32.send_cmd(esp32_cmd)
    return {"command": esp32_cmd, "response": resp}


@app.get("/nigel/gestures")
async def list_gestures():
    """The calibrated gesture vocabulary, plus where the cam currently is."""
    try:
        odo = await esp32.send_cmd("body:odo")
    except Exception:
        odo = ""
    phase = bodycam.phase_from_odo(odo or "")
    return {
        "phase": phase,
        "phase_known": phase is not None,
        "gestures": {
            name: {
                "direction": d, "start": lo, "end": hi, "description": desc,
                "duration_ms": bodycam.gesture_duration_ms(name),
            }
            for name, (d, lo, hi, desc) in bodycam.GESTURES.items()
        },
        "poses": {
            name: {"direction": d, "phase": p, "confidence": conf,
                   "description": desc}
            for name, (d, p, conf, desc) in bodycam.POSES.items()
        },
    }


@app.post("/nigel/gesture/flourish_burst")
async def flourish_burst(repeats: int | None = None, pwm: int | None = None,
                         span: float | None = None):
    """Repeated body movement. Omit any argument to have it chosen at random.

    Was `flap_burst`. It does not flap the wings and never could: the cam moves
    them 14% of span at peak while the same rotation drives body tilt and head,
    so it reads as small wing movement with head nods. See §6e.

    Randomising by default is the point — precision buys no appearance here, and
    a burst that varies reads as alive where a fixed one reads as a loop.
    """
    if repeats is not None and not 1 <= repeats <= 20:
        raise HTTPException(status_code=400, detail="repeats must be 1-20")
    if pwm is not None and not bodycam.MIN_PWM <= pwm <= 255:
        raise HTTPException(
            status_code=400,
            detail=f"pwm must be {bodycam.MIN_PWM}-255 (below {bodycam.MIN_PWM} "
                   "the period is unmeasured, so stroke length would be wrong)")
    if span is not None and not 0.01 <= span <= 0.5:
        raise HTTPException(status_code=400, detail="span must be 0.01-0.5")
    return await daemon_mgr.flourish_burst(repeats=repeats, pwm=pwm, span=span)


@app.post("/nigel/gesture/oscillate")
async def oscillate(lo: float, hi: float, repeats: int = 4, pwm: int = 255,
                    label: str = "oscillate"):
    """Rock back and forth across an arbitrary phase window.

    For finding motions we have not named yet. A narrow window near 0.04-0.12
    gives small wing movement; a wider one reaching into the bow region
    (0.225-0.475) rocks the body, because wings and tilt share one rotation.
    """
    if not 1 <= repeats <= 20:
        raise HTTPException(status_code=400, detail="repeats must be 1-20")
    if not bodycam.MIN_PWM <= pwm <= 255:
        raise HTTPException(status_code=400,
                            detail=f"pwm must be {bodycam.MIN_PWM}-255")
    return await daemon_mgr.oscillate(lo=lo, hi=hi, repeats=repeats,
                                      pwm=pwm, label=label)


@app.post("/nigel/body/home")
async def body_home(pwm: int = 120):
    """Home the body cam so gestures have a known phase to plan from.

    Normally needed only once after a power cycle — the cam holds position
    unpowered and coast is negligible, so the reference survives idle periods.
    """
    ok = await daemon_mgr._ensure_homed(pwm)
    phase = await daemon_mgr._current_phase()
    return {"homed": ok, "phase": phase}


@app.post("/nigel/gesture/{name}")
async def run_gesture(name: str, pwm: int = 120):
    """Perform one named gesture now.

    Delegates to the daemon manager so it shares the same phase-aware execution
    path the idle daemon uses — a separate implementation here would drift from
    it, and positioning is the subtle part.
    """
    if name not in bodycam.GESTURES:
        raise HTTPException(status_code=404, detail=f"unknown gesture {name}")
    ok = await daemon_mgr._run_gesture(name, pwm)
    return {"gesture": name, "pwm": pwm, "ok": ok}


@app.post("/nigel/stop")
async def stop_all():
    """Emergency stop — both motors immediately."""
    await esp32.stop_all()
    return {"stopped": True}


# ── Audio ──


@app.post("/nigel/audio/play")
async def play_audio(wav_path: str, quick: bool = False,
                     threshold_pct: int | None = None,
                     min_gap_ms: int | None = None):
    """Play a WAV file with beak envelope sync.

    Beak parameters are read from nigel.conf (hot-reloaded each call).
    threshold_pct overrides nigel.conf's beak_threshold_pct for this one
    playback only — for a clip whose own dynamic range needs a different
    percentile than every other sound the bird makes (e.g. one long track
    that mixes quiet narration with loud effects), rather than nudging the
    global default and making everything else more twitchy too.
    min_gap_ms overrides nigel.conf's beak_min_gap_ms for this one playback
    only — for a clip whose windows merge into long hangs at the global gap
    setting (see smooth_open_states in audio.py).
    """
    if not os.path.exists(wav_path):
        raise HTTPException(status_code=404, detail=f"File not found: {wav_path}")

    cfg = read_nigel_conf()
    if threshold_pct is None:
        threshold_pct = cfg.beak_threshold_pct
    await play_wav(esp32, wav_path,
                   beak_offset=cfg.beak_offset,
                   threshold_pct=threshold_pct,
                   beak_pwm=cfg.beak_pwm,
                   quick=quick,
                   min_gap_ms=min_gap_ms)
    return {"played": wav_path, "beak_offset": cfg.beak_offset,
            "threshold_pct": threshold_pct, "beak_pwm": cfg.beak_pwm,
            "min_gap_ms": min_gap_ms if min_gap_ms is not None else cfg.beak_min_gap_ms}


# ── Demo playback ──

def _resolve_demo_dir() -> str:
    """Locate the demo WAVs, preferring the repo's demo/ directory.

    ``*.wav`` is gitignored, so demo audio never travels with a clone or a
    git-based deploy — a fresh checkout has an empty demo/ and the Demo card
    comes up blank. ~/.nigel_cache/demo is where the bird's audio library
    actually lives, so fall back to it when the repo copy has no WAVs.
    """
    repo_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo")
    if os.path.isdir(repo_dir) and any(f.lower().endswith(".wav") for f in os.listdir(repo_dir)):
        return repo_dir
    cache_dir = os.path.expanduser("~/.nigel_cache/demo")
    if os.path.isdir(cache_dir):
        return cache_dir
    return repo_dir


DEMO_DIR = _resolve_demo_dir()

# Background playback task, so the HTTP call returns immediately instead of
# blocking for the length of the audio (the demo runs ~22s).
_demo_task: asyncio.Task | None = None


@app.get("/nigel/demo/list")
async def demo_list():
    """WAV files available in demo/, newest-looking name order."""
    if not os.path.isdir(DEMO_DIR):
        return {"demos": [], "dir": DEMO_DIR}
    names = sorted(f for f in os.listdir(DEMO_DIR) if f.lower().endswith(".wav"))
    return {"demos": names, "dir": DEMO_DIR}


@app.post("/nigel/demo/play")
async def demo_play(name: str = "demo_full.wav", gestures: bool = True):
    """Start a demo WAV with beak sync, without blocking the request.

    Returns as soon as playback starts; poll /nigel/demo/status or hit
    /nigel/audio/stop to interrupt.
    """
    global _demo_task

    # Reject path traversal — name must be a plain filename inside demo/.
    if os.path.basename(name) != name:
        raise HTTPException(status_code=400, detail="name must be a bare filename")
    wav_path = os.path.join(DEMO_DIR, name)
    if not os.path.exists(wav_path):
        raise HTTPException(status_code=404, detail=f"No such demo: {name}")

    if _demo_task and not _demo_task.done():
        raise HTTPException(status_code=409, detail="Already playing — stop first")

    cfg = read_nigel_conf()

    # Plan the body performance BEFORE playback starts. Planning needs the cam's
    # current phase, and it needs to be done up front so the first approach can
    # already be under way when the audio begins.
    schedule = []
    dropped = []
    phase = None
    plan_error = None
    if gestures:
        try:
            odo = await esp32.send_cmd("body:odo")
            phase = bodycam.phase_from_odo(odo or "")
            schedule, dropped, _cues = performance.plan_for(name, phase)
            if phase is None:
                # Silent failure would be the worst outcome here: the demo plays
                # normally with a motionless body and nothing says why.
                plan_error = "cam phase unknown — home the body first"
                logger.info("Performance: %s, skipping gestures for %s",
                            plan_error, name)
        except FileNotFoundError:
            plan_error = "no transcript — run bin/transcribe_demos.py"
            logger.info("Performance: %s (%s)", plan_error, name)
        except Exception:
            plan_error = "planning failed, see logs"
            logger.exception("Performance planning failed for %s", name)
            schedule, dropped = [], []

    # Playback is serialized now, so speech already in progress would hold the
    # lock while the gesture schedule below started on time — the body would
    # perform against silence and the audio would arrive late. A demo is an
    # explicitly-requested foreground action, so take the floor rather than
    # queue for it. Same spirit as the 409 above: stop first, then play.
    await stop_playback(esp32)

    async def _run():
        try:
            tasks = [play_wav(esp32, wav_path,
                              beak_offset=cfg.beak_offset,
                              threshold_pct=cfg.beak_threshold_pct,
                              beak_pwm=cfg.beak_pwm)]
            if schedule:
                # Started together so schedule times are relative to the same
                # instant playback begins.
                tasks.append(performance.run_schedule(esp32, schedule, logger))
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("demo playback failed: %s", name)

    _demo_task = asyncio.create_task(_run())
    return {"playing": name, "beak_offset": cfg.beak_offset,
            "threshold_pct": cfg.beak_threshold_pct, "beak_pwm": cfg.beak_pwm,
            "gestures": sum(1 for e in schedule if e["kind"] == "gesture"),
            "gestures_dropped": len(dropped),
            "gestures_enabled": gestures,
            "phase_known": phase is not None,
            "gesture_note": plan_error}


@app.get("/nigel/demo/status")
async def demo_status():
    playing = bool(_demo_task and not _demo_task.done())
    return {"playing": playing}


@app.post("/nigel/audio/stop")
async def audio_stop():
    """Stop audio playback and the beak (leaves other motors alone)."""
    global _demo_task
    was = await stop_playback(esp32)
    if _demo_task and not _demo_task.done():
        _demo_task.cancel()
        was = True
    _demo_task = None
    return {"stopped": was}


@app.post("/nigel/audio/drain")
async def audio_drain():
    """Drop queued sounds but let the one playing finish.

    ask-bird calls this when the LLM answer arrives: the stalling clip
    already out of the beak plays to its natural end, everything queued
    behind it is dropped, and the answer — requested right after — queues
    next in line. /nigel/audio/stop remains the hard cut for Ctrl+C.
    """
    drain_pending()
    return {"drained": True}


# ── Talking body test ──

_body_test_task: asyncio.Task | None = None


@app.post("/nigel/body/test")
async def body_test(seconds: float = 8.0):
    """Run talking-body gestures for a few seconds, with no audio.

    Lets the cadence be tuned without sitting through a whole utterance:
    adjust, Test, watch, repeat. Uses the saved config, so Save first.
    """
    global _body_test_task
    seconds = max(1.0, min(30.0, seconds))

    if _body_test_task and not _body_test_task.done():
        raise HTTPException(status_code=409, detail="Body test already running")

    cfg = read_nigel_conf()

    async def _run():
        try:
            await asyncio.wait_for(talking_body_loop(esp32, cfg), timeout=seconds)
        except asyncio.TimeoutError:
            pass          # expected — that's how the run ends
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("body test failed")
        finally:
            await esp32.send_cmd("motor1:stop:0")

    _body_test_task = asyncio.create_task(_run())
    return {"testing": True, "seconds": seconds,
            "interval": [cfg.talk_body_interval_min, cfg.talk_body_interval_max],
            "pwm": [cfg.talk_body_pwm_min, cfg.talk_body_pwm_max],
            "duration": [cfg.talk_body_dur_min, cfg.talk_body_dur_max]}


# ── Wake-time body animation ──

_body_anim_task: asyncio.Task | None = None


@app.post("/nigel/body/animate")
async def body_animate(seconds: float = 30.0):
    """Body gestures until Nigel starts speaking (or `seconds`, whichever first).

    The "coming alive" fill for the gap before a first clip. Not the right
    tool for the LLM wait — it hands off at the FIRST clip, which during
    thinking is the stalling opener; /nigel/body/think covers that case.
    (The wake listener no longer calls this — while listening, the cue is
    the double blink and the bird otherwise holds still.)
    Self-terminating: see animate_until_speaking. A new call replaces a
    running one — a fresh wake restarts the clock.
    """
    global _body_anim_task
    seconds = max(1.0, min(120.0, seconds))
    cfg = read_nigel_conf()
    if not cfg.talk_body:
        return {"animating": False, "reason": "talk_body disabled in nigel.conf"}

    if _body_anim_task and not _body_anim_task.done():
        _body_anim_task.cancel()
        try:
            await _body_anim_task
        except asyncio.CancelledError:
            pass

    async def _run():
        try:
            await animate_until_speaking(esp32, cfg, seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("body animate failed")

    _body_anim_task = asyncio.create_task(_run())
    return {"animating": True, "seconds": seconds}


_body_think_task: asyncio.Task | None = None


@app.post("/nigel/body/think")
async def body_think(seconds: float = 120.0):
    """Keep the bird moving for a whole LLM wait.

    Fired by ask-bird's thinking path on a cache miss, before the stalling
    loop dispatches. Unlike /nigel/body/animate this does NOT end at the
    first clip: it gestures through every gap between stalling fillers and
    the tail wait for the answer, yielding motor1 whenever playback is
    actually out of the beak (playback runs its own talking-body loop).
    ask-bird stops it via /nigel/body/stop once the answer has played;
    `seconds` bounds it for the case where that call never comes.
    A new call replaces a running one — a fresh question restarts the clock.
    """
    global _body_think_task
    seconds = max(1.0, min(300.0, seconds))
    cfg = read_nigel_conf()
    if not cfg.talk_body:
        return {"thinking": False, "reason": "talk_body disabled in nigel.conf"}

    if _body_think_task and not _body_think_task.done():
        _body_think_task.cancel()
        try:
            await _body_think_task
        except asyncio.CancelledError:
            pass

    async def _run():
        try:
            await animate_while_thinking(esp32, cfg, seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("body think failed")

    _body_think_task = asyncio.create_task(_run())
    return {"thinking": True, "seconds": seconds}


@app.post("/nigel/body/stop")
async def body_stop():
    """Abort a running body test, wake-time animation, or thinking loop."""
    global _body_test_task, _body_anim_task, _body_think_task
    for task in (_body_test_task, _body_anim_task, _body_think_task):
        if task and not task.done():
            task.cancel()
    _body_test_task = None
    _body_anim_task = None
    _body_think_task = None
    await esp32.send_cmd("motor1:stop:0")
    return {"stopped": True}


# ── Listening cue ──

@app.post("/nigel/listen/start")
async def listen_start():
    """Silent "I'm listening" cue: a crisp double blink.

    Replaces the wake listener's pre-capture chirp, which played through the
    same puck that owns the mic and masked the opening words of one-breath
    questions (see docs/superpowers/specs/2026-08-06-listening-cue-design.md).
    A double blink because idle blinks are singles — the double reads as a
    deliberate "roger", not ambient life. The wake script only signals
    intent here; what the cue looks like is this endpoint's business, so it
    can change without touching the wake service.
    """
    global _body_anim_task
    if _body_anim_task and not _body_anim_task.done():
        _body_anim_task.cancel()
        try:
            await _body_anim_task
        except asyncio.CancelledError:
            pass
    _body_anim_task = None
    status = await daemon_mgr.blink_eyes(255, count=2)
    return {"listening": True, "cue": "double_blink", "status": status}


# ── Beak Sync Test ──

# /nigel/beak/test scans ~/.nigel_cache/wav_cache on every click to find a
# WAV in the 10-20s range, which used to mean reopening and re-reading every
# cached file's frame count on every single click. Cached by (path,
# mtime_ns) so a replaced file (re-synth, re-cache) invalidates itself
# instead of serving a stale duration forever.
_wav_duration_cache: dict[str, tuple[int, float]] = {}


def _cached_wav_duration(path: str) -> float | None:
    """wav_duration(path), cached by mtime_ns. None if path is unreadable."""
    try:
        mtime_ns = os.stat(path).st_mtime_ns
    except OSError:
        return None
    cached = _wav_duration_cache.get(path)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    try:
        duration = wav_duration(path)
    except Exception:
        return None
    _wav_duration_cache[path] = (mtime_ns, duration)
    return duration


@app.post("/nigel/beak/test")
async def test_beak_sync(req: BeakTestRequest):
    """Play a test WAV with explicit beak sync params (does NOT save to config).

    Use this from the Beak Sync tuning UI: adjust sliders, hit Test, iterate.
    If wav_path is empty, picks a real WAV from the cache (10-20s range)
    or generates a test tone as fallback.
    """
    wav_path = req.wav_path.strip() if req.wav_path.strip() else ""
    wav_found = None

    if wav_path and os.path.exists(wav_path):
        wav_found = wav_path
    else:
        # Scan cache for a suitable WAV (10-20s range)
        import glob
        cache_dir = os.path.expanduser("~/.nigel_cache/wav_cache")
        best_path = None
        best_dist = float("inf")
        target_dur = 15.0
        if os.path.isdir(cache_dir):
            for fpath in glob.glob(os.path.join(cache_dir, "*.wav")):
                dur = _cached_wav_duration(fpath)
                if dur is None:
                    continue
                if 10.0 <= dur <= 20.0:
                    dist = abs(dur - target_dur)
                    if dist < best_dist:
                        best_dist = dist
                        best_path = fpath
        if best_path:
            wav_found = best_path

    if not wav_found:
        # Fallback: generate a test tone
        import struct
        import math
        wav_found = f"/tmp/nigel_beak_test_{os.getpid()}.wav"
        sample_rate = 24000
        duration_s = 3.0
        num_samples = int(sample_rate * duration_s)
        frequency = 440.0

        with wave.open(wav_found, "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            frames = b""
            for i in range(num_samples):
                t = i / sample_rate
                envelope = 0.8 * (0.5 + 0.5 * math.sin(math.pi * t / duration_s))
                am = 0.5 + 0.5 * math.sin(2 * math.pi * 3 * t)
                sample = int(32000 * envelope * am * math.sin(2 * math.pi * frequency * t))
                frames += struct.pack("<h", sample)
            wf.writeframes(frames)

    await play_wav(esp32, wav_found,
                   beak_offset=req.beak_offset,
                   threshold_pct=req.threshold_pct,
                   beak_pwm=req.beak_pwm,
                   quick=req.quick)
    return {
        "played": wav_found,
        "beak_offset": req.beak_offset,
        "threshold_pct": req.threshold_pct,
        "beak_pwm": req.beak_pwm,
        "quick": req.quick,
    }


# ── Switch Test ──

_switchtest_task: asyncio.Task | None = None


@app.post("/nigel/switchtest/start")
async def switchtest_start():
    """Run the switch health check (eye + body motors, ~20 s)."""
    global _switchtest_task
    if _switchtest_task and not _switchtest_task.done():
        raise HTTPException(status_code=409, detail="switch test already running")
    _switchtest_task = asyncio.create_task(
        switchtest.run(esp32, daemon_mgr, mode_mgr.mode)
    )
    return {"ok": True}


@app.get("/nigel/switchtest/status")
async def switchtest_status():
    """Job state, per-switch results, and raw command log."""
    return switchtest.JOB


# ── Routines ──


@app.get("/nigel/routines")
async def list_routines():
    """List all registered routines by name."""
    return {"routines": daemon_mgr.routines.list_names()}


@app.post("/nigel/routine/{name}")
async def call_routine(name: str):
    """Trigger a registered routine by name."""
    registered = daemon_mgr.routines.list_names()
    if name not in registered:
        raise HTTPException(status_code=404, detail=f"Routine '{name}' not found. Available: {registered}")
    await daemon_mgr.routines.call(name)
    return {"routine": name, "called": True}


# ── Auto Modes ──


@app.get("/nigel/config/auto-modes")
async def get_auto_modes():
    """Read all auto-mode schemas."""
    return read_auto_modes().model_dump(mode="json")


@app.put("/nigel/config/auto-modes")
async def save_auto_modes(cfg: AutoModeConfig):
    """Write all auto-mode schemas."""
    write_auto_modes(cfg)
    return read_auto_modes().model_dump(mode="json")


@app.get("/nigel/config/auto-modes/available-pools")
async def available_pools():
    """List pools and named routines that can be used in auto-mode schemas."""
    path = _find_pool_config()
    pools = []
    if path:
        try:
            with open(path) as f:
                pc = json.load(f)
            for name, cfg in pc.get("pools", {}).items():
                label = name.lstrip("_").replace("_", " ").title()
                pools.append({"pool": name, "label": label, "static": cfg.get("static", False)})
        except Exception as e:
            logger.warning("Failed to read pool config: %s", e)

    # Append named routines (e.g. weather) that aren't pool-backed
    pool_names = {p["pool"] for p in pools}
    for rname in daemon_mgr.routines.list_names():
        if rname in ("squawk",):
            continue
        # Check if this routine is already covered by a pool entry
        if rname not in pool_names and "_" + rname not in pool_names:
            pools.append({
                "pool": rname,
                "label": rname.replace("_", " ").title(),
                "static": True,
            })

    return {"pools": pools}


@app.post("/nigel/config/auto-modes/activate")
async def activate_auto_schema(name: str):
    """Activate an auto-mode schema by name (sets system mode to auto)."""
    cfg = read_auto_modes()
    if name not in cfg.schemas:
        raise HTTPException(status_code=404, detail=f"Schema '{name}' not found")

    # Set mode to auto and start daemon with this schema
    try:
        await mode_mgr.set_mode("auto")
        await daemon_mgr.start_auto(name)
        return {"activated": name, "mode": "auto"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/nigel/config/auto-modes/deactivate")
async def deactivate_auto_schema():
    """Deactivate auto mode and go back to awake."""
    await mode_mgr.set_mode("awake")
    await daemon_mgr.sync_to_mode("awake")
    return {"deactivated": True, "mode": "awake"}


# POST /nigel/auto/test-blink is gone. It was the last blind-timed lid path,
# kept only as the A/B baseline against the counted primitive; that comparison
# is settled (see docs/EYE_PRIMITIVES.md). Test blinks go through
# POST /nigel/eyes/blink.


@app.post("/nigel/eyes/open")
async def eyes_open():
    """Re-reference the lids to the open contact (idempotent seek)."""
    status = await daemon_mgr.open_eyes()
    return {"pose": "open", "status": status}


@app.post("/nigel/eyes/squint")
async def eyes_squint():
    """Park a sleepy squint (switch-referenced: closed contact triggered,
    then no longer detected). A soft pose — the next blink resets it."""
    status = await daemon_mgr.squint_eyes()
    return {"pose": "squint", "status": status}


@app.post("/nigel/eyes/blink")
async def eyes_blink(req: EyeBlinkRequest):
    """Counted test blink at an explicit PWM (80-140 slow band, 255 crisp)."""
    pwm = max(60, min(255, req.pwm))
    count = max(1, min(5, req.count))
    status = await daemon_mgr.blink_eyes(pwm, count)
    return {"blinked": True, "pwm": pwm, "count": count, "status": status}


@app.get("/nigel/status")
async def status():
    """Comprehensive health check."""
    esp32_resp = await esp32.send_cmd("status")
    mode_state = await mode_mgr.get_state()
    return {
        "esp32": {
            "response": esp32_resp,
            "connected": esp32.connected,
            "host": esp32.host,
            "port": esp32.port,
        },
        "mode": mode_state.model_dump(),
        "daemons": daemon_mgr.get_status(),
        "uptime_seconds": int(time.time() - START_TIME),
        "version": "0.1.0",
    }
