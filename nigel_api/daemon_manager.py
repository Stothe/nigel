"""Manages lifecycle of background daemon processes (idle, annoying).

As of Task 2.2, daemons run as asyncio tasks using the API's persistent
ESP32 connection instead of external subprocesses. This eliminates the
ESP32 single-client TCP bottleneck that prevented idle/annoying animations
from working while the API was running.

All tunable parameters are read from config files at daemon start time
(see ~/.nigel_cache/idle.conf and ~/.nigel_cache/annoying.conf).
"""

import asyncio
import glob
import logging
import os
import random

from .audio import animate_until_speaking
from .routines import RoutineManager
from .config import read_idle_conf, read_annoying_conf, read_auto_modes
from . import bodycam
from .gestures import GestureScheduler
from .speech_state import is_speaking

logger = logging.getLogger(__name__)

ANNOYING_DIR = os.path.expanduser("~/.nigel_cache/annoying")


class DaemonManager:
    """Starts, stops, pauses, and resumes background daemons.

    Daemons run as asyncio tasks using the API's persistent ESP32 connection.
    Mode changes cancel old tasks and spawn new ones.

    All tunable parameters are read from config files at daemon start time,
    so restarting a daemon picks up the latest config values.
    """

    def __init__(self, esp32):
        self._esp32 = esp32
        self._idle_task: asyncio.Task | None = None
        self._annoying_task: asyncio.Task | None = None
        self._auto_task: asyncio.Task | None = None
        self.routines = RoutineManager()
        self.routines.register("squawk", self._play_random_squawk)
        # Correction factor on bodycam's period table, measured on this bird in
        # this session. 1.0 means "table as published" — see _measure_period().
        self._period_scale = 1.0
        self._period_measured = False

    async def _safe_cmd(self, cmd: str):
        """Send a motor command, silently ignoring transient connection errors.

        The board's reply is discarded either way, success or firmware
        refusal (e.g. "ERR: eye already running" when two lid commands
        overlap) — this never inspects or returns it.
        """
        try:
            await self._esp32.send_cmd(cmd)
        except Exception:
            pass  # ESP32 briefly disconnected during ask endpoint subprocess

    async def _await_quiet(self) -> float:
        """Hold off while Nigel is speaking. Returns seconds spent waiting.

        Animation and speech share the head motor (motor2: forward is the beak,
        backward is a blink), so a blink mid-sentence steals the beak and the
        sync visibly hitches. Animation therefore pauses for the duration of
        speech instead of competing with it.

        Callers should push their action deadlines forward by the returned
        amount, so a long utterance doesn't leave every timer overdue and fire
        a burst of animation the instant Nigel stops talking.
        """
        if not is_speaking():
            return 0.0
        loop = asyncio.get_event_loop()
        started = loop.time()
        while is_speaking():
            await asyncio.sleep(0.2)
        return loop.time() - started

    async def _eye_status(self) -> str | None:
        """One eye:status round trip, or None if the board didn't answer OK."""
        try:
            resp = await self._esp32.send_cmd("eye:status")
        except Exception:
            return None
        if not resp or not resp.startswith("OK:"):
            return None
        return resp

    async def _wait_eye_idle(self, timeout: float) -> bool:
        """Poll until the firmware's eye state machine is idle.

        The blink/seek primitives are non-blocking on the board; this is how
        the host learns a motion finished before sequencing the next one. A
        late poll costs nothing motion-wise — the firmware already stopped
        the motor on its own.
        """
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(0.1)
            status = await self._eye_status()
            if status is not None and "phase=idle" in status:
                return True
        return False

    @property
    def idle_running(self) -> bool:
        return self._idle_task is not None and not self._idle_task.done()

    @property
    def annoying_running(self) -> bool:
        return self._annoying_task is not None and not self._annoying_task.done()

    @property
    def auto_running(self) -> bool:
        return self._auto_task is not None and not self._auto_task.done()

    @property
    def current_schema(self) -> str | None:
        """Name of the active auto schema, or None."""
        if not self.auto_running:
            return None
        cfg = read_auto_modes()
        return cfg.active_schema

    # ── Task lifecycle ──

    async def _cancel_task(self, task: asyncio.Task | None, name: str):
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            logger.info("%s daemon stopped", name)

    # ── Idle ──

    async def start_idle(self):
        await self.stop_idle()
        self._idle_task = asyncio.create_task(self._run_idle())
        logger.info("Idle daemon started")

    async def stop_idle(self):
        if self._idle_task:
            await self._cancel_task(self._idle_task, "Idle")
        self._idle_task = None
        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")

    async def pause_idle(self):
        """No-op: idle loop uses the same ESP32 connection as the caller."""
        pass

    async def resume_idle(self):
        """No-op."""
        pass

    async def _run_idle(self):
        """Idle animation loop — blinks, body shifts, rare beak twitches."""
        cfg = read_idle_conf()

        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")
        await asyncio.sleep(0.2)

        next_blink = asyncio.get_event_loop().time() + random.uniform(
            cfg.blink_interval_min, cfg.blink_interval_max
        )
        next_body = asyncio.get_event_loop().time() + random.uniform(
            cfg.body_interval_min, cfg.body_interval_max
        )
        next_twitch = asyncio.get_event_loop().time() + random.uniform(
            cfg.twitch_interval_min, cfg.twitch_interval_max
        )

        # Built once per daemon start so cooldown state persists across beats —
        # a scheduler rebuilt each round would forget what it just did and
        # happily repeat it.
        gesture_sched = GestureScheduler(
            weights=self._idle_gesture_weights(cfg),
            cooldown_s=cfg.gesture_cooldown_s,
            beat_size_max=cfg.gesture_beat_size_max,
            pwm_range=(cfg.gesture_pwm_min, cfg.gesture_pwm_max),
            travel_scale=cfg.gesture_travel_scale,
            clock=asyncio.get_event_loop().time,
        )

        try:
            while True:
                # Speech and animation share the head motor — hold off while talking,
                # then push deadlines forward so nothing fires in a burst afterwards.
                _waited = await self._await_quiet()
                if _waited:
                    next_blink += _waited
                    next_body += _waited
                    next_twitch += _waited
                now = asyncio.get_event_loop().time()

                # Blink
                if now >= next_blink:
                    await self._eye_beat(cfg)
                    # Reschedule from when the beat ENDED, not when it started. A
                    # squint beat can run seconds; measuring from the stale
                    # pre-beat `now` would subtract the hold from the interval
                    # the knobs claim to set.
                    next_blink = asyncio.get_event_loop().time() + random.uniform(
                        cfg.blink_interval_min, cfg.blink_interval_max
                    )
                    await asyncio.sleep(0.2)

                # Body gesture beat
                #
                # Was: a weighted roll between blind timed runs at random PWM,
                # so the landing pose was unknown and any recognisable movement
                # was an accident of where the cam happened to be. Now a beat of
                # calibrated gestures, positioned from the firmware's odometry.
                if now >= next_body:
                    await self._run_beat(gesture_sched)
                    next_body = now + random.uniform(
                        cfg.body_interval_min, cfg.body_interval_max
                    )
                    await asyncio.sleep(0.2)

                # Beak twitch
                if now >= next_twitch:
                    await self._beak_twitch(cfg)
                    next_twitch = now + random.uniform(
                        cfg.twitch_interval_min, cfg.twitch_interval_max
                    )
                    await asyncio.sleep(0.2)

                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass
        finally:
            await self._safe_cmd("motor1:stop:0")
            await self._safe_cmd("motor2:stop:0")
            await self._park_eyes_open()

    # Host-side ceiling on waiting for a counted blink. Measured cycles run
    # ~240-380 ms; the firmware also has its own timeout and stops the motor
    # itself — this only bounds how long the host keeps polling.
    _blink_wait_s = 2.5

    async def _prime_eye_cap(self) -> None:
        """Lift the post-reboot blink-PWM cap if the closed switch is unseen.

        The firmware refuses eye:close while the closed switch has never fired,
        so the primer is a capped counted blink: eye:blink:1:180 is legal under
        the cap and a full cycle necessarily crosses the closed contact
        (SWITCHES_AND_MOTION_PRIMITIVES.md). Then re-reference to true open.
        """
        status = await self._eye_status()
        if status is None or "closed_sw=unseen" not in status:
            return
        try:
            resp = await self._esp32.send_cmd("eye:blink:1:180")
        except Exception:
            return
        if not resp.startswith("OK:"):
            logger.warning("eye cap priming refused: %s", resp)
            return
        await self._wait_eye_idle(self._blink_wait_s)
        await self._safe_cmd("eye:open")
        await self._wait_eye_idle(self._blink_wait_s)

    async def _do_blink(self, cfg, park: bool = True):
        """One cycle-counted blink via the firmware's eye:blink primitive.

        The ESP32 counts the sub-3 ms switch pulses in ISRs and stops the
        motor on target — the host is never in the timing path. (The previous
        implementation timed a blind motor2:backward run over WiFi; wherever
        latency and coast left the cam was the pose.)
        """
        await self._prime_eye_cap()
        await self._safe_cmd(f"eye:blink:1:{cfg.blink_pwm}")
        if not await self._wait_eye_idle(self._blink_wait_s):
            await self._safe_cmd("eye:stop")
        if park:
            await self._park_eyes_open()

    async def _park_eyes_open(self):
        """Re-reference the lids to the open contact after any lid movement.

        Even a counted blink can coast a cam lobe into the closed zone — the
        bird visibly squints until the next blink. The firmware seek parks on
        the open-switch contact; its default PWM is the no-coast value, so no
        argument is passed here.
        """
        await self._safe_cmd("eye:open")
        await self._wait_eye_idle(self._blink_wait_s)

    async def _do_double_blink(self, cfg):
        await self._do_blink(cfg, park=False)
        await asyncio.sleep(random.uniform(0.3, 0.8))
        await self._do_blink(cfg)

    async def _eye_beat(self, cfg) -> None:
        """One scheduled eye event: double blink, squint beat, or plain blink.

        Shared by all three loops. AutoModeSchema carries the same field names
        as IdleConfig, so the schema goes through here unchanged.

        The squint deliberately occupies the blink slot instead of getting its
        own timer: an independent timer could fire a blink into the middle of a
        hold and clip the beat to an unpredictable length. Consuming the slot
        and rescheduling next_blink after the beat completes makes that
        impossible. It is also character-true — a squint is a blink that did
        not finish.

        The two rolls are independent draws, not a partition of one, so the
        effective squint rate is (1 - double_blink_chance) * squint_chance.
        """
        if random.random() < cfg.double_blink_chance:
            await self._do_double_blink(cfg)
        elif random.random() < cfg.squint_chance:
            await self._do_squint(cfg)
        else:
            await self._do_blink(cfg)

    async def blink_eyes(self, pwm: int, count: int = 1) -> str:
        """One-off counted blink at an explicit PWM — the dashboard test path.

        Unlike _do_blink this takes the PWM directly (the sweep showed 80–140
        is the usable slow band, 255 the crisp default), so the card can
        experiment without touching config. Returns the post-blink status.
        """
        await self._prime_eye_cap()
        await self._safe_cmd(f"eye:blink:{count}:{pwm}")
        if not await self._wait_eye_idle(self._blink_wait_s * count):
            await self._safe_cmd("eye:stop")
        await self._park_eyes_open()
        return await self._eye_status() or "ERR: no status"

    async def _hold_unless_speech(self, seconds: float) -> bool:
        """Sleep for `seconds`, bailing the moment speech starts.

        Returns True if the full hold elapsed, False if speech interrupted it.

        A plain asyncio.sleep would be dead time the loop cannot see out of:
        speech starting mid-hold would leave the exit blink to fire into a
        sentence and steal the beak. Slicing the wait is what makes the beat
        safe to run from a loop that otherwise gates on _await_quiet().
        """
        loop = asyncio.get_event_loop()
        deadline = loop.time() + seconds
        while True:
            if is_speaking():
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(0.2, remaining))

    async def _do_squint(self, cfg) -> None:
        """Squint, hold a beat, blink out.

        The hold is the pose; the exit blink is what makes it read as a
        deliberate beat rather than a malfunction. _do_blink parks on the open
        contact, so the beat always ends in a known state like every other eye
        event.

        Speech mid-hold abandons the exit blink and leaves the squint
        standing. That is safe by design — a lingering squint beats a
        stolen beak mid-sentence — but "the next blink clears it" undersells
        how long that actually is. The interrupted beat still lets the
        calling loop reschedule next_blink normally (now + a fresh
        blink_interval roll, 8-20s at idle/annoying defaults), and the
        loop's very next iteration then blocks in _await_quiet() for
        whatever is left of the utterance, pushing next_blink out again by
        that same amount before a blink can fire. In practice the squint
        can stand on the order of 38-50s post-interruption, not "soon".
        """
        await self.squint_eyes(cfg.squint_pwm)
        hold = random.uniform(cfg.squint_hold_min, cfg.squint_hold_max)
        if not await self._hold_unless_speech(hold):
            logger.debug("Squint hold interrupted by speech; leaving the pose")
            return
        await self._do_blink(cfg)

    async def squint_beat(self, cfg=None) -> None:
        """Public one-off squint beat — the reaction path's entry point.

        Mirrors blink_eyes() as the public counterpart to the private loop
        helper, so callers outside this module (main.py's ask pipeline) do not
        reach into _do_squint.

        cfg=None falls back to read_idle_conf(), unconditionally — not
        whatever mode is currently active. That is a fine default, but it is
        an undocumented mode-scoping asymmetry: an ask answered while
        annoying mode is running still gets idle's 1.5-4.0s doze, not
        annoying's 1.0-2.5s glare, because nothing here reads which daemon
        is live.

        main.py's /nigel/ask fires this detached while the idle daemon is
        (nominally) paused — but pause_idle/resume_idle are no-ops, so idle
        keeps ticking and can land a blink mid-squint. That's fine by
        design: the squint is a soft pose, so a stray blink just clears it
        early, which is the documented intended behaviour, not a fault. If
        idle and this both send a lid command at once, the firmware refuses
        the second with "ERR: eye already running"
        (nigel_esp32_production.ino), and _safe_cmd discards the reply
        either way — so the worst case is one refused command, never
        corrupted motor state.
        """
        await self._do_squint(cfg if cfg is not None else read_idle_conf())

    # ── Squint pose ───────────────────────────────────────────────────────

    async def squint_eyes(self, pwm: int = 120) -> str:
        """Park a sleepy squint — a soft pose, not a locked state.

        Firmware eye:squint: runs the lids until the closed contact
        triggers, keeps driving until it is no longer detected (the ~6 ms
        burst clears), then stops. Switch-referenced — no host timing. The
        cam holds the pose unpowered; the next blink (idle or manual) runs
        a full cycle and lands back at open, so blinks naturally reset it.
        """
        await self._prime_eye_cap()
        await self._safe_cmd(f"eye:squint:{pwm}")
        await self._wait_eye_idle(self._blink_wait_s)
        return await self._eye_status() or "ERR: no status"

    async def open_eyes(self) -> str:
        """Re-reference the lids to the open contact (idempotent seek)."""
        await self._safe_cmd("eye:open")
        await self._wait_eye_idle(self._blink_wait_s)
        return await self._eye_status() or "ERR: no status"

    # ── Calibrated gestures ───────────────────────────────────────────────

    async def _current_phase(self):
        """Cam phase from the firmware's own odometry, or None if unknown.

        Read rather than tracked host-side: the firmware zeroes its odometer at
        the index, so nothing can drift out of step with it.
        """
        try:
            odo = await self._esp32.send_cmd("body:odo")
        except Exception:
            return None
        return bodycam.phase_from_odo(odo or "", self._period_scale)

    async def _await_home(self):
        """Wait out a homing run, returning the firmware's own home_ms.

        Returns None if it timed out. limit:home is non-blocking — it finishes
        in bodyTask() — so the result only arrives by polling body:odo.
        """
        for _ in range(50):
            await asyncio.sleep(0.4)
            try:
                odo = await self._esp32.send_cmd("body:odo")
            except Exception:
                continue
            fields = bodycam.fields_from_odo(odo or "")
            if fields.get("home_result") == "found":
                try:
                    return float(fields.get("home_ms", 0))
                except ValueError:
                    return 0.0
            if fields.get("home_result") == "timeout":
                logger.warning("Gesture homing timed out — limit switch may be faulty")
                return None
        return None

    async def _measure_period(self, pwm):
        """Measure today's revolution period and keep it as a table correction.

        A home issued while the cam is ALREADY at the index travels exactly one
        revolution, so the firmware's own home_ms IS the period. That is the
        same cross-check BODY_CAM_CALIBRATION §1 ran against video and
        limit:trace, and it agreed with both to within 0.9%.

        Worth one extra revolution at startup because the table is a cold-bird
        snapshot from 2026-07-26 and the bird does not hold still. Measured on
        2026-07-31: forward at PWM 120 ran ~5.96s against the table's 6.146 —
        3% fast, plus ~1.5% of warm-up drift within a session. Three percent is
        nothing across a gesture's 0.08 rev span and is ~0.03 phase across a
        commute of a full revolution, which is what repositioning does. A
        landing that depends on where the gesture happened to start is exactly
        the "movements look a bit off" complaint.

        Must be called with the cam ON the index; otherwise home_ms is some
        arbitrary fraction of a revolution and this would scale the whole table
        by a wrong number, which is worse than not correcting at all.
        """
        await self._safe_cmd(f"limit:home:{pwm}")
        home_ms = await self._await_home()
        if not home_ms:
            return
        measured = home_ms / 1000.0
        table = bodycam.period_for("forward", pwm)
        scale = measured / table
        # A wild ratio means the assumption above was violated (the cam was not
        # on the index) or the switch misfired. Refuse it rather than poison
        # every subsequent travel computation.
        if not 0.8 <= scale <= 1.25:
            logger.warning("Period calibration rejected: %.3fs vs table %.3fs "
                           "(scale %.3f) — cam likely not on the index",
                           measured, table, scale)
            return
        self._period_scale = scale
        logger.info("Body period calibrated: %.3fs at pwm %d "
                    "(table %.3fs, scale %.4f)", measured, pwm, table, scale)

    async def _ensure_homed(self, pwm):
        """Home only if phase is genuinely unknown (never crossed the index).

        Homing is itself up to a full revolution of visible motion, so doing it
        before every gesture would look worse than the random shifts it replaces.
        The cam holds position unpowered and coast is under 0.01 phase, so one
        home at startup carries indefinitely.
        """
        if await self._current_phase() is not None:
            return True
        await self._safe_cmd(f"limit:home:{pwm}")
        return await self._await_home() is not None

    async def _ensure_calibrated(self, pwm):
        """Measure the period once per daemon lifetime, before the first gesture.

        Tied to the daemon rather than to _ensure_homed on purpose. Homing only
        happens when phase is genuinely unknown, which is once per ESP32 boot —
        so on a board that has been up for days (the normal case) a calibration
        hung off homing would never run at all. The daemon restarting is the
        event that means "we have no measurement", not the board rebooting.

        Costs one home plus one revolution, once. Attempted only once either
        way: if the switch is faulty, retrying before every gesture would turn
        one failure into a permanent stutter.
        """
        if self._period_measured:
            return
        self._period_measured = True
        await self._safe_cmd(f"limit:home:{pwm}")
        if await self._await_home() is None:
            return
        # On the index now, which is the one position where a home travels
        # exactly one revolution and home_ms therefore IS the period.
        await self._measure_period(pwm)

    async def _run_gesture(self, name, pwm):
        """Travel to a gesture's start phase, then perform it.

        Repositioning is always forward, never the shorter backward route:
        backward engages the head instead of the wings, so reversing to save
        time would move the wrong body part.
        """
        direction, _lo, _hi, _desc = bodycam.GESTURES[name]
        await self._ensure_calibrated(pwm)
        phase = await self._current_phase()
        if phase is None:
            if not await self._ensure_homed(pwm):
                return False
            phase = 0.0

        # Entry is in FORWARD coordinates. A backward gesture's lo/hi are
        # backward-phases ("ran backward p from the index"), so its entry is
        # (1-lo) — using lo directly would start it a long way off and traverse a
        # cam range that was never characterised.
        entry = bodycam.gesture_entry_phase(name)
        lead = bodycam.travel_ms_to(phase, entry, pwm, self._period_scale)
        if lead > 0:
            await self._safe_cmd(f"body:run:forward:{pwm}:{lead}")
            await asyncio.sleep(lead / 1000 + 0.15)

        span = bodycam.phase_to_ms(bodycam.gesture_span_phase(name),
                                   direction, pwm, self._period_scale)
        await self._safe_cmd(f"body:run:{direction}:{pwm}:{span}")
        await asyncio.sleep(span / 1000 + 0.15)
        return True

    async def _run_beat(self, scheduler):
        """Perform one beat. Logged so vague feedback can be traced to a cause.

        Feedback on idle motion arrives as "looked twitchy", not as timestamps —
        without a record of what fired there is no way back to a knob. The log
        now carries the phase and PWM too, so "very active" can be checked
        against how much of the motion was commute.
        """
        phase = await self._current_phase()
        pwm = scheduler.pick_pwm()
        beat = scheduler.next_beat(phase)
        if not beat:
            logger.info("Gesture %s", scheduler.describe(beat))
            return
        phase_txt = "?" if phase is None else f"{phase:.2f}"
        logger.info("Gesture %s (pwm=%d from=%s)",
                    scheduler.describe(beat), pwm, phase_txt)
        for name, gap in beat:
            if not await self._run_gesture(name, pwm):
                return
            if gap > 0:
                await asyncio.sleep(gap)

    async def oscillate(self, lo, hi, repeats=4, pwm=255, label="oscillate",
                        return_ratio=1.0):
        """Rock back and forth across an arbitrary phase window.

        The generalisation of flourish_burst, and it exists because a WIDER window
        turned out to produce a completely different motion. The body cam drives
        wings AND body tilt on the same rotation, so a narrow window near the
        wing lobe flaps, while a wider one that reaches into the bow region
        (0.225-0.475) rocks him forward and back instead.

        That was found by accident — a burst at PWM 150 has 364ms strokes,
        travelling far enough to catch the lean — which is a good argument for
        making the window explorable rather than hardcoding the two gestures we
        happen to have named.

        Window is given in FORWARD phase coordinates. Stroke length is (hi-lo),
        so a wide window is both a bigger movement and a slower one.
        """
        import time as _time
        if not (0.0 <= lo < 1.0 and 0.0 < hi <= 1.0):
            return {"ok": False, "why": "lo and hi must be within [0,1)"}
        if hi <= lo:
            return {"ok": False, "why": "hi must exceed lo"}
        span = bodycam.phase_to_ms(hi - lo, "forward", pwm, self._period_scale)
        # `return_ratio` is a measured property of one window at one speed, and
        # this method takes an ARBITRARY window, so there is nothing to look up
        # — callers who have measured their window pass it. The 1.0 default is
        # equal legs, which drifts, but drifts by a known amount; deriving a
        # ratio from the revolution period instead measured WORSE than equal
        # legs. See bodycam.GESTURE_RETURN_RATIO.
        back_span = int(round(span * return_ratio))
        if span < 40:
            return {"ok": False, "why": f"window too narrow: {span}ms stroke"}

        phase = await self._current_phase()
        if phase is None:
            if not await self._ensure_homed(120):
                return {"ok": False, "why": "phase unknown and homing failed"}
            phase = 0.0

        lead = bodycam.travel_ms_to(phase, lo, pwm, self._period_scale)
        if lead > 0:
            await self._safe_cmd(f"body:run:forward:{pwm}:{lead}")
            await asyncio.sleep(lead / 1000 + 0.15)

        t0 = _time.monotonic()
        try:
            async with self._esp32.persistent() as conn:
                for _ in range(repeats):
                    await conn.send_cmd(f"body:run:forward:{pwm}:{span}")
                    await asyncio.sleep(span / 1000)
                    await conn.send_cmd(f"body:run:backward:{pwm}:{back_span}")
                    await asyncio.sleep(back_span / 1000)
        except Exception as e:
            return {"ok": False, "why": f"burst failed: {e}"}
        elapsed = _time.monotonic() - t0

        rate = repeats / elapsed if elapsed else 0.0
        logger.info("%s: %d cycles across %.3f-%.3f in %.2fs = %.2f Hz (pwm=%d)",
                    label, repeats, lo, hi, elapsed, rate, pwm)
        return {"ok": True, "label": label, "lo": lo, "hi": hi,
                "repeats": repeats, "pwm": pwm, "stroke_ms": span,
                "return_stroke_ms": back_span,
                "elapsed_s": round(elapsed, 2), "hz": round(rate, 2),
                # A cycle is out AND back, and those differ in length now.
                "mechanical_max_hz": round(1000 / (span + back_span), 2)}

    async def flourish_burst(self, repeats=None, pwm=None, span=None):
        """Flap the wings repeatedly, as fast as the mechanism allows.

        Uses the PERSISTENT connection. That is the whole trick: an earlier
        host-driven oscillation measured only 0.36 Hz, and the cause was per
        command TCP handshakes, not the mechanism — a half-stroke is just 197ms
        at PWM 255. The beak timeline hit the same wall and solved it the same
        way. No firmware primitive needed after all.

        Alternating forward/backward across the lift window works because the
        one-way linkage re-engages cleanly: a forward pass after a backward one
        reproduced the lift at full amplitude (peak 178 vs 178, duty 9.6% vs
        9.4%), so every forward stroke lifts again.

        Returns timing actuals rather than assurances — the point is to find out
        what rate we really get.
        """
        import time as _time
        # Unspecified means "you choose": vary speed, stroke width and count so
        # repeated bursts do not read as one clip on loop. Nothing here is
        # calibrated because nothing here is visible to a viewer — see
        # bodycam.FLOURISH_PWM for why this is a flourish, not a wing count.
        if repeats is None:
            repeats = random.randint(*bodycam.FLOURISH_REPEATS)
        if pwm is None:
            pwm = random.randint(*bodycam.FLOURISH_PWM)
        if span is None:
            span = random.uniform(*bodycam.FLOURISH_SPAN)
        lo = bodycam.GESTURES["flourish"][1]
        hi = lo + span
        entry = bodycam.gesture_entry_phase("flourish")
        # `span` above is a phase FRACTION; from here on the stroke is in
        # milliseconds under its own name, so the units can't be punned.
        stroke_ms = bodycam.phase_to_ms(hi - lo, "forward", pwm,
                                        self._period_scale)
        # Measured per gesture, not derived from the period — see
        # bodycam.GESTURE_RETURN_RATIO. Unmeasured PWMs get equal legs.
        back_span = int(round(stroke_ms * bodycam.return_ratio("flourish", pwm)))

        phase = await self._current_phase()
        if phase is None:
            if not await self._ensure_homed(120):
                return {"ok": False, "why": "phase unknown and homing failed"}
            phase = 0.0

        # Position once, outside the timed section, so the burst measurement is
        # the movement and not the commute.
        lead = bodycam.travel_ms_to(phase, entry, pwm, self._period_scale)
        if lead > 0:
            await self._safe_cmd(f"body:run:forward:{pwm}:{lead}")
            await asyncio.sleep(lead / 1000 + 0.15)

        t0 = _time.monotonic()
        try:
            async with self._esp32.persistent() as conn:
                for _ in range(repeats):
                    await conn.send_cmd(f"body:run:forward:{pwm}:{stroke_ms}")
                    await asyncio.sleep(stroke_ms / 1000)
                    await conn.send_cmd(f"body:run:backward:{pwm}:{back_span}")
                    await asyncio.sleep(back_span / 1000)
        except Exception as e:
            return {"ok": False, "why": f"burst failed: {e}"}
        elapsed = _time.monotonic() - t0

        rate = repeats / elapsed if elapsed else 0.0
        logger.info("Flourish: %d cycles in %.2fs = %.2f Hz (pwm=%d, stroke=%dms)",
                    repeats, elapsed, rate, pwm, stroke_ms)
        return {"ok": True, "repeats": repeats, "pwm": pwm,
                "stroke_ms": stroke_ms, "elapsed_s": round(elapsed, 2),
                "hz": round(rate, 2),
                "mechanical_max_hz": round(1000 / (2 * stroke_ms), 2)}

    @staticmethod
    def _idle_gesture_weights(cfg):
        return {
            "flourish": cfg.gesture_flourish_weight,
            "bow": cfg.gesture_bow_weight,
            "look_around": cfg.gesture_look_around_weight,
            "duck": cfg.gesture_duck_weight,
        }

    async def _body_shift(self, direction, pwm_min, pwm_max, dur_min, dur_max):
        pwm = random.randint(pwm_min, pwm_max)
        dur = random.uniform(dur_min, dur_max)
        await self._safe_cmd(f"motor1:{direction}:{pwm}")
        await asyncio.sleep(dur)
        await self._safe_cmd("motor1:stop:0")

    async def _body_double_shift(self, cfg):
        await self._body_shift("forward",
                               cfg.shift_pwm_min, cfg.shift_pwm_max,
                               cfg.shift_dur_min, cfg.shift_dur_max)
        await asyncio.sleep(random.uniform(0.5, 2.0))
        await self._body_shift("backward",
                               cfg.shift_pwm_min, cfg.shift_pwm_max,
                               cfg.shift_dur_min, cfg.shift_dur_max)

    async def _beak_twitch(self, cfg):
        await self._safe_cmd(f"motor2:forward:{cfg.twitch_pwm}")
        await asyncio.sleep(cfg.twitch_dur)
        await self._safe_cmd("motor2:stop:0")

    # ── Annoying ──

    async def start_annoying(self):
        await self.stop_annoying()
        self._annoying_task = asyncio.create_task(self._run_annoying())
        logger.info("Annoying daemon started")

    async def stop_annoying(self):
        if self._annoying_task:
            await self._cancel_task(self._annoying_task, "Annoying")
        self._annoying_task = None
        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")

    async def _run_annoying(self):
        """Annoying animation loop — aggressive moves, bursts, blinks, squawks."""
        cfg = read_annoying_conf()

        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")
        await asyncio.sleep(0.2)

        audio_task: asyncio.Task | None = None
        try:
            # Glare on entry — the bird registering that it has been
            # provoked. Before the squawk task on purpose: once audio starts,
            # is_speaking() goes true and the hold would abandon its exit
            # blink. Inside the try so a cancel during the glare still runs
            # the finally block's motor stops and eye:open re-reference.
            await self._do_squint(cfg)

            # Start audio squawk task
            audio_task = asyncio.create_task(self._squawk_loop(cfg))

            # Immediate squawk on mode start via routine
            asyncio.create_task(self.routines.call("squawk"))

            next_blink = asyncio.get_event_loop().time() + random.uniform(
                cfg.blink_interval_min, cfg.blink_interval_max
            )
            next_body = asyncio.get_event_loop().time() + random.uniform(
                cfg.body_interval_min, cfg.body_interval_max
            )

            while True:
                # Speech and animation share the head motor — hold off while talking,
                # then push deadlines forward so nothing fires in a burst afterwards.
                _waited = await self._await_quiet()
                if _waited:
                    next_blink += _waited
                    next_body += _waited
                now = asyncio.get_event_loop().time()

                if now >= next_blink:
                    await self._eye_beat(cfg)
                    # Reschedule from when the beat ENDED, not when it started. A
                    # squint beat can run seconds; measuring from the stale
                    # pre-beat `now` would subtract the hold from the interval
                    # the knobs claim to set.
                    next_blink = asyncio.get_event_loop().time() + random.uniform(
                        cfg.blink_interval_min, cfg.blink_interval_max
                    )
                    await asyncio.sleep(0.2)

                if now >= next_body:
                    roll = random.random()
                    if roll < cfg.aggressive_weight:
                        sub = random.random()
                        if sub < cfg.aggressive_forward_chance:
                            await self._body_shift(
                                "forward", cfg.shift_pwm_min, cfg.shift_pwm_max,
                                cfg.shift_dur_min, cfg.shift_dur_max)
                        elif sub < (cfg.aggressive_forward_chance
                                    + cfg.aggressive_backward_chance):
                            await self._body_shift(
                                "backward", cfg.shift_pwm_min, cfg.shift_pwm_max,
                                cfg.shift_dur_min, cfg.shift_dur_max)
                        else:
                            await self._body_burst(cfg)
                    else:
                        sub = random.random()
                        if sub < cfg.gentle_forward_chance:
                            await self._body_shift("forward", 80, 150, 0.5, 1.5)
                        elif sub < (cfg.gentle_forward_chance
                                    + cfg.gentle_backward_chance):
                            await self._body_shift("backward", 80, 150, 0.5, 1.5)
                        else:
                            await self._body_double_shift(cfg)
                    next_body = now + random.uniform(
                        cfg.body_interval_min, cfg.body_interval_max
                    )
                    await asyncio.sleep(0.2)

                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass
        finally:
            if audio_task is not None:
                audio_task.cancel()
                try:
                    await audio_task
                except asyncio.CancelledError:
                    pass
            await self._safe_cmd("motor1:stop:0")
            await self._safe_cmd("motor2:stop:0")
            await self._park_eyes_open()

    async def _body_burst(self, cfg):
        count = random.randint(cfg.burst_count_min, cfg.burst_count_max)
        for _ in range(count):
            await self._safe_cmd(f"motor1:forward:{cfg.burst_pwm}")
            await asyncio.sleep(cfg.burst_dur)
            await self._safe_cmd("motor1:stop:0")
            await asyncio.sleep(random.uniform(0.1, 0.3))
            await self._safe_cmd(f"motor1:backward:{cfg.burst_pwm}")
            await asyncio.sleep(cfg.burst_dur)
            await self._safe_cmd("motor1:stop:0")
            await asyncio.sleep(random.uniform(0.1, 0.3))

    async def _squawk_loop(self, cfg):
        """Background task: play random bird-noise WAVs at random intervals."""
        try:
            while True:
                interval = random.uniform(cfg.audio_interval_min,
                                          cfg.audio_interval_max)
                for _ in range(int(interval)):
                    await asyncio.sleep(1)
                await asyncio.sleep(interval % 1)
                await self.routines.call("squawk")
        except asyncio.CancelledError:
            pass

    async def _play_random_squawk(self):
        """Pick and play a random squawk WAV with beak sync."""
        wavs = sorted(glob.glob(f"{ANNOYING_DIR}/*.wav"))
        if not wavs:
            return
        wav = random.choice(wavs)
        logger.info("Squawk: %s", os.path.basename(wav))
        try:
            from .audio import play_wav
            # No beak arguments: play_wav reads them from nigel.conf. Passing
            # beak_offset alone left annoying mode's squawks on the hardcoded
            # threshold_pct of 75 while the tuned value was 70.
            await play_wav(self._esp32, wav, quick=True)
        except Exception:
            pass

    # ── Auto Mode ──

    async def start_auto(self, schema_name: str):
        """Start the auto-mode daemon for the given schema."""
        await self.stop_all()

        # Persist active schema
        cfg = read_auto_modes()
        cfg.active_schema = schema_name
        from .config import write_auto_modes
        write_auto_modes(cfg)

        self._auto_task = asyncio.create_task(self._run_auto(schema_name))
        logger.info("Auto daemon started: schema=%s", schema_name)

    async def stop_auto(self):
        if self._auto_task:
            await self._cancel_task(self._auto_task, "Auto")
        self._auto_task = None

        # active_schema stays set: it means "last selected schema", so the
        # Mode card's Auto button can resume it. Whether auto is running is
        # answered by auto_running (task liveness), never by config.

        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")
        logger.info("Auto daemon stopped")

    async def _run_auto(self, schema_name: str):
        """Auto-mode animation loop — motor animations + periodic routine fire.

        Motor animations follow the idle daemon pattern (blinks, body shifts)
        but use the schema's motor range for configurable energy level.
        On each routine timer tick, picks a routine weighted-randomly and fires it.
        """
        from .config import read_auto_modes, write_auto_modes, read_nigel_conf

        cfg = read_auto_modes()
        schema = cfg.schemas.get(schema_name)
        if not schema:
            logger.warning("Auto schema '%s' not found, stopping", schema_name)
            return

        await self._safe_cmd("motor1:stop:0")
        await self._safe_cmd("motor2:stop:0")
        await asyncio.sleep(0.2)

        # Motor animation timers
        next_blink = asyncio.get_event_loop().time() + random.uniform(
            8, 20
        )
        next_body = asyncio.get_event_loop().time() + random.uniform(
            15, 45
        )
        next_routine = asyncio.get_event_loop().time() + random.uniform(
            schema.routine_interval_min, schema.routine_interval_max
        )

        # Build weighted routine list
        routine_names = [r.pool.lstrip("_") for r in schema.routines]
        routine_weights = [r.weight for r in schema.routines]
        total_weight = sum(routine_weights) or 1

        try:
            while True:
                # Speech and animation share the head motor — hold off while talking,
                # then push deadlines forward so nothing fires in a burst afterwards.
                _waited = await self._await_quiet()
                if _waited:
                    next_blink += _waited
                    next_body += _waited
                    next_routine += _waited
                now = asyncio.get_event_loop().time()

                # Blink (schema-tuned interval)
                if now >= next_blink:
                    await self._eye_beat(schema)
                    # Reschedule from when the beat ENDED, not when it started. A
                    # squint beat can run seconds; measuring from the stale
                    # pre-beat `now` would subtract the hold from the interval
                    # the knobs claim to set.
                    next_blink = asyncio.get_event_loop().time() + random.uniform(
                        schema.blink_interval_min, schema.blink_interval_max
                    )
                    await asyncio.sleep(0.2)

                # Body shift (schema-tuned range)
                if now >= next_body:
                    await self._do_body_shift_auto(schema)
                    next_body = now + random.uniform(15, 45)
                    await asyncio.sleep(0.2)

                # Routine timer — fire a weighted-random routine
                if now >= next_routine and routine_names:
                    # Re-read config each tick to pick up web UI changes
                    fresh_cfg = read_auto_modes()
                    fresh_schema = fresh_cfg.schemas.get(schema_name)
                    if fresh_schema and fresh_schema.routines:
                        weights = [r.weight for r in fresh_schema.routines]
                        names = [r.pool.lstrip("_") for r in fresh_schema.routines]
                        total = sum(weights) or 1
                        roll = random.random() * total
                        cumulative = 0
                        chosen = None
                        for i, w in enumerate(weights):
                            cumulative += w
                            if roll <= cumulative:
                                chosen = names[i]
                                break
                        if not chosen and names:
                            chosen = names[-1]

                        if chosen:
                            logger.info("Auto mode firing routine: %s", chosen)
                            # Body animation for the routine's PRE-SPEECH gap
                            # only — cache read, TTS render — using the same
                            # in-process gestures on the same config as
                            # playback itself. animate_until_speaking hands
                            # motor1 back the instant playback starts, because
                            # play_wav runs its own talking_body_loop and two
                            # drivers on one motor send opposing direction and
                            # stop commands. This replaces a nigel_body_anim.py
                            # subprocess that kept driving motor1 straight
                            # through playback — exactly that conflict.
                            # Gated on talk_body like play_wav's loop, so
                            # turning the knob off stills the whole routine.
                            warmup = None
                            ncfg = read_nigel_conf()
                            if ncfg.talk_body:
                                warmup = asyncio.create_task(
                                    animate_until_speaking(
                                        self._esp32, ncfg, 30))
                            try:
                                await self.routines.call(chosen)
                            finally:
                                # Routine over (or dead): tear the warmup down
                                # so nothing drives motor1 into the squint.
                                if warmup:
                                    warmup.cancel()
                                    try:
                                        await warmup
                                    except asyncio.CancelledError:
                                        # Swallow only the warmup's own
                                        # cancellation. If THIS loop was
                                        # cancelled while awaiting the
                                        # teardown (stop_auto lands here
                                        # whenever the routine just ended),
                                        # eating the error would leave the
                                        # daemon running after its cancel —
                                        # re-raise it instead.
                                        cur = asyncio.current_task()
                                        if cur is not None and cur.cancelling():
                                            raise

                            # The eyes editorialise on what was just said.
                            # After the warmup teardown so the two do not
                            # overlap, and after playback so motor2 is free.
                            if random.random() < fresh_schema.squint_after_routine_chance:
                                await self._do_squint(fresh_schema)
                                # routines.call() can block up to ~35s, so by
                                # the time the squint beat above returns,
                                # next_blink (scheduled before the routine
                                # started) is heavily overdue. Reschedule
                                # from the post-beat clock — the same
                                # principle _eye_beat's callers already
                                # apply — so the loop doesn't immediately top
                                # out and fire another blink (or squint) 0.2s
                                # after this one.
                                next_blink = asyncio.get_event_loop().time() + random.uniform(
                                    fresh_schema.blink_interval_min, fresh_schema.blink_interval_max
                                )

                        # Schedule next routine using fresh schema values
                        next_routine = now + random.uniform(
                            fresh_schema.routine_interval_min,
                            fresh_schema.routine_interval_max,
                        )
                    else:
                        # Schema gone or empty — still schedule but use original values
                        logger.warning("Auto schema '%s' has no routines, skipping", schema_name)
                        next_routine = now + random.uniform(
                            schema.routine_interval_min, schema.routine_interval_max
                        )
                    await asyncio.sleep(0.2)

                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass
        finally:
            await self._safe_cmd("motor1:stop:0")
            await self._safe_cmd("motor2:stop:0")
            await self._park_eyes_open()

    async def _do_body_shift_auto(self, schema):
        """Body motion using schema's motor range (wider = more varied)."""
        pwm = random.randint(schema.motor_pwm_min, schema.motor_pwm_max)
        dur = random.uniform(schema.motor_dur_min, schema.motor_dur_max)
        direction = random.choice(["forward", "backward"])
        await self._safe_cmd(f"motor1:{direction}:{pwm}")
        await asyncio.sleep(dur)
        await self._safe_cmd("motor1:stop:0")

    # ── Lifecycle ──

    async def stop_all(self):
        await self.stop_idle()
        await self.stop_annoying()
        await self.stop_auto()

    async def sync_to_mode(self, mode: str):
        """Transition daemons to match the given mode.

        Args:
            mode: One of 'awake', 'idle', 'annoying', 'auto', or 'auto:<schema>'.
        """
        if mode == "awake":
            await self.stop_all()
        elif mode == "idle":
            await self.stop_auto()
            await self.stop_annoying()
            await self.start_idle()
        elif mode == "annoying":
            await self.stop_auto()
            await self.stop_idle()
            await self.start_annoying()
        elif mode == "auto":
            # Re-read active schema from config
            cfg = read_auto_modes()
            schema = cfg.active_schema
            if schema:
                logger.info("sync_to_mode: auto -> schema=%s", schema)
                await self.stop_idle()
                await self.stop_annoying()
                await self.start_auto(schema)
            else:
                logger.warning("sync_to_mode: auto but no active schema, falling back to awake")
                await self.stop_all()

    def get_status(self) -> dict:
        """Return current daemon state."""
        return {
            "idle_running": self.idle_running,
            "annoying_running": self.annoying_running,
            "auto_running": self.auto_running,
            "auto_schema": self.current_schema,
        }