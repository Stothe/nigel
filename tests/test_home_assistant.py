"""Tests for Home Assistant integration: contract tests proving the real
client raises as documented, plus a FakeHomeAssistant test double for
anything that calls into HA — styled after tests/test_switchtest.py's
FakeESP32/FakeDaemonMgr pattern."""
import asyncio
import httpx
import pytest
from nigel_api import home_assistant


class _FakeHTTPResponse:
    """Minimal stand-in for an httpx.Response."""
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data if json_data is not None else {}
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}: {self.text}",
                request=httpx.Request("POST", "http://fake"),
                response=self,
            )

    def json(self):
        return self._json


class _FakeAsyncClient:
    """Minimal stand-in for httpx.AsyncClient — enough for home_assistant.py's
    module-level shared client: `client = _get_client(); await client.post/get(...)`.

    Records every post/get call (url, kwargs) so contract tests can assert on
    URL, payload, and headers without hitting the network.
    """
    def __init__(self, response):
        self._response = response
        self.calls = []

    def __call__(self, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(("POST", url, json, headers, timeout))
        return self._response

    async def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers, timeout))
        return self._response

    async def aclose(self):
        pass


def _fake_httpx(fake_client):
    """Build a stand-in for the `httpx` module reference inside
    home_assistant.py: just enough to satisfy `httpx.AsyncClient()`."""
    return type("M", (), {"AsyncClient": fake_client})


@pytest.fixture(autouse=True)
def _reset_shared_client():
    """home_assistant caches one client at module scope (`_get_client`), and
    each test below monkeypatches `home_assistant.httpx` with its own fake.
    Without a reset, a client created under an earlier test's fake would
    survive (module state, not undone by monkeypatch) and leak into a later
    test instead of being (re)built against that test's fake httpx."""
    asyncio.run(home_assistant.close_client())
    yield
    asyncio.run(home_assistant.close_client())


class TestHaCallContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.ha_call("light/turn_on", "light.bar_overhead"))

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=500, text="server error")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            asyncio.run(home_assistant.ha_call("light/turn_on", "light.bar_overhead"))
        assert "500" in str(exc_info.value)

    def test_returns_json_on_success(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"ok": True})
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        result = asyncio.run(home_assistant.ha_call("light/turn_on", "light.bar_overhead"))
        assert result == {"ok": True}


class TestAlexaSpeakContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.alexa_speak("hello"))

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=400, text="bad request")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            asyncio.run(home_assistant.alexa_speak("hello"))
        assert "400" in str(exc_info.value)

    def test_empty_body_success_returns_ok_true(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, text="")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        result = asyncio.run(home_assistant.alexa_speak("hello"))
        assert result == {"ok": True}


class TestAlexaRestoreVolumeContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.alexa_restore_volume())

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=500, text="server error")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            asyncio.run(home_assistant.alexa_restore_volume(device="office_2"))
        assert "500" in str(exc_info.value)

    def test_posts_entity_id_and_returns_ok_true_on_empty_body(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, text="")
        fake_client = _FakeAsyncClient(response)
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(fake_client))
        result = asyncio.run(home_assistant.alexa_restore_volume(device="Lounge_Echo_Dot"))
        assert result == {"ok": True}
        method, url, payload, headers, timeout = fake_client.calls[0]
        assert method == "POST"
        assert url == f"{home_assistant.HA_URL}/api/services/alexa_media/restore_volume"
        assert payload == {"entity_id": "media_player.lounge_echo_dot"}
        assert headers["Authorization"] == "Bearer fake-token"
        assert timeout == 10.0


class TestAlexaSetVolumeContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.alexa_set_volume())

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=400, text="bad request")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            asyncio.run(home_assistant.alexa_set_volume(volume=8, device="office_2"))
        assert "400" in str(exc_info.value)

    def test_posts_volume_level_scaled_from_0_15(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"ok": True})
        fake_client = _FakeAsyncClient(response)
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(fake_client))
        result = asyncio.run(home_assistant.alexa_set_volume(volume=15, device="office_2"))
        assert result == {"ok": True}
        method, url, payload, headers, timeout = fake_client.calls[0]
        assert method == "POST"
        assert url == f"{home_assistant.HA_URL}/api/services/media_player/volume_set"
        assert payload == {"entity_id": "media_player.office_2", "volume_level": 1.0}
        assert headers["Authorization"] == "Bearer fake-token"
        assert timeout == 10.0

    def test_clamps_volume_level_to_0_1_range(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"ok": True})
        fake_client = _FakeAsyncClient(response)
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(fake_client))
        asyncio.run(home_assistant.alexa_set_volume(volume=999, device="office_2"))
        _, _, payload, _, _ = fake_client.calls[0]
        assert payload["volume_level"] == 1.0


class TestAlexaGetVolumeContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.alexa_get_volume())

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=500, text="server error")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(home_assistant.alexa_get_volume(device="office_2"))

    def test_returns_volume_level_float_from_state_attributes(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(
            status_code=200,
            json_data={"attributes": {"volume_level": 0.6}},
        )
        fake_client = _FakeAsyncClient(response)
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(fake_client))
        result = asyncio.run(home_assistant.alexa_get_volume(device="Office_2"))
        assert result == 0.6
        method, url, headers, timeout = fake_client.calls[0]
        assert method == "GET"
        assert url == f"{home_assistant.HA_URL}/api/states/media_player.office_2"
        assert headers["Authorization"] == "Bearer fake-token"
        assert timeout == 5.0

    def test_falls_back_to_0_5_when_volume_level_attribute_absent(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"attributes": {}})
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        result = asyncio.run(home_assistant.alexa_get_volume(device="office_2"))
        assert result == 0.5


