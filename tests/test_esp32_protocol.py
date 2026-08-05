"""Tests for the ESP32 TCP line protocol.

Regression tests for two real bugs that silently desynced responses from the
commands that caused them:

1. The firmware greets every accepted client with a banner line. Nothing
   consumed it, so the first command's read returned the BANNER and every reply
   after that was one behind. Invisible while all replies start with "OK:".
2. recv() was assumed to return exactly one reply. TCP preserves no message
   boundaries, so replies coalesce into one packet or split across two.

Together these made the chunked beak-timeline upload land only its first chunk.
"""

import asyncio
import socket

from nigel_api import esp32 as esp32_module
from nigel_api.esp32 import (
    _read_line,
    _read_response,
    _BANNER_PREFIX,
    _PersistentConnection,
)


class FakeSocket:
    """Hands out a scripted byte stream in caller-defined chunks."""

    def __init__(self, chunks):
        self._chunks = list(chunks)

    def recv(self, _n):
        if not self._chunks:
            return b""            # peer closed
        return self._chunks.pop(0)


class TestReadLine:
    def test_reads_one_line(self):
        s = FakeSocket([b"OK: pong\r\n"])
        assert _read_line(s, bytearray()) == "OK: pong"

    def test_line_split_across_packets(self):
        s = FakeSocket([b"OK: mot", b"or2 forward 200\n"])
        assert _read_line(s, bytearray()) == "OK: motor2 forward 200"

    def test_coalesced_replies_are_not_lost(self):
        # The firmware answers queued commands back-to-back; both replies can
        # arrive in a single packet. The second must survive in the buffer.
        buf = bytearray()
        s = FakeSocket([b"OK: first\nOK: second\n"])
        assert _read_line(s, buf) == "OK: first"
        assert _read_line(s, buf) == "OK: second"

    def test_buffer_retains_partial_next_line(self):
        buf = bytearray()
        s = FakeSocket([b"OK: one\nOK: tw", b"o\n"])
        assert _read_line(s, buf) == "OK: one"
        assert _read_line(s, buf) == "OK: two"

    def test_closed_connection_raises(self):
        import pytest
        s = FakeSocket([])
        with pytest.raises(ConnectionError):
            _read_line(s, bytearray())

    def test_strips_crlf(self):
        s = FakeSocket([b"OK: x\r\n"])
        assert _read_line(s, bytearray()) == "OK: x"


class TestReadResponse:
    def test_skips_the_connect_banner(self):
        # The exact bug: without skipping, this returns the banner and every
        # later reply is one behind.
        s = FakeSocket([b"OK: connected to Nigel ESP32\n", b"OK: beak cleared\n"])
        assert _read_response(s, bytearray()) == "OK: beak cleared"

    def test_banner_coalesced_with_the_real_reply(self):
        s = FakeSocket([b"OK: connected to Nigel ESP32\nOK: pong\n"])
        assert _read_response(s, bytearray()) == "OK: pong"

    def test_passes_through_when_no_banner(self):
        s = FakeSocket([b"OK: beak added=40 total=40\n"])
        assert _read_response(s, bytearray()) == "OK: beak added=40 total=40"

    def test_error_replies_pass_through(self):
        s = FakeSocket([b"ERR: unknown command\n"])
        assert _read_response(s, bytearray()) == "ERR: unknown command"

    def test_banner_prefix_matches_the_firmware_greeting(self):
        # If the firmware's greeting is ever reworded, this test should fail
        # rather than the skip silently breaking.
        assert "OK: connected to Nigel ESP32".startswith(_BANNER_PREFIX)

    def test_chunked_upload_sequence_stays_aligned(self):
        """End-to-end shape of the upload that used to lose its second chunk."""
        buf = bytearray()
        s = FakeSocket([
            # banner and the first reply arrive together, then chunk replies
            b"OK: connected to Nigel ESP32\nOK: beak cleared\n",
            b"OK: beak added=40 total=40\nOK: beak added=26 total=66\n",
            b"OK: beak playing events=66 lead_in=0ms\n",
        ])
        assert _read_response(s, buf) == "OK: beak cleared"
        assert _read_response(s, buf) == "OK: beak added=40 total=40"
        assert _read_response(s, buf) == "OK: beak added=26 total=66"
        assert _read_response(s, buf).startswith("OK: beak playing events=66")


class FakePersistentSocket:
    """Scripted byte stream plus the send/close surface send_cmd touches."""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.sent = []
        self.closed = False

    def sendall(self, data):
        if self.closed:
            raise OSError("socket is closed")
        self.sent.append(data)

    def recv(self, _n):
        if self.closed:
            raise OSError("socket is closed")
        if not self._chunks:
            raise socket.timeout("timed out")  # no reply arrived in time
        return self._chunks.pop(0)

    def close(self):
        self.closed = True


