"""Tests for the TCP↔USB-serial bridge (bin/esp32_serial_bridge.py).

The bridge is the production motor transport on the Dell (esp32-bridge.service,
Restart=always — so sys.exit(1) is the correct escalation path). These tests
cover the three hardening behaviors added after the audit:

1. Startup link check is fatal: a failed "ping" exits instead of serving a
   dead link forever.
2. Runtime health self-check: after MAX_CONSECUTIVE_TIMEOUTS consecutive
   serial timeouts the bridge exits (the 2026-08-03 dead-fd incident, where
   the fd never became readable and never EOF'd). Any successful reply resets
   the counter.
3. Reply correlation: a late reply for a timed-out command A must be dropped,
   not delivered as the reply to the next command B (off-by-one poisoning).

No hardware and no network: the "serial device" is a pipe or an AF_UNIX
socketpair, and replies are injected by calling the bridge's own line/reader
callbacks directly.
"""

import asyncio
import importlib.util
import os
import socket
import sys

import pytest

_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_spec = importlib.util.spec_from_file_location(
    "esp32_serial_bridge",
    os.path.join(_repo_root, "bin", "esp32_serial_bridge.py"),
)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


async def _wait_pending(bridge):
    """Yield until send_cmd has posted its pending future (deterministic)."""
    for _ in range(50):
        if bridge.pending is not None:
            return
        await asyncio.sleep(0)
    raise AssertionError("send_cmd never posted a pending future")


@pytest.fixture
def bridge():
    """A Bridge whose 'serial fd' is a pipe write end (commands go nowhere)."""
    rfd, wfd = os.pipe()
    br = mod.Bridge(wfd)
    yield br
    os.close(rfd)
    os.close(wfd)


@pytest.fixture
def wired_bridge():
    """A Bridge wired to one end of an AF_UNIX socketpair.

    The test holds the other end as the fake device: it can read the commands
    the bridge writes and send back bytes for on_serial_readable to parse.
    """
    a, b = socket.socketpair()
    br = mod.Bridge(a.fileno())
    yield br, b
    a.close()
    try:
        b.close()
    except OSError:
        pass


# ── 1a: startup link check is fatal, but retries first (slow boot) ──


async def _wait_new_pending(bridge, previous):
    """Yield until a NEW pending future (not *previous*) is posted."""
    for _ in range(2000):
        if bridge.pending is not None and bridge.pending is not previous:
            return bridge.pending
        await asyncio.sleep(0.001)
    raise AssertionError("no new pending future appeared")


class TestStartupLinkCheck:
    def test_pong_on_first_attempt_passes(self, bridge):
        async def run():
            task = asyncio.create_task(mod.startup_link_check(bridge))
            await _wait_pending(bridge)
            bridge.on_serial_line("OK: pong")
            await task  # must not raise

        asyncio.run(run())

    def test_slow_boot_converges_on_retry(self, bridge, monkeypatch):
        # The board is still booting during attempt 1 (ping lost, timeout);
        # by attempt 2 it answers. This must NOT exit — a single-shot fatal
        # ping would restart-loop forever on a slow boot.
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)
        monkeypatch.setattr(mod, "STARTUP_PING_RETRY_DELAY", 0.01)

        async def run():
            task = asyncio.create_task(mod.startup_link_check(bridge))
            first = await _wait_new_pending(bridge, None)
            # say nothing: attempt 1 times out, then attempt 2 is sent
            second = await _wait_new_pending(bridge, first)
            assert second is not None
            # attempt 1's stale marker must not swallow this pong
            bridge.on_serial_line("OK: pong")
            await task  # must not raise

        asyncio.run(run())

    def test_all_pings_timing_out_exits_1(self, bridge, monkeypatch):
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.01)
        monkeypatch.setattr(mod, "STARTUP_PING_RETRY_DELAY", 0.01)
        with pytest.raises(SystemExit) as excinfo:
            asyncio.run(mod.startup_link_check(bridge))
        assert excinfo.value.code == 1

    def test_wrong_reply_every_attempt_exits_1(self, bridge, monkeypatch):
        monkeypatch.setattr(mod, "STARTUP_PING_RETRY_DELAY", 0.01)

        async def run():
            task = asyncio.create_task(mod.startup_link_check(bridge))
            previous = None
            for _ in range(mod.STARTUP_PING_ATTEMPTS):
                previous = await _wait_new_pending(bridge, previous)
                bridge.on_serial_line("ERR: unknown command")
            await task

        with pytest.raises(SystemExit) as excinfo:
            asyncio.run(run())
        assert excinfo.value.code == 1


# ── 1b: consecutive-timeout health self-check ──


