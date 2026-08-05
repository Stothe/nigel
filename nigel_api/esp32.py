"""Per-command TCP connection to the ESP32 motor controller.

Every send_cmd() opens a fresh socket, sends the command, reads the
response, and closes.  No persistent connection — this prevents the
one-client ESP32 firmware from being monopolized by the API, leaving
it free for nigel_beak_blink.py, idle/annoying daemons, and other
scripts that also need motor access.
"""

import asyncio
import logging
import os
import socket

logger = logging.getLogger(__name__)

# Configurable via env vars for the Mac dev workflow.
#
# Board map (keep in sync with AGENTS.md "Boards"):
#   esp-1.local — production bird, driven by the Dell
#   esp-2.local — bench/lab board
#
# The boards swapped roles on 2026-08-01: the bench bird was promoted to
# production and kept its hostname, so esp-1 is now the live bird. The
# hostnames follow the boards, not the roles — do not assume the higher
# number is production.
#
# bin/nigel-api-dev and deploy/nigel-api.service both set NIGEL_ESP32_HOST
# explicitly, so this default is only reached by an ad-hoc import. Point it at
# the BENCH board on purpose: if the default is ever hit by mistake, a bench
# board that is switched off simply fails to resolve, which is a far better
# outcome than stray motor commands reaching the live production bird.
ESP32_HOST = os.environ.get("NIGEL_ESP32_HOST", "esp-2.local")
ESP32_PORT = int(os.environ.get("NIGEL_ESP32_PORT", "5000"))
CMD_TIMEOUT = 2.0  # seconds per command


# The firmware greets every accepted client with this line. Nothing used to
# consume it, so the first command's recv() returned the BANNER and every
# reply after that was one behind — invisible while all replies start with
# "OK:", but it silently desynced multi-command sequences.
_BANNER_PREFIX = "OK: connected"


def _read_line(sock, buf: bytearray) -> str:
    """Read one newline-terminated line, buffering anything read past it.

    TCP does not preserve message boundaries. The firmware answers queued
    commands back-to-back, so several replies can land in a single packet (and
    one reply can be split across packets). A bare ``recv()`` per command
    therefore drifts out of step; buffering to newlines keeps replies aligned
    with the commands that caused them.
    """
    while b"\n" not in buf:
        chunk = sock.recv(1024)
        if not chunk:
            raise ConnectionError("ESP32 closed the connection")
        buf += chunk
    idx = buf.index(b"\n")
    line = bytes(buf[:idx]).decode(errors="replace").strip()
    del buf[: idx + 1]
    return line


