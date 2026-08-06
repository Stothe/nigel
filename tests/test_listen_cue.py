"""Tests for the listening cue (double blink replaces the wake chirp).

Spec: docs/superpowers/specs/2026-08-06-listening-cue-design.md. The wake
listener's pre-capture chirp played through the same puck that owns the mic
and masked the opening words of one-breath questions. /nigel/listen/start is
the wake script's "capture is beginning" signal; the cue it renders — today
a crisp double blink (idle blinks are singles, so a double reads as a
deliberate ack) — is the endpoint's own business.
"""
import pytest
from fastapi.testclient import TestClient

from nigel_api import main as main_module


class FakeDaemon:
    def __init__(self):
        self.calls = []

    async def blink_eyes(self, pwm, count=1):
        self.calls.append(("blink_eyes", pwm, count))
        return "OK: blink"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main_module, "_body_anim_task", None)
    return TestClient(main_module.app)


class TestListenStart:
    def test_cue_is_a_crisp_double_blink(self, client, monkeypatch):
        fake = FakeDaemon()
        monkeypatch.setattr(main_module, "daemon_mgr", fake)
        resp = client.post("/nigel/listen/start")
        assert resp.status_code == 200
        body = resp.json()
        assert body["listening"] is True
        assert body["cue"] == "double_blink"
        # 255 is the crisp band; 2 blinks so it can't be mistaken for an
        # ambient single.
        assert fake.calls == [("blink_eyes", 255, 2)]