class TestAlexaGetStateContract:
    def test_raises_without_token(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", None)
        with pytest.raises(RuntimeError, match="HA_TOKEN not configured"):
            asyncio.run(home_assistant.alexa_get_state())

    def test_raises_on_http_error(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=404, text="not found")
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            asyncio.run(home_assistant.alexa_get_state(device="media_player.office_2"))
        assert "404" in str(exc_info.value)

    def test_returns_full_state_json(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        state = {"entity_id": "media_player.office_2", "state": "playing"}
        response = _FakeHTTPResponse(status_code=200, json_data=state)
        fake_client = _FakeAsyncClient(response)
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(fake_client))
        result = asyncio.run(home_assistant.alexa_get_state(device="media_player.office_2"))
        assert result == state
        method, url, headers, timeout = fake_client.calls[0]
        assert method == "GET"
        assert url == f"{home_assistant.HA_URL}/api/states/media_player.office_2"
        assert headers["Authorization"] == "Bearer fake-token"
        assert timeout == 5.0


class TestSharedClient:
    """6a: home_assistant should reuse one httpx.AsyncClient across calls
    instead of opening a fresh one per request."""

    def test_get_client_returns_same_instance_across_calls(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"ok": True})
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))

        async def two_calls():
            await home_assistant.ha_call("light/turn_on", "light.bar_overhead")
            await home_assistant.alexa_speak("hi")
            return home_assistant._client

        client_after = asyncio.run(two_calls())
        assert client_after is not None
        # Same object serviced both requests — no fresh client per call.
        assert home_assistant._client is client_after

    def test_close_client_drops_the_cached_client(self, monkeypatch):
        monkeypatch.setattr(home_assistant, "HA_TOKEN", "fake-token")
        response = _FakeHTTPResponse(status_code=200, json_data={"ok": True})
        monkeypatch.setattr(home_assistant, "httpx", _fake_httpx(_FakeAsyncClient(response)))
        asyncio.run(home_assistant.ha_call("light/turn_on", "light.bar_overhead"))
        assert home_assistant._client is not None
        asyncio.run(home_assistant.close_client())
        assert home_assistant._client is None


class FakeHomeAssistant:
    """Stands in for the home_assistant module wherever code calls into HA.

    Mirrors the real contract (home_assistant.py, verified by the tests
    above): ha_call/alexa_speak/alexa_get_state all RAISE on failure — none
    of them return an error dict. RuntimeError on missing token;
    httpx.HTTPError subclasses on transport/HTTP failure. `raises` maps a
    call key to the exception to raise instead of succeeding; anything not
    in `raises` returns the matching entry in `responses`, or a generic
    ok-shaped default.
    """
    def __init__(self, responses=None, raises=None):
        self.responses = responses or {}
        self.raises = raises or {}
        self.calls = []

    async def ha_call(self, service, entity_id, **data):
        self.calls.append(("ha_call", service, entity_id, data))
        key = f"ha_call:{service}:{entity_id}"
        if key in self.raises:
            raise self.raises[key]
        return self.responses.get(key, {"ok": True})

    async def alexa_speak(self, text, device="office"):
        self.calls.append(("alexa_speak", text, device))
        key = f"alexa_speak:{device}"
        if key in self.raises:
            raise self.raises[key]
        return self.responses.get(key, {"ok": True})

    async def alexa_get_state(self, device="media_player.lounge_echo_dot"):
        self.calls.append(("alexa_get_state", device))
        key = f"alexa_get_state:{device}"
        if key in self.raises:
            raise self.raises[key]
        return self.responses.get(key, {"state": "idle"})

    async def alexa_set_volume(self, volume=8, device="office_2"):
        self.calls.append(("alexa_set_volume", volume, device))
        key = f"alexa_set_volume:{device}"
        if key in self.raises:
            raise self.raises[key]
        return self.responses.get(key, {"ok": True})

    async def alexa_get_volume(self, device="office_2"):
        """Returns a 0.0-1.0 float, not a dict — matches the real module,
        which reads volume_level straight out of the HA state payload and
        falls back to 0.5 when the attribute is absent."""
        self.calls.append(("alexa_get_volume", device))
        key = f"alexa_get_volume:{device}"
        if key in self.raises:
            raise self.raises[key]
        return self.responses.get(key, 0.5)


class TestFakeHomeAssistant:
    def test_raises_when_configured(self):
        fake = FakeHomeAssistant(raises={"alexa_speak:office": RuntimeError("boom")})
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(fake.alexa_speak("hello"))

    def test_returns_configured_response(self):
        fake = FakeHomeAssistant(responses={"alexa_speak:office": {"ok": True, "id": 42}})
        result = asyncio.run(fake.alexa_speak("hello"))
        assert result == {"ok": True, "id": 42}

    def test_records_calls(self):
        fake = FakeHomeAssistant()
        asyncio.run(fake.alexa_speak("hello", device="lounge"))
        assert fake.calls == [("alexa_speak", "hello", "lounge")]
