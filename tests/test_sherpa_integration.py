"""Real-model integration test for the sherpa-onnx KWS swap.

Everything in test_nigel_wake.py fakes the spotter; this is the one test
that proves the actual model + ~/.nigel_cache/sherpa-kws/keywords.txt
detect "hey nigel" when streamed through SherpaDetector.process() exactly
like detection_loop does live (DETECT_FRAME_BYTES chunks of int16 PCM).

Self-skips (module-level importorskip + skipif) when sherpa_onnx isn't
installed or the model dir is incomplete -- everywhere except a real dev
Mac with the model installed. See docs/superpowers/sdd/2026-08-02-sherpa-
kws-swap/task-2-report.md for the install/keyword-generation steps and
full detection results.

Mac-only finding baked into this test: the onnxruntime CPU execution
provider silently produces zero keyword detections here -- not a
threshold/tuning problem. Confirmed against sherpa-onnx's own pristine
upstream python-api-examples/keyword-spotter.py script run unmodified
against the model's bundled test_wavs/keywords: zero detections on cpu,
correct detection on coreml. This test therefore builds its spotter via
SherpaDetector's spotter_factory hook with provider="coreml" instead of
the class's hardcoded cpu default. Production (bin/nigel_wake.py) keeps
provider="cpu" -- the Dell deploy target is x86_64 Linux, unaffected by
this Apple Silicon macOS quirk.
"""
import importlib.util
import os
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

sherpa_onnx = pytest.importorskip("sherpa_onnx")

WAKE_PATH = Path(__file__).resolve().parents[1] / "bin" / "nigel_wake.py"


def _load_wake():
    spec = importlib.util.spec_from_file_location(
        "nigel_wake_sherpa_integration", WAKE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wake = _load_wake()

MODEL_FILES = ("encoder.onnx", "decoder.onnx", "joiner.onnx",
               "tokens.txt", "keywords.txt")


def _model_dir_complete():
    return all(os.path.exists(os.path.join(wake.SHERPA_KWS_DIR, f))
               for f in MODEL_FILES)


pytestmark = [
    pytest.mark.skipif(
        not _model_dir_complete(),
        reason=f"sherpa KWS model incomplete at {wake.SHERPA_KWS_DIR}"),
    pytest.mark.skipif(
        shutil.which("say") is None,
        reason="macOS 'say' TTS not available"),
]


def _make_real_spotter():
    d = wake.SHERPA_KWS_DIR
    return sherpa_onnx.KeywordSpotter(
        tokens=os.path.join(d, "tokens.txt"),
        encoder=os.path.join(d, "encoder.onnx"),
        decoder=os.path.join(d, "decoder.onnx"),
        joiner=os.path.join(d, "joiner.onnx"),
        keywords_file=os.path.join(d, "keywords.txt"),
        keywords_score=1.0,
        keywords_threshold=0.25,
        num_trailing_blanks=1,
        provider="coreml")


def _say(text, out_path, voice=None):
    cmd = ["say", "-o", str(out_path), "--data-format=LEI16@16000"]
    if voice:
        cmd += ["-v", voice]
    cmd.append(text)
    subprocess.run(cmd, check=True, capture_output=True)


def _detections(wav_path):
    """Streams a WAV through a fresh SherpaDetector in DETECT_FRAME_BYTES
    frames -- same chunk size detection_loop feeds live -- plus ~0.66s of
    trailing silence. The chunked zipformer needs that trailing right
    context to finalize its last decode step; a live mic stream supplies
    it for free via ambient noise, a short TTS clip does not.
    """
    det = wake.SherpaDetector(spotter_factory=_make_real_spotter)
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getframerate() == wake.SR
        assert wf.getnchannels() == 1
        data = wf.readframes(wf.getnframes())
    data += b"\x00\x00" * int(0.66 * wake.SR)
    fb = wake.DETECT_FRAME_BYTES
    fired = 0
    for i in range(0, len(data) - fb + 1, fb):
        frame = np.frombuffer(data[i:i + fb], dtype=np.int16)
        if det.process(frame) >= 0:
            fired += 1
    return fired


class TestSherpaRealModelDetection:
    @pytest.mark.parametrize("voice", [None, "Daniel", "Samantha"])
    def test_positive_phrase_fires(self, tmp_path, voice):
        wav = tmp_path / f"pos_{voice or 'default'}.wav"
        _say("hey nigel", wav, voice=voice)
        assert _detections(wav) >= 1

    def test_negative_phrase_does_not_fire(self, tmp_path):
        wav = tmp_path / "neg.wav"
        _say("what a lovely evening", wav)
        assert _detections(wav) == 0