class TestPersistentConnectionPoisoning:
    """A timeout must poison the socket, not leave a late reply in flight.

    Before the fix, _PersistentConnection.send_cmd returned ``ERR: …`` on a
    socket timeout but KEPT the socket: the next send read the previous
    command's late reply, and every subsequent reply was off-by-one (which
    could misattribute ``DROPPED=`` overflow warnings).
    """

    def test_timeout_closes_and_discards_the_socket(self):
        conn = _PersistentConnection()
        stale = FakePersistentSocket([])          # no reply: recv times out
        conn._socket = stale
        resp = asyncio.run(conn.send_cmd("ping"))
        assert resp.startswith("ERR:")
        assert stale.closed
        assert conn._socket is None

    def test_socket_error_closes_and_discards_too(self):
        class BrokenSendSocket(FakePersistentSocket):
            def sendall(self, data):
                raise BrokenPipeError("pipe broke mid-send")

        conn = _PersistentConnection()
        broken = BrokenSendSocket([])
        conn._socket = broken
        resp = asyncio.run(conn.send_cmd("ping"))
        assert resp.startswith("ERR:")
        assert broken.closed
        assert conn._socket is None

    def test_next_command_reconnects_fresh_not_reading_the_stale_reply(
            self, monkeypatch):
        conn = _PersistentConnection()
        stale = FakePersistentSocket([])
        conn._socket = stale
        assert asyncio.run(conn.send_cmd("beak:play")).startswith("ERR:")

        # The late reply lands on the OLD socket after the timeout. Without
        # poisoning, the next send_cmd would read it as its own response.
        stale._chunks.append(b"OK: beak playing events=66 lead_in=0ms\n")

        fresh = FakePersistentSocket([
            b"OK: connected to Nigel ESP32\n",    # greeting on reconnect
            b"OK: pong\n",
        ])
        monkeypatch.setattr(esp32_module, "_connect_socket", lambda: fresh)

        assert asyncio.run(conn.send_cmd("ping")) == "OK: pong"
        assert conn._socket is fresh
        assert fresh.sent == [b"ping\n"]
        assert stale.sent == [b"beak:play\n"]     # nothing sent after poison

    def test_reconnect_failure_reports_err(self, monkeypatch):
        conn = _PersistentConnection()            # never opened / poisoned

        def _boom():
            raise ConnectionRefusedError("connection refused")

        monkeypatch.setattr(esp32_module, "_connect_socket", _boom)
        resp = asyncio.run(conn.send_cmd("ping"))
        assert resp.startswith("ERR: reconnect failed:")

    def test_open_sync_leaving_socket_none_reports_err_not_crash(
            self, monkeypatch):
        # Defensive path for the Pyright None-window: if _open_sync ever
        # returns without setting self._socket (it always does today, but
        # nothing statically guarantees it), send_cmd must report a clean
        # ERR instead of raising AttributeError on `None.sendall`. Assert
        # the EXACT message from the new `sock is None` guard: a generic
        # startswith("ERR:") would pass even on pre-fix code, where the
        # broad `except Exception` around sendall already turned the
        # resulting AttributeError into some other ERR: string — that
        # wouldn't discriminate the fix from its absence.
        conn = _PersistentConnection()
        monkeypatch.setattr(conn, "_open_sync", lambda: None)
        resp = asyncio.run(conn.send_cmd("ping"))
        assert resp == "ERR: reconnect failed: socket not open"


class TestPersistentConnectionClosed:
    """__aexit__ marks the connection closed; send_cmd must not reconnect."""

    async def _closed_conn(self):
        conn = _PersistentConnection()
        conn._socket = FakePersistentSocket([])
        await conn.__aexit__(None, None, None)
        return conn

    def test_send_cmd_after_close_returns_err_without_reconnecting(
            self, monkeypatch):
        called = {"n": 0}

        def _boom():
            called["n"] += 1
            raise AssertionError("must not reconnect after close")

        async def run():
            conn = await self._closed_conn()
            monkeypatch.setattr(esp32_module, "_connect_socket", _boom)
            resp = await conn.send_cmd("ping")
            assert resp == "ERR: connection closed"
            assert conn._socket is None
            assert called["n"] == 0

        asyncio.run(run())

    def test_aexit_closes_the_socket_and_sets_closed(self):
        async def run():
            conn = await self._closed_conn()
            assert conn._closed is True
            assert conn._socket is None

        asyncio.run(run())

    def test_sync_rechecks_closed_before_reopening(self, monkeypatch):
        # The exact race: send_cmd's own `if self._closed` check passes
        # (still open), the call is queued onto the executor, and THEN
        # __aexit__ runs — poisoning the socket (self._socket = None) and
        # setting _closed — before the queued _send_sync actually executes.
        # Without a second check inside _send_sync, it would see
        # self._socket is None and reconnect, opening a socket the
        # already-exited `async with` block can never close.
        conn = _PersistentConnection()
        conn._socket = None    # poisoned: as if a prior send_cmd failed
        conn._closed = True    # __aexit__ won the race before _send_sync ran

        called = {"n": 0}

        def _boom():
            called["n"] += 1
            raise AssertionError("must not reconnect once closed")

        monkeypatch.setattr(conn, "_open_sync", _boom)

        resp = conn._send_sync("ping")  # simulates the queued executor call
        assert resp == "ERR: connection closed"
        assert called["n"] == 0
        assert conn._socket is None
