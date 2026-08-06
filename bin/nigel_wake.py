#!/usr/bin/env python3
"""nigel_wake — sherpa-onnx wake word listener for Nigel.

Anyone says "hey Nigel" -> chirp -> query via Deepgram -> ask-bird.
Replaces the livekit-wakeword verifier (data-starved custom model) with
sherpa-onnx open-vocabulary keyword spotting (Porcupine's free tier died
before deployment); see
docs/superpowers/specs/2026-08-02-porcupine-wake-word-design.md and its
2026-08-02 addendum.

One arecord process owns the mic for the life of the service. Detection and
query capture read from the SAME stream — the old stop-mic/start-mic handoff
was a race that fed Deepgram silence.

Coexists with nigel_listen (button PTT). Runs as nigel-wake.service.
Dell deps: pip install sherpa-onnx numpy websockets
"""

import asyncio
import glob
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
import wave
import queue as queue_mod
import urllib.parse
import urllib.request

import numpy as np

try:
    import sherpa_onnx
except ImportError:          # absent on the Mac dev venv; main() enforces
    sherpa_onnx = None

try:
    import websockets
except ImportError:          # absent on the Mac dev venv; only used live
    websockets = None

SR = 16000
DETECT_FRAME = 512                         # samples per detector frame
DETECT_FRAME_BYTES = DETECT_FRAME * 2
DG_CHUNK_BYTES = int(SR * 0.2) * 2         # 200ms of S16_LE mono
MAX_REC = 20                               # seconds of query capture
DG_SESSION_GRACE = 10.0                    # extra seconds beyond max_rec before
                                            # giving up on a stalled-but-alive
                                            # Deepgram socket (see _transcribe_ws)
MIC_DEVICE = "plughw:CARD=Audio,DEV=0"
DETECT_GAIN = 4.0                          # mic gain is low; matches old code
CAPTURE_GAIN = 6.0

NIGEL_API_URL = os.environ.get("NIGEL_API_URL", "http://127.0.0.1:8500")
ASK_BIRD = os.path.expanduser("~/.local/bin/ask-bird")
CHIRP_DIR = os.path.expanduser("~/.nigel_cache/annoying")
CHIRP_MAX_SECONDS = 1.2                    # longer clips tend to be compound
                                            # calls/phrases, not plain chirps
FALLBACK_POOL_SIZE = 3                     # when nothing passes the gate, use
                                            # the N shortest measured clips
                                            # instead of the full (speechy) pool
_chirp_pool_cache = None                   # lazily computed, dir is static at runtime
SHERPA_KWS_DIR = os.environ.get(
    "SHERPA_KWS_DIR", os.path.expanduser("~/.nigel_cache/sherpa-kws"))
SHERPA_KWS_FILES = ("encoder.onnx", "decoder.onnx", "joiner.onnx",
                    "tokens.txt", "keywords.txt")
SHERPA_MODEL_TARBALL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases "
    "(kws-models asset "
    "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2)")

# Deepgram nova-3 keyterm prompting: without it, tiki vocabulary loses to
# common-English priors ("rum barrel" -> "run, Carol", "Navy Grog" ->
# "Navy Brock", "Donn" -> "Dawn"). The drink cache index is the canonical
# list of drink names Nigel can answer instantly, so its keys ARE the boost
# list; CANON_KEYTERMS adds the proper nouns the tiki-chatter lore speaks
# in. nova-3 accepts at most 100 keyterm params per request.
CACHE_INDEX_PATH = os.path.expanduser("~/.nigel_cache/cache_index.json")
CANON_KEYTERMS = (
    "Don the Beachcomber",
    "Donn Beach",
    "Trader Vic",
    "Victor Bergeron",
    "Stephen Crane",
    "Mai-Kai",
    "Kahiki",
    "Kalapu Atoll",
    "tiki",
    "orgeat",
    "falernum",
    "demerara rum",
    # Donn/Vic-era classics NOT in the drink cache index (yet) — spoken
    # often enough at the bar to earn a standing boost.
    "Navy Grog",
    "Three Dots and a Dash",
    "Missionary's Downfall",
    "Pearl Diver",
    "Fog Cutter",
    "Scorpion",
    "Hurricane",
    "Singapore Sling",
    "Suffering Bastard",
    "Test Pilot",
    "Saturn",
    "Chief Lapu Lapu",
)
MAX_KEYTERMS = 100