class TestConsecutiveTimeouts:
    def test_exits_after_max_consecutive_timeouts(self, bridge, monkeypatch):
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.01)

        async def run():
            for _ in range(mod.MAX_CONSECUTIVE_TIMEOUTS - 1):
                assert await bridge.send_cmd("ping") == "ERR: serial timeout"
            # the Nth consecutive timeout is fatal
            await bridge.send_cmd("ping")

        with pytest.raises(SystemExit) as excinfo:
            asyncio.run(run())
        assert excinfo.value.code == 1

    def test_successful_reply_resets_the_counter(self, bridge, monkeypatch):
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)

        async def run():
            n = mod.MAX_CONSECUTIVE_TIMEOUTS
            for _ in range(n - 1):
                assert await bridge.send_cmd("x") == "ERR: serial timeout"
            assert bridge.consecutive_timeouts == n - 1

            # Let every stale marker's window lapse, then a live exchange:
            # the expired markers are pruned and the real reply resolves the
            # command, resetting the counter.
            await asyncio.sleep(0.12)
            task = asyncio.create_task(bridge.send_cmd("ping"))
            await _wait_pending(bridge)
            bridge.on_serial_line("OK: pong")
            assert await task == "OK: pong"
            assert bridge.consecutive_timeouts == 0
            assert bridge.stale_seqs == []

            # After the reset, n-1 more timeouts still do NOT exit.
            for _ in range(n - 1):
                assert await bridge.send_cmd("x") == "ERR: serial timeout"

        asyncio.run(run())

    def test_interleaved_timeouts_and_late_replies_never_exit(
            self, bridge, monkeypatch):
        # A slow-but-alive link: every command times out (its reply lands
        # 2-4s late), but the late reply — a genuine OK:/ERR: response,
        # attributable to the command that caused it via the stale-marker
        # path — always shows up before its marker expires. That is real
        # proof the link answers what we send it, and must reset the
        # counter each time, or an alive-but-slow link would eventually hit
        # MAX_CONSECUTIVE_TIMEOUTS and wrongly DTR-reset the board
        # mid-playback. Contrast with
        # test_wedged_handler_that_only_echoes_still_exits, where lines
        # arrive but never answer anything and the counter must NOT reset.
        # A truly dead fd, which produces no lines at all, is covered
        # separately by test_exits_after_max_consecutive_timeouts.
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)

        async def run():
            n = mod.MAX_CONSECUTIVE_TIMEOUTS
            for i in range(3 * n):
                assert await bridge.send_cmd(f"cmd{i}") == "ERR: serial timeout"
                assert len(bridge.stale_seqs) == 1
                bridge.on_serial_line(f"OK: late reply {i}")
                assert bridge.consecutive_timeouts == 0
                assert bridge.stale_seqs == []

        asyncio.run(run())  # must not raise SystemExit

    def test_wedged_handler_that_only_echoes_still_exits(
            self, bridge, monkeypatch):
        # The firmware echoes every command it receives ("USB: <cmd>")
        # unconditionally, before its command handler processes it — so a
        # wedged handler that accepts input but never replies still looks
        # byte-alive forever. Echo chatter is not a response and must NOT
        # reset the counter, or this exact wedged-but-echoing failure mode
        # (reproduced by review: 200 consecutive timeouts, counter stuck at
        # 0) would defeat the self-check entirely.
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.01)

        async def run():
            n = mod.MAX_CONSECUTIVE_TIMEOUTS
            for i in range(n - 1):
                task = asyncio.create_task(bridge.send_cmd(f"cmd{i}"))
                await _wait_pending(bridge)
                bridge.on_serial_line(f"USB: cmd{i}")  # echo only, no reply
                assert await task == "ERR: serial timeout"
            assert bridge.consecutive_timeouts == n - 1

            # The Nth consecutive timeout is fatal — the echoes along the
            # way never reset it.
            task = asyncio.create_task(bridge.send_cmd(f"cmd{n}"))
            await _wait_pending(bridge)
            bridge.on_serial_line(f"USB: cmd{n}")
            await task

        with pytest.raises(SystemExit) as excinfo:
            asyncio.run(run())
        assert excinfo.value.code == 1


# ── 1d: write-path failures count against the same health self-check ──


