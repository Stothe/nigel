# ESP32 AsyncTCP + WiFi Optimization Plan

> **⚠️ LARGELY SUPERSEDED (2026-07-26).** Both problems that motivated this plan
> have since been solved another way, so don't implement it on these grounds:
>
> - **Command latency no longer affects beak sync.** The beak schedule is
>   uploaded to the ESP32 up front and run off the firmware's own clock, so
>   round-trip time can't accumulate into drift. See `docs/BEAK_SYNC.md`.
> - **Concurrent clients already work.** Verified on esp-2 by holding one
>   connection open and successfully issuing `motor1:forward:150` on a second —
>   which is exactly what lets body gestures run during beak playback.
>
> Still potentially useful if WiFi packet loss becomes a problem in its own
> right. Kept for the measurements and the `WiFi.setSleep()` findings.

## Goal

Replace the single-client `WiFiServer` with `AsyncTCP` for concurrent motor control
streams, and apply WiFi reliability tweaks to eliminate the 193-545ms latency and 43%
packet loss observed over the local Kapu! network.

## Current Architecture (single-client TCP, high latency)

```
Python API
  ├─ beak sync ──► TCP socket (persistent) ──┐
  └─ body anim ──► wait for Lock ─────────────┤ (serialized)
                                               │
                                    ESP32 WiFiServer
                                    (while(client.connected()))
                                    One client at a time. No yield().
                                    WiFi power-save ON default.
                                    FreeRTOS tasks starved → crashes.
```

**Problems:**
- `WiFi.setSleep()` default: 193-545ms RTT over local WiFi
- `while(client.connected())` blocks all other TCP clients
- No `delay()` or `yield()` → WiFi stack corruption → ESP32 reboots
- 43% packet loss due to marginal RSSI (-65 to -69 dBm)
- Beak sync holds the single TCP pipe → body animation queued

## Target Architecture (AsyncTCP multi-stream, optimized WiFi)

```
Python API (no asyncio.Lock needed)
  ├─ Task A (beak sync) ──► TCP socket #1 ──┐
  ├─ Task B (body anim) ──► TCP socket #2 ──┤  (concurrent)
  └─ Task C (squawk)   ──► TCP socket #3 ──┤
                                               │
                                    ESP32 AsyncTCP
                                    (event-driven callbacks)
                                    Multiple clients, all active.
                                    WiFi setSleep(false), TxPower boost,
                                    STA-only mode, channel lock.
```

**Improvements:**
- `WiFi.setSleep(false)` → 2-8ms RTT
- Tx power 19.5dBm → +3-5 dBm in each direction
- STA-only + 20MHz bandwidth → fewer CPU interrupts
- AsyncTCP callbacks → concurrent beak + body + squawk
- `delay(10)` in loop → FreeRTOS scheduler healthy → no crashes

## Why AsyncTCP Doesn't Break Beak Drift

Beak drift is caused by per-command TCP handshake jitter (2-50ms per
SYN→SYN-ACK→ACK × 200 commands per WAV).

AsyncTCP preserves persistent connections — the beak sync opens ONE TCP
socket and holds it for the duration of the audio clip. All 50-200
motor2 commands flow through the same established pipe with zero handshake
jitter. The callback latency (ESP32 CPU scheduling between AsyncTCP worker
and the motor command handler) is ~100µs — inaudible compared to the
2-50ms per-command jitter that persistent connections already solved.

Multi-client does not mean the beak sync reconnects between commands.
It just means the body animation can have its OWN pipe simultaneously.

## Firmware Changes (`nigel_esp32.ino`)

### 1. WiFi initialization (replaces `WiFi.begin(ssid, password)`)

```cpp
#include <WiFi.h>
#include <AsyncTCP.h>
#include <esp_wifi.h>

// WiFi reliability tweaks
WiFi.mode(WIFI_STA);                              // STA-only, no AP overhead
WiFi.setSleep(false);                             // DISABLE power-save (193ms → 2ms)
WiFi.setTxPower(WIFI_POWER_19_5dBm);               // Max transmit power
esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20); // Lock 20MHz (more stable at weak signal)

// Static IP to skip DHCP on connect
IPAddress local_ip(10, 0, 0, 137);
IPAddress gateway(10, 0, 0, 1);
IPAddress subnet(255, 255, 255, 0);
WiFi.config(local_ip, gateway, subnet);

// Connect to specific channel (6 = 2437 MHz, matches your AP)
WiFi.begin(NIGEL_WIFI_SSID, NIGEL_WIFI_PASS, 6);  // from secrets.h
```