def say(msg):
    print(msg, flush=True)


def _load_env_key(*names):
    """Resolve a secret from the environment, then ~/.hermes/.env.

    Returns None when absent — import must stay side-effect free, so the
    caller (main) decides whether missing means exit.
    """
    for name in names:
        val = os.environ.get(name)
        if val:
            return val
    env_file = os.path.expanduser("~/.hermes/.env")
    if os.path.exists(env_file):
        with open(env_file) as fh:
            for line in fh:
                for name in names:
                    if line.startswith(name + "="):
                        return line.split("=", 1)[1].strip()
    return None


def amplify_audio(raw_bytes, factor):
    """Amplify raw int16 PCM by factor, clipped to int16 range."""
    samples = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32)
    samples *= factor
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


class FrameSlicer:
    """Re-chunks an arbitrary byte stream into exact fixed-size frames.

    arecord's pipe yields whatever read() returns; the detector needs exactly
    512 samples and Deepgram wants steady 200ms chunks.
    """

    def __init__(self, frame_bytes):
        self.frame_bytes = frame_bytes
        self._buf = bytearray()

    def feed(self, data):
        self._buf.extend(data)
        frames = []
        while len(self._buf) >= self.frame_bytes:
            frames.append(bytes(self._buf[: self.frame_bytes]))
            del self._buf[: self.frame_bytes]
        return frames

    def flush(self):
        self._buf.clear()


class SpeechGate:
    """Answers 'is Nigel speaking?' cheaply, without hammering the API.

    Fail-open: if the API is unreachable we assume quiet — a missed
    suppression is a false wake, a fail-closed gate is a deaf bird.
    """

    def __init__(self, ttl=0.2, now=time.monotonic, fetch=None):
        self.ttl = ttl
        self.now = now
        self.fetch = fetch or self._fetch_api
        self._cached = False
        self._cached_at = None      # None -> never fetched
        self._was_speaking = False
        self._err_logged = False

    @staticmethod
    def _fetch_api():
        with urllib.request.urlopen(
                f"{NIGEL_API_URL}/nigel/speech/state", timeout=1) as resp:
            return bool(json.load(resp).get("speaking"))

    def speaking(self):
        t = self.now()
        if self._cached_at is not None and t - self._cached_at < self.ttl:
            return self._cached
        try:
            self._cached = self.fetch()
            self._err_logged = False
        except Exception as e:
            if not self._err_logged:
                say(f"  [speech-state poll failed, assuming quiet: {e}]")
                self._err_logged = True
            self._cached = False
        self._cached_at = t
        return self._cached

    def poll_transition(self):
        """True exactly when speaking just ended -> caller flushes buffers."""
        now_speaking = self.speaking()
        ended = self._was_speaking and not now_speaking
        self._was_speaking = now_speaking
        return ended


