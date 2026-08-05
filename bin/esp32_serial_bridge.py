#!/usr/bin/env python3
"""TCP↔USB-serial bridge for the Nigel ESP32 motor controller.

Owns the USB serial device and re-exposes the firmware's newline command
protocol on 127.0.0.1:5000, so every existing TCP client (nigel_api,
bodycheck, camtrace, daemons) works unchanged with
NIGEL_ESP32_HOST=127.0.0.1.

Design notes (see docs/superpowers/specs/2026-08-02-usb-serial-transport-
experiment-design.md):

- The device is opened ONCE, at startup. Opening a serial port asserts DTR,
  which resets the ESP32 — one reset when the bridge starts is expected and
  harmless; per-command opens would reboot the bird constantly. HUPCL is
  cleared so closing the bridge does not reset the board again.
- Commands are serialized: one in flight at a time. The response is the next
  serial line starting with "OK:" or "ERR:". Everything else on the wire
  (boot spew, "USB: <cmd>" echoes, debug prints) is logged and dropped —
  over serial, the firmware's log output shares the pipe with responses.
- Each new TCP client is greeted with the same banner the firmware sends
  ("OK: connected to Nigel ESP32"). nigel_api's persistent-connection path
  eats one line up front; without the banner it would stall CMD_TIMEOUT on
  every timing-critical session.

Stdlib only — no pyserial, so nothing to install on the Dell.

Usage:
    esp32_serial_bridge.py [--device /dev/ttyUSB0] [--port 5000]
"""

import argparse
import asyncio
import os
import sys
import termios
import time

BANNER = "OK: connected to Nigel ESP32"
CMD_TIMEOUT = 2.0   # matches nigel_api/esp32.py CMD_TIMEOUT
MAX_CLIENTS = 4     # matches firmware MAX_CLIENTS

# What this detects, precisely: the firmware ANSWERING our commands. Not
# "the fd produces bytes" — the firmware unconditionally echoes every USB
# command it receives ("USB: <cmd>", logged here as chatter) before
# processing it, so a wedged command handler (accepts input, echoes it,
# never replies) looks byte-alive forever while never actually answering.
# Only two things count as proof a command was answered: a reply that
# resolves the pending future, or a reply dropped via the stale-marker path
# (still a genuine answer, just late — see on_serial_line). Chatter,
# including command echoes, does NOT reset the counter.
#
# A dead serial fd can also fail in a mode where it never becomes readable
# and never EOFs (the 2026-08-03 dead-fd incident): every command then times
# out and the bridge serves "ERR: serial timeout" forever. It can also die
# on the write side only (os.write raising OSError), serving "ERR: serial
# write failed" forever instead — same underlying problem, different
# symptom, so it counts against the same limit.
#
# Accepted trade-off: a reply landing after its stale marker has expired
# (more than CMD_TIMEOUT past the original abandonment, i.e. more than
# 2×CMD_TIMEOUT total round-trip) is presumed LOST, not late, and does not
# reset the counter either — so a link with that much latency can still
# trip this check and get DTR-reset. That's fine: this is a local USB-
# serial link, not a WAN — replies are either ms-fast or the link is wedged,
# there is no legitimate multi-second-but-fine middle ground to protect.
#
# After this many CONSECUTIVE unanswered commands (timeouts and/or write
# errors) the link is presumed dead and the bridge exits so systemd
# (Restart=always) brings it back with a fresh open of the device.
MAX_CONSECUTIVE_TIMEOUTS = 5

# Opening the port resets the board (DTR), and a slow boot can take longer
# than the 2.5s settle + one 2.0s ping. A single-shot fatal ping would then
# loop forever: exit → systemd restart → port open resets the board again →
# identical timing. Retry a few times, spaced out, so a slow boot converges
# while a genuinely dead link still exits.
STARTUP_PING_ATTEMPTS = 3
STARTUP_PING_RETRY_DELAY = 1.0  # seconds between startup ping attempts
STARTUP_SETTLE = 2.5            # seconds for post-reset boot spew to finish