class TestWriteFailureCounting:
    def test_n_consecutive_write_failures_exits_1(self):
        # os.write on a closed fd raises OSError (EBADF) synchronously,
        # before any reply could ever be pending — exercising send_cmd's
        # `except OSError` branch, not the timeout branch.
        rfd, wfd = os.pipe()
        os.close(wfd)
        br = mod.Bridge(wfd)
        try:
            async def run():
                n = mod.MAX_CONSECUTIVE_TIMEOUTS
                for _ in range(n - 1):
                    resp = await br.send_cmd("ping")
                    assert resp.startswith("ERR: serial write failed")
                # the Nth consecutive write failure is fatal
                await br.send_cmd("ping")

            with pytest.raises(SystemExit) as excinfo:
                asyncio.run(run())
            assert excinfo.value.code == 1
        finally:
            os.close(rfd)

    def test_write_failures_and_timeouts_share_one_counter(
            self, wired_bridge, monkeypatch):
        # A write failure counts toward the SAME budget as a read-side
        # timeout: an fd dead only on the write side must not get its own
        # private allowance separate from timeouts. Mix both failure modes
        # against one bridge to prove they draw down the same counter.
        bridge, dev = wired_bridge
        monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.01)
        real_write = os.write
        fail_budget = {"n": 0}

        def flaky_write(fd, data):
            if fail_budget["n"] > 0:
                fail_budget["n"] -= 1
                raise OSError("simulated write failure")
            return real_write(fd, data)

        monkeypatch.setattr(mod.os, "write", flaky_write)

        async def run():
            n = mod.MAX_CONSECUTIVE_TIMEOUTS
            half = n // 2
            fail_budget["n"] = half
            for _ in range(half):
                resp = await bridge.send_cmd("ping")
                assert resp.startswith("ERR: serial write failed")
            assert bridge.consecutive_timeouts == half

            # Remaining budget exhausted by genuine read-side timeouts (the
            # write now succeeds, but the "device" never replies).
            for _ in range(n - half - 1):
                assert await bridge.send_cmd("ping") == "ERR: serial timeout"
            await bridge.send_cmd("ping")  # the Nth failure overall, fatal

        with pytest.raises(SystemExit) as excinfo:
            asyncio.run(run())
        assert excinfo.value.code == 1

    def test_write_failure_then_live_reply_resets_the_counter(
            self, wired_bridge, monkeypatch):
        bridge, dev = wired_bridge
        real_write = os.write
        fail_budget = {"n": 0}

        def flaky_write(fd, data):
            if fail_budget["n"] > 0:
                fail_budget["n"] -= 1
                raise OSError("simulated write failure")
            return real_write(fd, data)

        monkeypatch.setattr(mod.os, "write", flaky_write)

        async def run():
            n = mod.MAX_CONSECUTIVE_TIMEOUTS
            fail_budget["n"] = n - 1
            for _ in range(n - 1):
                resp = await bridge.send_cmd("ping")
                assert resp.startswith("ERR: serial write failed")
            assert bridge.consecutive_timeouts == n - 1

            # A write now succeeds and a real reply comes back: resets to 0.
            task = asyncio.create_task(bridge.send_cmd("ping"))
            await _wait_pending(bridge)
            bridge.on_serial_line("OK: pong")
            assert await task == "OK: pong"
            assert bridge.consecutive_timeouts == 0

            # After the reset, n-1 more write failures still do NOT exit.
            fail_budget["n"] = n - 1
            for _ in range(n - 1):
                resp = await bridge.send_cmd("ping")
                assert resp.startswith("ERR: serial write failed")

        asyncio.run(run())


# ── 1c: late replies for timed-out commands are dropped ──


class TestReplyCorrelation:
    def test_late_reply_does_not_resolve_the_next_command(
            self, bridge, monkeypatch):
        async def run():
            monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)
            assert await bridge.send_cmd("status") == "ERR: serial timeout"
            assert len(bridge.stale_seqs) == 1

            monkeypatch.setattr(mod, "CMD_TIMEOUT", 2.0)
            task = asyncio.create_task(bridge.send_cmd("ping"))
            await _wait_pending(bridge)
            # The late reply to "status" finally shows up, then the real one.
            bridge.on_serial_line("OK: status motor1=0 motor2=0")
            bridge.on_serial_line("OK: pong")
            assert await task == "OK: pong"
            assert bridge.stale_seqs == []

        asyncio.run(run())

    def test_chatter_does_not_consume_a_stale_slot(self, bridge, monkeypatch):
        async def run():
            monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)
            assert await bridge.send_cmd("ping") == "ERR: serial timeout"
            assert len(bridge.stale_seqs) == 1
            # Firmware chatter is not a response: the stale marker must
            # survive it and still swallow the actual late response.
            bridge.on_serial_line("USB: ping")
            assert len(bridge.stale_seqs) == 1
            bridge.on_serial_line("OK: pong")
            assert bridge.stale_seqs == []

        asyncio.run(run())

    def test_seq_increments_per_command(self, bridge, monkeypatch):
        async def run():
            monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)
            await bridge.send_cmd("a")
            await bridge.send_cmd("b")
            assert [seq for seq, _deadline in bridge.stale_seqs] == [1, 2]

        asyncio.run(run())

    def test_expired_marker_does_not_swallow_a_live_reply(
            self, bridge, monkeypatch):
        # If command A's reply is truly LOST (not late), its marker must not
        # swallow command B's genuine reply — one lost reply on a healthy
        # link must not cascade into a multi-command outage + restart.
        async def run():
            monkeypatch.setattr(mod, "CMD_TIMEOUT", 0.05)
            assert await bridge.send_cmd("status") == "ERR: serial timeout"
            assert len(bridge.stale_seqs) == 1
            # Nothing arrives within CMD_TIMEOUT of the abandonment: the
            # reply is presumed lost and the marker expires.
            await asyncio.sleep(0.08)

            monkeypatch.setattr(mod, "CMD_TIMEOUT", 2.0)
            task = asyncio.create_task(bridge.send_cmd("ping"))
            await _wait_pending(bridge)
            bridge.on_serial_line("OK: pong")  # live reply, marker expired
            assert await task == "OK: pong"
            assert bridge.stale_seqs == []

        asyncio.run(run())