class MicStream:
    """Owns the one arecord process; everyone else reads from its queue.

    The Rustpotter attempt died on two processes fighting for the USB mic.
    Nothing else may open the device while the service runs.
    """

    def __init__(self, popen_factory=None, max_chunks=50,
                 backoff_start=1.0, backoff_max=10.0, sleep=time.sleep):
        self.popen_factory = popen_factory or self._spawn_arecord
        self.max_chunks = max_chunks
        self.backoff_start = backoff_start
        self.backoff_max = backoff_max
        self.sleep = sleep
        self.queue = queue_mod.Queue()
        self.restarts = 0
        self._proc = None
        self._proc_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    @staticmethod
    def _spawn_arecord():
        return subprocess.Popen(
            ["arecord", "-D", MIC_DEVICE, "-r", str(SR), "-c", "1",
             "-f", "S16_LE", "-t", "raw"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)

    def start(self):
        self._proc = self.popen_factory()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    def _reader(self):
        backoff = self.backoff_start
        while not self._stop.is_set():
            chunk = b""
            try:
                # Snapshot proc under lock, then release before blocking read
                with self._proc_lock:
                    proc = self._proc
                chunk = proc.stdout.read(4096)
            except Exception:
                pass
            if chunk:
                backoff = self.backoff_start
                if self.queue.qsize() >= self.max_chunks:
                    try:
                        self.queue.get_nowait()   # drop oldest, stay bounded
                    except queue_mod.Empty:
                        pass
                self.queue.put(chunk)
                continue
            # EOF: arecord died (USB hiccup, device renumber). Respawn.
            if self._stop.is_set():
                break
            say(f"  [mic stream ended; restarting arecord in {backoff:.0f}s]")
            self.sleep(backoff)
            backoff = min(backoff * 2, self.backoff_max)
            if self._stop.is_set():
                break
            try:
                with self._proc_lock:
                    # Terminate the old (dead) process before respawning
                    if self._proc:
                        try:
                            self._proc.terminate()
                            self._proc.wait(timeout=0.5)
                        except Exception:
                            pass
                    self._proc = self.popen_factory()
                    self.restarts += 1
            except Exception as e:
                say(f"  [arecord respawn failed: {e}]")

    def read(self, timeout=1.0):
        try:
            return self.queue.get(timeout=timeout)
        except queue_mod.Empty:
            return None

    def flush(self):
        while True:
            try:
                self.queue.get_nowait()
            except queue_mod.Empty:
                return

    def stop(self):
        self._stop.set()
        with self._proc_lock:
            if self._proc:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except Exception:
                    self._proc.kill()
        if self._thread:
            self._thread.join(timeout=3)
        # Check again in case reader respawned during join
        with self._proc_lock:
            if self._proc:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except Exception:
                    self._proc.kill()


def api_post(path, timeout=10):
    try:
        req = urllib.request.Request(f"{NIGEL_API_URL}{path}", method="POST")
        urllib.request.urlopen(req, timeout=timeout).close()
        return True
    except Exception as e:
        say(f"  [api post {path} failed: {e}]")
        return False


def api_get_json(path, timeout=3):
    try:
        with urllib.request.urlopen(f"{NIGEL_API_URL}{path}",
                                    timeout=timeout) as resp:
            return json.load(resp)
    except Exception as e:
        say(f"  [api get {path} failed: {e}]")
        return None


def play_chirp():
    """Acknowledge the wake with a non-speech squawk, instantly.

    Plays via paplay directly, NOT through the API's beak pipeline: the ack
    only works as an "I heard you" cue if it lands within ~a second, and the
    API path uploads a beak timeline to the ESP32 first — observed multi-
    second delays and one 10s timeout that swallowed the chirp entirely.
    Cost: the beak doesn't move for the chirp; answers keep full beak sync.
    A squawk is not speech, so it can't pollute the transcript (the
    documented failure was a SPOKEN greeting doing exactly that).
    """
    wavs = _short_chirp_pool()
    if not wavs:
        return
    try:
        subprocess.Popen(["paplay", random.choice(wavs)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        say(f"  [chirp failed: {e}]")


def _short_chirp_pool():
    """Wav files in CHIRP_DIR at or under CHIRP_MAX_SECONDS.

    Longer clips in this directory are compound bird calls that can contain
    word-like syllables; capping duration keeps the ack to plain chirps/
    whistles. Computed once per process — the directory doesn't change while
    the service runs.

    If nothing passes the gate, fall back to the FALLBACK_POOL_SIZE shortest
    successfully-measured clips — NOT the full pool. Falling back to the full
    pool would recreate the transcript pollution the gate exists to prevent
    (long, speechy clips playing into the Deepgram capture window). Files
    whose duration couldn't be read are excluded from both the gate and the
    fallback.
    """
    global _chirp_pool_cache
    if _chirp_pool_cache is not None:
        return _chirp_pool_cache

    all_wavs = glob.glob(f"{CHIRP_DIR}/*.wav")
    measured = []   # (path, duration) for files that read successfully
    short = []
    for path in all_wavs:
        try:
            with wave.open(path, "rb") as wf:
                duration = wf.getnframes() / wf.getframerate()
        except Exception as e:
            say(f"  [chirp duration check failed for {path}: {e}]")
            continue
        measured.append((path, duration))
        if duration <= CHIRP_MAX_SECONDS:
            short.append(path)

    if short:
        _chirp_pool_cache = short
    else:
        measured.sort(key=lambda pd: pd[1])
        _chirp_pool_cache = [path for path, _ in measured[:FALLBACK_POOL_SIZE]]
    return _chirp_pool_cache


def ensure_awake():
    """Wake word in idle mode literally wakes the bird up."""
    data = api_get_json("/nigel/mode")
    if data and data.get("mode") == "idle":
        api_post("/nigel/mode?mode=awake", timeout=3)


def stop_body_animation():
    """End the wake-time animation early (failed capture, silent dispatch)."""
    threading.Thread(
        target=api_post, args=("/nigel/body/stop",),
        kwargs={"timeout": 3}, daemon=True).start()


def start_listening_cue():
    """Silent "I'm listening" cue — currently a crisp double blink.

    Replaces the pre-capture chirp: the ack sound played through the same
    puck that owns the mic and masked the opening words of one-breath
    questions. What the cue looks like is the API's business (see
    /nigel/listen/start); this only signals that capture is beginning.
    Threaded fire-and-forget so a slow API can't delay the capture.
    """
    threading.Thread(
        target=api_post, args=("/nigel/listen/start",),
        kwargs={"timeout": 5}, daemon=True).start()


def _keyterm_params(index_path=None):
    """Repeated &keyterm= URL params for nova-3 keyterm prompting.

    Reads the drink cache index fresh each capture so newly cached drinks
    are boosted without a service restart. Fail-open: a missing or corrupt
    index just means the canon terms alone (never a failed capture).
    """
    terms = list(CANON_KEYTERMS)
    try:
        with open(index_path or CACHE_INDEX_PATH) as f:
            loaded = json.load(f)
        # Shape-check valid-but-wrong JSON: a bare string would extend()
        # per-character garbage into the 100-term budget, and a scalar's
        # TypeError would escape this fail-open into transcribe_stream's
        # broad except — every capture "didn't catch anything" until the
        # file is fixed. Only dict/list shapes carry drink names.
        if isinstance(loaded, (dict, list)):
            terms.extend(loaded)
    except (OSError, ValueError, TypeError):
        pass
    seen, deduped = set(), []
    for term in terms:
        term = str(term).strip()
        key = term.lower()
        if term and key not in seen:
            seen.add(key)
            deduped.append(term)
    return "".join(
        f"&keyterm={urllib.parse.quote(t)}" for t in deduped[:MAX_KEYTERMS])


async def _transcribe_ws(stream, dg_key, max_rec):
    url = (f"wss://api.deepgram.com/v1/listen?model=nova-3"
           f"&encoding=linear16&sample_rate={SR}"
           # interim_results=true is load-bearing twice over: Deepgram
           # 400-rejects utterance_end_ms without it, and with it false a
           # live capture ran the full 20s because speech_final never came.
           # Interim partials stream in but recv() only collects finals.
           f"&channels=1&smart_format=true&interim_results=true"
           f"&endpointing=2000&utterance_end_ms=2000"
           f"{_keyterm_params()}")
    results = []
    slicer = FrameSlicer(DG_CHUNK_BYTES)
    done = asyncio.Event()
    async with websockets.connect(
            url, additional_headers={"Authorization": f"Token {dg_key}"}) as ws:
        loop = asyncio.get_running_loop()
        t0 = time.time()

        async def send():
            closed = False
            while time.time() - t0 < max_rec and not done.is_set():
                raw = await loop.run_in_executor(None, stream.read, 0.5)
                if raw is None:
                    continue
                for chunk in slicer.feed(raw):
                    try:
                        await ws.send(amplify_audio(chunk, CAPTURE_GAIN))
                    except websockets.ConnectionClosed:
                        # Server hung up early — stop sending but keep
                        # whatever recv() already collected.
                        closed = True
                        break
                if closed:
                    break
            if not closed:
                try:
                    await ws.send(json.dumps({"type": "CloseStream"}))
                except websockets.ConnectionClosed:
                    pass

        async def recv():
            async for msg in ws:
                data = json.loads(msg)
                if data.get("type") == "Results":
                    alt = data["channel"]["alternatives"][0]
                    text = alt.get("transcript", "").strip()
                    if text and data.get("is_final"):
                        results.append(text)
                    if data.get("speech_final") and results:
                        done.set()
                elif data.get("type") == "UtteranceEnd" and results:
                    # Second end-of-speech signal; either one ends capture.
                    done.set()

        # recv() otherwise iterates until the server closes the socket; a
        # stalled-but-alive connection would deafen the bird indefinitely
        # (this runs on the detection thread). Bound the whole exchange —
        # on timeout this raises out to transcribe_stream's except, which
        # already returns None on any failure.
        await asyncio.wait_for(asyncio.gather(send(), recv()),
                               timeout=max_rec + DG_SESSION_GRACE)
    return " ".join(results).strip() if results else None


def transcribe_stream(stream, dg_key, max_rec=MAX_REC):
    try:
        return asyncio.run(_transcribe_ws(stream, dg_key, max_rec))
    except asyncio.TimeoutError:
        # str(TimeoutError()) is "" — a bare "[dg err: ]" would be the only
        # trace this ever happened. Name it explicitly.
        say(f"  [dg session timeout after {max_rec + DG_SESSION_GRACE:.0f}s"
            f" — socket stalled, dropping capture]")
        return None
    except Exception as e:
        say(f"  [dg err: {type(e).__name__}: {e}]")
        return None


def dispatch_ask_bird(text, on_start=None):
    """Run ask-bird and wait for it.

    on_start, if given, is called with the live Popen handle right after
    spawn and again with None once the child is done — lets AnswerWorker
    track the in-flight child so a service stop can terminate it instead of
    orphaning it (see AnswerWorker.terminate_child).
    """
    t0 = time.time()
    try:
        proc = subprocess.Popen([ASK_BIRD, text], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
    except Exception as e:
        say(f"  [ask-bird failed: {e}]")
        return
    if on_start is not None:
        on_start(proc)
    try:
        try:
            stdout, stderr = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            say("  [ask-bird timed out after 120s]")
            return
    finally:
        if on_start is not None:
            on_start(None)
    say(f"  llm={time.time() - t0:.1f}s")
    for line in stdout.strip().split("\n"):
        if line.strip():
            say(f"  {line.strip()}")
    if proc.returncode:
        say(f"  [err {proc.returncode}]: {stderr.strip()[:200]}")


class AnswerWorker:
    """Runs the ask-bird dispatch off the detection thread, one at a time.

    With the answer in a worker thread, detection_loop keeps consuming mic
    audio during the whole reply: SpeechGate stops Nigel from waking on his
    own voice, and the loop's busy check swallows fresh wakes until this
    answer lands. The moment ask-bird exits, busy() drops and the next
    "hey Nigel" is live — no recovery window.
    """

    def __init__(self, target=None):
        self._target = target if target is not None else self._dispatch_tracked
        self._thread = None
        self._child = None
        self._child_lock = threading.Lock()

    def _dispatch_tracked(self, text):
        dispatch_ask_bird(text, on_start=self._set_child)

    def _set_child(self, proc):
        with self._child_lock:
            self._child = proc

    def terminate_child(self, wait_timeout=2.0):
        """Best-effort kill of an in-flight ask-bird child.

        The worker thread dies with the process on service stop, but the
        ask-bird child it spawned is a separate OS process and survives as
        an orphan, still playing audio through the API. Called from cleanup
        on SIGTERM/SIGINT.
        """
        with self._child_lock:
            proc = self._child
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=wait_timeout)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def busy(self):
        t = self._thread
        return t is not None and t.is_alive()

    def start(self, text):
        """Spawn the answer thread. False if one is already in flight."""
        if self.busy():
            return False

        def _run():
            try:
                self._target(text)
            finally:
                # The interaction is over — the animation must not keep
                # running out its clock, even if ask-bird blew up.
                stop_body_animation()
                say("(listening)")

        self._thread = threading.Thread(target=_run, daemon=True,
                                        name="answer-worker")
        self._thread.start()
        return True

    def join(self, timeout=None):
        t = self._thread
        if t is not None:
            t.join(timeout)


def handle_wake(stream, dg_key, worker=None):
    say("(wake!)")
    start_listening_cue()
    ensure_awake()
    say("(capturing)")
    t_cap = time.time()
    text = transcribe_stream(stream, dg_key)
    say(f"  cap={time.time() - t_cap:.1f}s")
    # No chirp on success: cache hits start speaking in ~0.4s and the ack
    # stepped all over the answer. The double blink already acknowledged the
    # wake; a caught question is acknowledged by the answer itself.
    if text:
        say(f'  "{text}"')
        if worker is not None and worker.start(text):
            # Answer runs on the worker thread; detection resumes as soon as
            # we return. The worker stops the body animation when it's done.
            stream.flush()
            say("(listening — answer in flight)")
            return
        dispatch_ask_bird(text)
    else:
        say("  (didn't catch anything)")
        # Nothing is about to play, so the "huh?" chirp can't step on an
        # answer — and without it a missed capture is indistinguishable
        # from being ignored.
        play_chirp()
    # Either the interaction is over or nothing was heard — in both cases the
    # animation must not keep running out its clock.
    stop_body_animation()
    stream.flush()
    say("(listening)")


class SherpaDetector:
    """Adapts sherpa_onnx.KeywordSpotter to the old detector contract:
    process(int16 frame) -> int (>=0 on detection), delete() (no-op).

    detection_loop only ever calls process()/delete(); everything else here
    is internal to keep that contract identical to the retired Porcupine
    wrapper.
    """

    def __init__(self, model_dir=SHERPA_KWS_DIR, spotter_factory=None):
        if spotter_factory is not None:
            self._spotter = spotter_factory()
        else:
            self._spotter = sherpa_onnx.KeywordSpotter(
                tokens=os.path.join(model_dir, "tokens.txt"),
                encoder=os.path.join(model_dir, "encoder.onnx"),
                decoder=os.path.join(model_dir, "decoder.onnx"),
                joiner=os.path.join(model_dir, "joiner.onnx"),
                keywords_file=os.path.join(model_dir, "keywords.txt"),
                keywords_score=1.0,
                # 0.20 (down from 0.25): tap forensics on 2026-08-02 showed
                # zero ambience false-fires even at 0.05, while mid-distance
                # attempts on the lavalier mic sit right at the margin.
                # Tune without a deploy via SHERPA_KWS_THRESHOLD.
                keywords_threshold=float(
                    os.environ.get("SHERPA_KWS_THRESHOLD", "0.20")),
                num_trailing_blanks=1,
                provider="cpu",
                # One thread: onnxruntime's intra-op pool busy-spins between
                # inferences, and we infer 31x/sec — the pool burned a steady
                # 45% CPU on the Dell while "idle". Single-threaded decode
                # measured RTF 0.043, still ~20x faster than realtime.
                num_threads=1)
        self._stream = self._spotter.create_stream()

    def process(self, pcm_int16):
        samples = pcm_int16.astype(np.float32) / 32768.0
        self._stream.accept_waveform(SR, samples)
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            result = self._spotter.get_result(self._stream)
            if result:
                # Detection fired during drain; required: without this, one utterance can double-fire.
                self._spotter.reset_stream(self._stream)
                return 0
        # Check once more after drain completes in case result was pending
        result = self._spotter.get_result(self._stream)
        if result:
            self._spotter.reset_stream(self._stream)
            return 0
        return -1

    def reset(self):
        """Drop accumulated acoustic context.

        Called when Nigel stops talking: with detection now live during the
        answer, the stream has been fed his own voice, and stale context
        must not linger into the next listen.
        """
        self._spotter.reset_stream(self._stream)

    def delete(self):
        pass    # present for contract parity; sherpa_onnx has no handle to free


def detection_loop(stream, detector, gate, on_wake, running=None, busy=None):
    slicer = FrameSlicer(DETECT_FRAME_BYTES)
    # Debug tap: NIGEL_WAKE_TAP=/path appends every raw chunk this loop
    # consumes — ground truth for "what did the detector actually hear".
    # Ring semantics via NIGEL_WAKE_TAP_MAX_MB (default 256): at the cap the
    # file rotates to <path>.old and restarts, so an unattended tap holds the
    # MOST RECENT cap..2x-cap of audio — a stop-at-cap tap would have
    # recorded the wrong window by the time an intermittent bug recurs.
    tap = None
    tap_max = 256 * 10**6
    tap_path = os.environ.get("NIGEL_WAKE_TAP")
    if tap_path:
        # Parsed only when the tap is on, and never fatally: a malformed
        # override from a systemd drop-in must not kill wake listening —
        # worst case the tap just runs with the default cap.
        try:
            tap_max = int(
                float(os.environ.get("NIGEL_WAKE_TAP_MAX_MB", "256")) * 1e6)
        except ValueError:
            say(f"  [tap: bad NIGEL_WAKE_TAP_MAX_MB, using {tap_max} bytes]")
        tap = open(tap_path, "ab")
        say(f"  [tap: writing consumed audio to {tap_path}]")
    while running is None or running():
        if gate.poll_transition():
            # Nigel just stopped talking; his tail audio is still buffered
            # and must not reach the detector — and the detector itself has
            # been decoding his voice the whole answer, so its context goes
            # too (reset is optional on the detector contract).
            slicer.flush()
            stream.flush()
            reset = getattr(detector, "reset", None)
            if reset is not None:
                reset()
        raw = stream.read(timeout=1.0)
        if raw is None:
            continue
        if tap:
            tap.write(raw)
            tap.flush()
            if tap.tell() > tap_max:
                tap.close()
                os.replace(tap_path, tap_path + ".old")
                tap = open(tap_path, "ab")
        for frame in slicer.feed(raw):
            pcm = np.frombuffer(amplify_audio(frame, DETECT_GAIN),
                                dtype=np.int16)
            if detector.process(pcm) >= 0:
                if gate.speaking():
                    say("  (detection while speaking — ignored)")
                    continue
                if busy is not None and busy():
                    say("  (detection while answering — ignored)")
                    continue
                on_wake()
                slicer.flush()
                stream.flush()
                break


def main(argv=None):
    args = argv if argv is not None else sys.argv[1:]
    detect_only = "--detect-only" in args

    if sherpa_onnx is None:
        sys.exit("ERROR: sherpa_onnx not installed. pip install sherpa-onnx")
    for fname in SHERPA_KWS_FILES:
        fpath = os.path.join(SHERPA_KWS_DIR, fname)
        if not os.path.exists(fpath):
            sys.exit(f"ERROR: model file not found: {fpath} — download "
                     f"the KWS model from {SHERPA_MODEL_TARBALL}")
    dg_key = _load_env_key("DEEPGRAM_KEY", "DEEPGRAM_API_KEY")
    if not dg_key and not detect_only:
        sys.exit("ERROR: no Deepgram key in env or ~/.hermes/.env")

    detector = SherpaDetector()
    stream = MicStream()
    gate = SpeechGate()
    worker = AnswerWorker() if not detect_only else None

    def cleanup(*_):
        if worker is not None:
            worker.terminate_child()
        stream.stop()
        detector.delete()
        sys.exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, cleanup)

    say("")
    say("Nigel — wake word mode (sherpa-onnx)")
    say('  Say "hey Nigel" then your question')
    say("")
    stream.start()
    say("(listening)")

    if detect_only:
        detection_loop(stream, detector, gate,
                       lambda: say("  DETECTED hey nigel"))
    else:
        detection_loop(stream, detector, gate,
                       lambda: handle_wake(stream, dg_key, worker=worker),
                       busy=worker.busy)


if __name__ == "__main__":
    main()