def log(msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def open_serial(device: str) -> int:
    """Open the serial device raw at 115200, HUPCL off, and return the fd."""
    fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    # cfmakeraw equivalent
    attrs[0] = 0                       # iflag
    attrs[1] = 0                       # oflag
    attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
    attrs[3] = 0                       # lflag
    attrs[2] &= ~termios.HUPCL         # don't drop DTR on close → no reset
    attrs[4] = termios.B115200         # ispeed
    attrs[5] = termios.B115200         # ospeed
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


class Bridge:
    def __init__(self, fd: int):
        self.fd = fd
        self.cmd_lock = asyncio.Lock()      # one command in flight at a time
        self.pending: asyncio.Future | None = None
        self.rx = bytearray()
        self.clients = 0
        # Bridge-internal command bookkeeping (the wire protocol carries no
        # sequence numbers — the firmware knows nothing of these):
        self.seq = 0                        # monotonically increasing cmd seq
        # (seq, expiry-deadline) markers for timed-out cmds whose reply may
        # still arrive LATE on the serial line:
        self.stale_seqs: list[tuple[int, float]] = []
        self.consecutive_timeouts = 0

    def on_serial_readable(self):
        try:
            chunk = os.read(self.fd, 4096)
        except BlockingIOError:
            return
        except OSError as exc:
            log(f"serial read failed: {exc} — exiting")
            sys.exit(1)
        if not chunk:
            log("serial device closed (unplugged?) — exiting")
            sys.exit(1)
        self.rx += chunk
        while b"\n" in self.rx:
            idx = self.rx.index(b"\n")
            line = bytes(self.rx[:idx]).decode(errors="replace").strip()
            del self.rx[: idx + 1]
            if line:
                self.on_serial_line(line)

    def _drop_expired_stale_markers(self):
        # A marker only makes sense for a reply that is LATE. If nothing has
        # shown up within CMD_TIMEOUT of the abandonment, the reply is
        # presumed LOST (unresponsive handler, garbled line, partial write)
        # and the marker must not swallow a later command's genuine reply —
        # one lost reply on a healthy link would otherwise cascade into every
        # subsequent command erroring until the consecutive-timeout self-check
        # restarts the bridge mid-playback.
        now = time.monotonic()
        while self.stale_seqs and now >= self.stale_seqs[0][1]:
            seq, _deadline = self.stale_seqs.pop(0)
            log(f"serial: stale marker for cmd #{seq} expired — "
                "reply presumed lost, not late")

    def on_serial_line(self, line: str):
        # NOTE: chatter — including the firmware's unconditional "USB: <cmd>"
        # echo of every command it receives — must NOT reset
        # consecutive_timeouts here. A wedged command handler echoes input
        # but never answers it, which would look identical to a healthy link
        # if mere bytes-on-the-wire counted as proof of life. Only a line
        # that is actually attributable to one of OUR commands — resolves
        # the pending future, or gets dropped via the stale-marker path — is
        # genuine proof a command was answered. See MAX_CONSECUTIVE_TIMEOUTS.
        is_response = line.startswith("OK:") or line.startswith("ERR:")
        if is_response:
            self._drop_expired_stale_markers()
        if is_response and self.stale_seqs:
            # A previous command timed out and its future was abandoned; the
            # serial line is FIFO, so this response belongs to that stale
            # command, not to whatever is pending now. Without this, a late
            # reply for command A resolves command B's future and every
            # subsequent reply is off-by-one.
            seq, _deadline = self.stale_seqs.pop(0)
            log(f"serial: dropped stale reply for timed-out cmd #{seq}: {line}")
            # Still a genuine (if late) answer to a real command — proof the
            # link answers what we send it, so it resets the counter same as
            # the happy path below.
            self.consecutive_timeouts = 0
            return
        if is_response and self.pending is not None and not self.pending.done():
            self.consecutive_timeouts = 0
            self.pending.set_result(line)
        else:
            # Firmware chatter (including command echoes), or a response
            # with nothing in flight (e.g. a WiFi TCP client's echo — don't
            # drive both transports at once). Deliberately does NOT reset
            # consecutive_timeouts: see the note at the top of this method.
            log(f"serial: {line}")

    def _note_link_failure(self, reason: str):
        """Bump the shared link-health counter; exit if the link is presumed dead.

        Read-side timeouts and write-side OSErrors feed the SAME counter: an
        fd that is dead behaves identically whether reads never come back or
        os.write() itself starts failing (EIO/EBADF etc) — either way no
        commands are getting through. It is reset to zero only when
        on_serial_line sees a line attributable to one of our commands (see
        its docstring note) — never by chatter alone, and never by a write
        succeeding on its own.
        """
        self.consecutive_timeouts += 1
        if self.consecutive_timeouts >= MAX_CONSECUTIVE_TIMEOUTS:
            log(f"{self.consecutive_timeouts} consecutive serial failures "
                f"({reason}) — serial link presumed dead, exiting so "
                "systemd restarts the bridge")
            sys.exit(1)

    async def send_cmd(self, cmd: str) -> str:
        async with self.cmd_lock:
            self.seq += 1
            seq = self.seq
            self.pending = asyncio.get_running_loop().create_future()
            try:
                os.write(self.fd, (cmd + "\n").encode())
                resp = await asyncio.wait_for(self.pending, CMD_TIMEOUT)
                return resp
            except asyncio.TimeoutError:
                # The reply may still arrive late; make sure it gets dropped
                # instead of resolving the NEXT command's future. The marker
                # is honored for one more CMD_TIMEOUT — beyond that the reply
                # is presumed lost and the marker expires (see
                # _drop_expired_stale_markers).
                self.stale_seqs.append((seq, time.monotonic() + CMD_TIMEOUT))
                self._note_link_failure("timeout")
                return "ERR: serial timeout"
            except OSError as exc:
                # The write itself failed — an fd dead only on the write
                # side would otherwise serve "ERR: serial write failed"
                # forever without ever tripping the health self-check. No
                # stale marker: nothing was transmitted, so no reply can
                # ever arrive late for this seq.
                self._note_link_failure("write failed")
                return f"ERR: serial write failed: {exc}"
            finally:
                self.pending = None

    async def handle_client(self, reader: asyncio.StreamReader,
                            writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        if self.clients >= MAX_CLIENTS:
            log(f"client {peer}: rejected, {MAX_CLIENTS} already connected")
            writer.close()
            return
        self.clients += 1
        try:
            writer.write((BANNER + "\n").encode())
            await writer.drain()
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                cmd = raw.decode(errors="replace").strip()
                if not cmd:
                    continue
                resp = await self.send_cmd(cmd)
                writer.write((resp + "\n").encode())
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self.clients -= 1
            writer.close()


async def startup_link_check(bridge: Bridge):
    """Ping the firmware, retrying briefly; exit if the link never answers.

    A slow boot (the DTR reset on port open can leave the board >4.5s from
    its command loop) must converge on a retry rather than exit — a fatal
    single-shot ping would restart-loop forever, because every systemd
    restart re-opens the port and resets the board again with identical
    timing. A genuinely dead link still exhausts the retries and exits, so
    systemd (Restart=always, with backoff) retries with a fresh open of the
    device instead of the bridge serving timeouts forever from a wrong or
    dead device.
    """
    for attempt in range(1, STARTUP_PING_ATTEMPTS + 1):
        if attempt > 1:
            await asyncio.sleep(STARTUP_PING_RETRY_DELAY)
            # A ping the still-booting board never processed leaves a stale
            # marker armed, and its window (CMD_TIMEOUT) outlives the retry
            # delay — the marker would swallow this attempt's pong. This
            # clear is safe ONLY because the TCP server is not accepting yet
            # (main creates it with start_serving=False and starts it after
            # this check passes), so every marker here is from our own ping
            # attempts — no client marker can exist to be wiped.
            bridge.stale_seqs.clear()
        resp = await bridge.send_cmd("ping")
        if resp == "OK: pong":
            log(f"link check: pong received (attempt {attempt}), "
                "firmware is talking")
            return
        log(f"link check attempt {attempt}/{STARTUP_PING_ATTEMPTS} "
            f"failed: {resp!r}")
    log("link check FAILED — is this the right device? "
        "exiting so systemd restarts the bridge")
    sys.exit(1)


async def main():
    ap = argparse.ArgumentParser(
        description="TCP↔USB-serial bridge for the Nigel ESP32")
    ap.add_argument("--device", default="/dev/ttyUSB0")
    ap.add_argument("--port", type=int, default=5000)
    args = ap.parse_args()

    fd = open_serial(args.device)
    bridge = Bridge(fd)
    loop = asyncio.get_running_loop()
    loop.add_reader(fd, bridge.on_serial_readable)

    # start_serving=False: asyncio.start_server begins accepting connections
    # IMMEDIATELY on return otherwise (not at serve_forever), which would let
    # clients send commands during the settle + link-check window below. A
    # client command timing out there would arm a legitimate stale marker
    # that the link check's between-retry clear would wipe, misdelivering the
    # client's late reply to the next pending command. Clients get
    # connection-refused until the link is verified — which also matches the
    # deploy ordering intent (Before= only orders unit start, not readiness).
    server = await asyncio.start_server(
        bridge.handle_client, "127.0.0.1", args.port, start_serving=False)
    log(f"serial open: {args.device}; verifying link before serving")

    # The board resets when the port is first opened after plug-in; give its
    # boot spew a moment, then confirm the link before accepting traffic
    # matters. A failed ping here is fatal-with-message, not silent.
    await asyncio.sleep(STARTUP_SETTLE)
    await startup_link_check(bridge)

    async with server:
        await server.start_serving()
        log(f"bridge up: {args.device} ←→ 127.0.0.1:{args.port}")
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