# ── end-to-end over a socketpair: reader parsing + reply delivery ──


class TestSerialReader:
    def test_command_reaches_device_and_split_reply_resolves(
            self, wired_bridge):
        bridge, dev = wired_bridge

        async def run():
            task = asyncio.create_task(bridge.send_cmd("ping"))
            await _wait_pending(bridge)
            # The command was written to the "serial device".
            assert os.read(dev.fileno(), 64) == b"ping\n"
            # Chatter plus a response split across two chunks.
            dev.sendall(b"USB: ping\nOK: po")
            bridge.on_serial_readable()
            assert not task.done()
            dev.sendall(b"ng\n")
            bridge.on_serial_readable()
            assert await task == "OK: pong"

        asyncio.run(run())

    def test_serial_eof_exits_1(self, wired_bridge):
        bridge, dev = wired_bridge
        dev.close()  # device unplugged: os.read returns b""
        with pytest.raises(SystemExit) as excinfo:
            bridge.on_serial_readable()
        assert excinfo.value.code == 1


# ── main() wiring: no client can connect before the link check passes ──


class TestMainWiring:
    def test_serving_starts_only_after_link_check_passes(self, monkeypatch):
        # asyncio.start_server begins accepting IMMEDIATELY on return (not
        # at serve_forever), so main must create it with start_serving=False:
        # otherwise a client command timing out during the settle + retry
        # window arms a legitimate stale marker that the link check's
        # between-retry clear would wipe — reintroducing reply-correlation
        # corruption, scoped to the startup window.
        a, dev = socket.socketpair()
        a.setblocking(False)
        captured = {}
        real_start_server = asyncio.start_server

        async def capturing_start_server(*args, **kwargs):
            captured["start_serving"] = kwargs.get("start_serving", True)
            server = await real_start_server(*args, **kwargs)
            captured["server"] = server
            return server

        monkeypatch.setattr(mod, "open_serial", lambda device: a.fileno())
        monkeypatch.setattr(mod, "STARTUP_SETTLE", 0.01)
        monkeypatch.setattr(mod, "STARTUP_PING_RETRY_DELAY", 0.01)
        monkeypatch.setattr(asyncio, "start_server", capturing_start_server)
        monkeypatch.setattr(
            sys, "argv", ["esp32_serial_bridge.py", "--port", "0"])

        async def run():
            task = asyncio.create_task(mod.main())
            for _ in range(2000):
                if "server" in captured or task.done():
                    break
                await asyncio.sleep(0.001)
            if task.done():
                task.result()  # surface any startup exception
            server = captured["server"]
            port = server.sockets[0].getsockname()[1]

            # During settle + link check: created deferred, not accepting.
            # (A connect attempt is either refused outright or left hanging
            # in SYN — macOS does the latter for a bound-but-not-listening
            # socket — so "no connection within the window" is the check.)
            assert captured["start_serving"] is False
            assert not server.is_serving()
            with pytest.raises((ConnectionRefusedError, asyncio.TimeoutError)):
                await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port), 0.25)

            # The "device" answers the startup ping; serving may begin.
            # (Non-blocking poll: a blocking read here would stall the loop
            # main needs to finish its settle sleep and write the ping.)
            dev.setblocking(False)
            data = b""
            for _ in range(2000):
                try:
                    data = os.read(dev.fileno(), 64)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.001)
            assert data == b"ping\n"
            dev.sendall(b"OK: pong\n")
            for _ in range(2000):
                if server.is_serving():
                    break
                await asyncio.sleep(0.001)
            assert server.is_serving()

            # And a real client now gets the greeting banner.
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            banner = await asyncio.wait_for(reader.readline(), 1.0)
            assert banner.decode().strip() == mod.BANNER
            writer.close()

            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        try:
            asyncio.run(run())
        finally:
            a.close()
            dev.close()