### 2. AsyncTCP server (replaces `WiFiServer` + `while(client.connected())`)

```cpp
#include <AsyncTCP.h>

AsyncServer server(5000);

void setup() {
    // ... motor pin setup identical to current firmware ...

    server.onClient([](void* arg, AsyncClient* client) {
        client->onData([](void* arg, AsyncClient* c, void* data, size_t len) {
            // Use stack buffers to avoid heap fragmentation in callbacks
            char cmd[128] = {0};
            memcpy(cmd, data, len < sizeof(cmd)-1 ? len : sizeof(cmd)-1);

            // Strip trailing \r\n
            size_t end = strlen(cmd);
            while (end > 0 && (cmd[end-1] == '\r' || cmd[end-1] == '\n'))
                cmd[--end] = 0;

            if (end == 0) return;

            char resp[128];
            processCommandInto(cmd, resp, sizeof(resp));
            c->write(resp);
            c->write("\r\n");
        }, nullptr);

        client->onDisconnect([](void* arg, AsyncClient* c) {
            // Client disconnected — motor state is preserved
            // by the last command sent (stop intentionally if needed)
        }, nullptr);
    }, nullptr);

    server.begin();
}

void loop() {
    delay(10);  // All logic is in AsyncTCP callbacks
}
```

### 3. `processCommandInto` — refactored to avoid `String`

The current `processCommand(String cmd)` uses Arduino String which
heap-allocates inside AsyncTCP callbacks, causing fragmentation.

```cpp
void processCommandInto(const char* cmd, char* resp, size_t resp_size) {
    if (strcasecmp(cmd, "ping") == 0) {
        snprintf(resp, resp_size, "OK: pong");
        return;
    }
    if (strcasecmp(cmd, "status") == 0) {
        snprintf(resp, resp_size, "OK: RSSI=%d dBm IP=%s ENV=0",
                 WiFi.RSSI(), WiFi.localIP().toString().c_str());
        return;
    }
    if (strncmp(cmd, "motor1:", 7) == 0) {
        parseMotorCmd(1, cmd + 7, resp, resp_size);
        return;
    }
    if (strncmp(cmd, "motor2:", 7) == 0) {
        parseMotorCmd(2, cmd + 7, resp, resp_size);
        return;
    }
    snprintf(resp, resp_size, "ERR: unknown command");
}
```

Motor pin handling stays identical — same `digitalWrite`/`analogWrite` calls.

## Python Changes (`esp32.py`)

### Remove serialization

Currently `esp32.py` uses `asyncio.Lock` (USB serial) or `_PersistentConnection`
(single-client). With AsyncTCP, each Python task opens its OWN persistent socket
and they run concurrently — no Lock needed.

```python
# DaemonManager spawns independent tasks
beak_task = asyncio.create_task(_beak_sync_loop())   # socket #1
body_task = asyncio.create_task(_body_anim_loop())   # socket #2
squawk_task = asyncio.create_task(_squawk_loop())    # socket #3

# Each loop opens its own persistent socket
async def _beak_sync_loop():
    s = await open_tcp_socket()
    while animating:
        await send_on_socket(s, f"motor2:forward:{pwm}")
```

The existing `_PersistentConnection` class already supports this pattern —
just instantiate one per task instead of sharing one.

## Migration Steps

1. **Flash new firmware** to ESP32 (Arduino IDE or PlatformIO)
2. **Deploy updated Python** to Dell (git push + rsync)
3. **Test ping** — verify WiFi with power-save off shows sub-10ms ping
4. **Test concurrent motors** — beak sync + body animation simultaneously
5. **Soak test** — 30 minutes of annoying mode, no crashes

## Rollback

Keep the current firmware (`nigel_esp32.ino` at master) backed up.
If AsyncTCP causes issues, reflash the old firmware and revert the
Python changes. The API protocol is identical — same command format,
same motor pins — so rollback is just replacing firmware.

## Risks

- AsyncTCP is a third-party library (ESPAsyncTCP by me-no-dev). Stable and
  widely used, but not part of Arduino core. Must be installed via
  PlatformIO or Arduino Library Manager.
- Stack-buffer approach means commands must fit in 128 bytes. Current
  protocol uses <50 byte commands — safe.
- WiFi TX power boost may cause voltage sag on some ESP32 dev boards.
  Test with a multimeter on the 3.3V rail under load.

## Estimated Effort

- Firmware rewrite: 1-2 hours
- Python refactor: 30 minutes
- Testing + tuning: 1 hour
- Total: ~3 hours