def _connect_socket() -> socket.socket:
    """Open a fresh TCP socket to the board with the command timeout set."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(CMD_TIMEOUT)
    s.connect((ESP32_HOST, ESP32_PORT))
    return s


def _read_response(sock, buf: bytearray) -> str:
    """Read one command response, skipping the connect banner if it shows up."""
    line = ""
    for _ in range(3):
        line = _read_line(sock, buf)
        if line and not line.startswith(_BANNER_PREFIX):
            return line
    return line


class ESP32Connection:
    """Sends motor commands to the ESP32.

    Defaults to per-command TCP connections (open, send, close) so other
    scripts (nigel_beak_blink.py, daemons) can also access the ESP32.

    For timing-critical sequences (beak envelope sync), use the
    persistent-connection API::

        async with esp32.persistent() as conn:
            await conn.send_cmd("motor2:forward:150")
            # ... many commands over one TCP socket

    This eliminates per-command TCP handshake jitter (~2-50ms each).
    """

    def __init__(self):
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def host(self) -> str:
        """The board this connection targets — surfaced in /nigel/status.

        Both boards answer identically, so "connected" alone never tells you
        WHICH one you are driving. The dashboard shows this so a bench session
        pointed at the production bird is visible at a glance.
        """
        return ESP32_HOST

    @property
    def port(self) -> int:
        return ESP32_PORT

    async def connect(self):
        """Legacy entry-point for startup.  Just verifies reachability."""
        await self.send_cmd("ping")

    async def close(self):
        """Legacy entry-point for shutdown.  Nothing to tear down."""
        pass

    async def _raw_send(self, cmd: str) -> str:
        """Open a fresh TCP socket, send *cmd*, read response, close.

        Returns the ESP32 response string (``OK: …`` or ``ERR: …``).
        """
        loop = asyncio.get_event_loop()

        def _sync():
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(CMD_TIMEOUT)
            buf = bytearray()
            try:
                s.connect((ESP32_HOST, ESP32_PORT))
                s.sendall((cmd + "\n").encode())
                return _read_response(s, buf)
            finally:
                try:
                    s.close()
                except OSError:
                    pass

        return await loop.run_in_executor(None, _sync)

    async def send_cmd(self, cmd: str) -> str:
        """Send a motor command and return the response.

        Args:
            cmd: e.g. ``"motor1:forward:150"``, ``"ping"``, ``"status"``.

        Returns:
            Response string starting with ``OK:`` or ``ERR:``.
        """
        try:
            resp = await self._raw_send(cmd)
            self._connected = resp.startswith("OK:")
            if not self._connected:
                logger.warning("ESP32 cmd '%s' failed: %s", cmd, resp)
            return resp
        except Exception as exc:
            self._connected = False
            logger.error("ESP32 cmd '%s' failed: %s", cmd, exc)
            return f"ERR: {exc}"

    async def stop_all(self):
        """Emergency stop — both motors."""
        await self.send_cmd("motor1:stop:0")
        await self.send_cmd("motor2:stop:0")

    # ── Persistent connection (timing-critical sequences) ──

    def persistent(self):
        """Return a context manager for a persistent TCP connection.

        Usage::

            async with esp32.persistent() as conn:
                await conn.send_cmd("motor2:forward:150")
                # ... many commands over one socket

        The socket is kept open for the duration of the ``with`` block,
        eliminating per-command TCP handshake jitter.
        """
        return _PersistentConnection()


class _PersistentConnection:
    """A single TCP socket held open for the life of a context block.

    Use via ``esp32.persistent()`` — not directly.
    """

    def __init__(self):
        self._socket = None
        self._buf = bytearray()
        # Set once by __aexit__. A closed connection must not silently
        # reconnect on the next send_cmd — that would open a fresh socket
        # nothing will ever close (the `async with` block that owned it has
        # already exited), leaking one fd per stray call.
        self._closed = False

    def _open_sync(self):
        """Connect and eat the greeting banner (blocking — run in executor)."""
        self._socket = _connect_socket()
        self._buf = bytearray()
        # Consume the connect banner up front so it can't be mistaken for the
        # first command's response. Tolerate its absence.
        try:
            _read_line(self._socket, self._buf)
        except Exception:
            pass

    def _discard_socket(self):
        """Close and forget the socket so the next command reconnects fresh."""
        s, self._socket = self._socket, None
        self._buf = bytearray()
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    async def __aenter__(self):
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._open_sync)
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        loop = asyncio.get_event_loop()
        s = self._socket
        self._socket = None
        if s is not None:
            await loop.run_in_executor(None, s.close)

    def _send_sync(self, cmd: str) -> str:
        """Blocking send/receive body of send_cmd — runs on the executor thread.

        Re-checks self._closed here, not just in the async send_cmd wrapper
        below: __aexit__ can flip _closed and tear the socket down AFTER
        send_cmd's own check passed but BEFORE this function actually runs
        (it's queued onto a thread pool — e.g. a barge-in cancels the caller
        and closes the connection while this call was already in flight to
        the executor). A poisoned connection (self._socket already None)
        would otherwise reconnect here and open a socket that nothing will
        ever close, since the owning ``async with`` block has already
        exited.
        """
        if self._closed:
            return "ERR: connection closed"
        if self._socket is None:
            try:
                self._open_sync()
            except Exception as exc:
                return f"ERR: reconnect failed: {exc}"
        # Bind to a local: self._socket is Optional, and nothing here
        # re-narrows it across the _open_sync() call above, so using
        # self._socket directly for sendall/read leaves a None-window a
        # type checker (and a future refactor) could walk right into.
        sock = self._socket
        if sock is None:
            return "ERR: reconnect failed: socket not open"
        try:
            sock.sendall((cmd + "\n").encode())
            return _read_response(sock, self._buf)
        except Exception as exc:
            self._discard_socket()
            return f"ERR: {exc}"

    async def send_cmd(self, cmd: str) -> str:
        """Send a command over the persistent socket.

        A timeout or socket error POISONS the socket: the late reply left in
        flight would otherwise be read as the NEXT command's response, leaving
        every subsequent reply off-by-one (which can misattribute e.g.
        ``DROPPED=`` overflow warnings). So on any failure the socket is
        closed and discarded, and the next send_cmd reconnects fresh.

        After __aexit__ has run, the connection is closed for good: silently
        reconnecting here would open a socket the (already-exited) ``async
        with`` block can never close, leaking one fd per stray call. This
        check is also repeated inside _send_sync (see its docstring) to
        close the race where __aexit__ runs after this check but before
        _send_sync actually executes on the executor.
        """
        if self._closed:
            return "ERR: connection closed"
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._send_sync, cmd)
