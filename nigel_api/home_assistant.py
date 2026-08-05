"""Home Assistant integration for Nigel.

Calls HA services to control lights, routines, and Alexa via Nabu Casa.
"""

import os
import logging
import httpx

logger = logging.getLogger(__name__)

HA_URL = os.environ.get("HA_URL", "http://nigel.local:8123")
HA_TOKEN = os.environ.get("HASS_TOKEN") or os.environ.get("HA_TOKEN")

if not HA_TOKEN:
    logger.warning("HA_TOKEN/HASS_TOKEN not set; HA integration disabled")


_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    """Return the shared HTTP client, creating it lazily on first use.

    A single AsyncClient reuses its connection pool across calls instead of
    opening a fresh connection per request — one Alexa interaction (get
    volume, set volume, speak, restore volume) is four calls to the same
    host. Per-call timeouts are still passed explicitly to each request.
    """
    global _client
    if _client is None:
        _client = httpx.AsyncClient()
    return _client


async def close_client() -> None:
    """Close the shared client and drop the reference.

    Call this from the FastAPI shutdown hook, and from tests that swap in a
    fake httpx module — otherwise the client created under one fake would
    leak into a later test/request.
    """
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def ha_call(service: str, entity_id: str, **data) -> dict:
    """Call a HA service.

    Args:
        service: "{domain}/{action}" e.g. "light/turn_on", "script/run"
        entity_id: e.g. "light.bar_overhead" or "media_player.lounge_echo_dot"
        **data: additional service params (brightness, rgb_color, etc.)

    Returns:
        JSON response from HA
    """
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    domain, action = service.split("/", 1)
    url = f"{HA_URL}/api/services/{domain}/{action}"

    payload = {"entity_id": entity_id, **data}
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        client = _get_client()
        resp = await client.post(url, json=payload, headers=headers, timeout=10.0)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.exception("HA service call failed: %s %s", service, entity_id)
        raise


async def alexa_speak(text: str, device: str = "office_2") -> dict:
    """Make an Alexa device speak text via Alexa Media Player notify service.

    Args:
        text: Text for Alexa to speak
        device: Device name (e.g. "office_2", "lounge_echo_dot")
    """
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    # Use notify service for Alexa Media Player
    notify_service = f"alexa_media_{device.lower()}"
    url = f"{HA_URL}/api/services/notify/{notify_service}"

    payload = {"message": text}
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        client = _get_client()
        resp = await client.post(url, json=payload, headers=headers, timeout=10.0)
        if resp.status_code >= 400:
            logger.error("Alexa notify error: %s %s", resp.status_code, resp.text)
        resp.raise_for_status()
        return resp.json() if resp.text else {"ok": True}
    except Exception as e:
        logger.error("Alexa notify failed: %s", e)
        raise


async def alexa_restore_volume(device: str = "office_2") -> dict:
    """Restore Alexa device volume to normal levels."""
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    # Convert device name to entity_id format (e.g. "office_2" -> "media_player.office_2")
    entity_id = f"media_player.{device.lower()}"
    url = f"{HA_URL}/api/services/alexa_media/restore_volume"

    payload = {"entity_id": entity_id}
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        client = _get_client()
        resp = await client.post(url, json=payload, headers=headers, timeout=10.0)
        if resp.status_code >= 400:
            logger.error("Volume restore error: %s %s", resp.status_code, resp.text)
        resp.raise_for_status()
        return resp.json() if resp.text else {"ok": True}
    except Exception as e:
        logger.error("Volume restore failed: %s", e)
        raise


async def alexa_set_volume(volume: int = 8, device: str = "office_2") -> dict:
    """Set Alexa device volume (0-15 scale).

    Args:
        volume: Volume level 0-15 (typical Alexa scale)
        device: Device name (e.g. "office_2")
    """
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    entity_id = f"media_player.{device.lower()}"
    url = f"{HA_URL}/api/services/media_player/volume_set"

    # Convert 0-15 to 0.0-1.0 scale
    volume_level = min(1.0, max(0.0, volume / 15.0))

    payload = {"entity_id": entity_id, "volume_level": volume_level}
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    try:
        client = _get_client()
        resp = await client.post(url, json=payload, headers=headers, timeout=10.0)
        if resp.status_code >= 400:
            logger.error("Volume set error: %s %s", resp.status_code, resp.text)
        resp.raise_for_status()
        return resp.json() if resp.text else {"ok": True}
    except Exception as e:
        logger.error("Volume set failed: %s", e)
        raise


async def alexa_get_volume(device: str = "office_2") -> float:
    """Get current volume level (0.0-1.0)."""
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    entity_id = f"media_player.{device.lower()}"
    url = f"{HA_URL}/api/states/{entity_id}"
    headers = {"Authorization": f"Bearer {HA_TOKEN}"}

    try:
        client = _get_client()
        resp = await client.get(url, headers=headers, timeout=5.0)
        resp.raise_for_status()
        state = resp.json()
        return state.get("attributes", {}).get("volume_level", 0.5)
    except Exception as e:
        logger.error("Failed to get volume: %s", e)
        raise


async def alexa_get_state(device: str = "media_player.lounge_echo_dot") -> dict:
    """Get the current state of an Alexa device."""
    if not HA_TOKEN:
        raise RuntimeError("HA_TOKEN not configured")

    url = f"{HA_URL}/api/states/{device}"
    headers = {"Authorization": f"Bearer {HA_TOKEN}"}

    try:
        client = _get_client()
        resp = await client.get(url, headers=headers, timeout=5.0)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.exception("Failed to get Alexa state")
        raise
