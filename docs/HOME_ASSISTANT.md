# Home Assistant Integration

**Status:** HA installed on Dell, accessible at `http://nigel.local:8123/`. HACS installed, Govee (community HACS integration) wired up. Nabu Casa subscription active → Alexa bridge linked. Hubitat configured but Maker API auth is currently broken — see Hubitat section below.

**Purpose:** Nigel interacts with HA to control smart-home devices (lights, switches, scenes). Eventually: Nigel becomes a hub that orchestrates lights, Nigel moods, and Alexa routines from voice commands.

---

## Infrastructure

### HA host

- **Machine:** Dell (Ubuntu 24.04), IP `10.0.0.206`
- **Access URL (LAN):** `http://nigel.local:8123/` — no port forward, mDNS only
- **Access URL (remote):** provided by Nabu Casa (e.g. `https://xxxxx.ui.nabu.casa`)
- **Container:** Docker (ghcr.io/home-assistant/home-assistant:stable), host networking, persistent config at `/homeassistant`
- **Compose file:** `~/ha/docker-compose.yml` on the Dell
- **Auto-restart:** `restart: unless-stopped` in compose handles reboot recovery

### Why HA on :8123 directly, not behind nginx `/ha/`

**Decision:** no reverse proxy. HA is accessed directly on its default port.

**Abandoned:** A `/ha/` → `:8123` nginx reverse proxy was attempted. After ~8 patches to fix sub_filter cache/proxy_redirect issues, the browser kept serving cached broken content from before each fix was in place. Each fix was verified server-side via curl, but the browser cache refused to invalidate. The diagnostic test that broke the camel's back: `http://nigel.local:8123/` worked perfectly with no proxy, while the proxied version didn't.

**Tradeoff:** HA lives on a different port than the rest of the Dell services. The landing page (`http://nigel.local/`) links to HA via protocol-relative URL `//nigel.local:8123/`. Nabu Casa gives a public URL anyway, so the LAN port-hop is a minor inconvenience.

**If a future session is tempted to retry the proxy:** don't. The HA frontend bundles cache for 31 days (`Cache-Control: max-age=2678400`), and even `no-store` + stripped ETag/Last-Modified didn't override browser cache reliably. HA 2026.7.4 does not honor `X-Forwarded-Prefix`. Sub_filter rewrites work server-side but the browser caches the broken un-prefixed version. See `docs/dell-ha-install-runbook.md` in the kapu-bar repo for the full abandoned-proxy saga.

---

## Installation Reference

Full installation steps and rollback procedures are documented in `~/kapu-bar/docs/dell-ha-install-runbook.md` (separate repo — Kapu Bar). Highlights:

- Docker installed via apt, official Docker repo
- HA pulled and started as a host-networked container
- HA config dir: `/homeassistant` (persistent, owned by `steve:steve`)
- HA `configuration.yaml` includes `http: use_x_forwarded_for: true, trusted_proxies: [127.0.0.1, ::1]` (leftover from the abandoned proxy — harmless)
- Container restart = `docker restart homeassistant`
- Container stop = `cd ~/ha && docker compose down`

---

## Integrations Installed

### HACS (Home Assistant Community Store)

- **Why:** Govee cloud, Hubitat, and dozens of other integrations live in HACS, not core HA
- **How:** Download latest release zip → extract to `/homeassistant/custom_components/hacs/` → restart HA → onboard via Settings → Devices & Services → Add Integration → search "HACS"
- **GitHub auth:** required to install most HACS integrations. Onboard flow walks you through OAuth.
- **In HACS:** Integrations tab for backend integrations, Frontend tab for custom dashboard cards

### Govee (community, via HACS)

- **Why:** Built-in `govee_light_local` only supports LAN discovery, requires per-device "LAN Control" toggles in the Govee app, and the user's devices don't have LAN mode. The community HACS Govee integration uses Govee's cloud API instead.
- **How:** HACS → Integrations → search "Govee" → install community fork → restart HA → onboard via Settings → Add Integration
- **API key:** user's Govee API key (lives in Mac dev setup — exact location TBD, ask Steve when needed)

### Hubitat (community, via HACS)

- **Status:** INSTALLED BUT NOT WORKING
- **Setup:** HACS → Integrations → "Hubitat" by jason0x43 → install → restart → add integration via Settings → Add Integration → "Hubitat"
- **Config flow:** Asks for the Maker API URL (`http://hubitat.local/apps/api/NNN/devices?access_token=XXX`)
- **Current issue:** Setup is failing. HA rejects the API info. Likely causes:
  1. URL not parseable (must include both `access_token` query param and path)
  2. Token rotated in Hubitat Maker API page since last copy
  3. Hubitat hub not reachable from Dell on `hubitat.local` (mDNS resolution issue)
- **Lights on Hubitat aren't in the bar anyway** — Steve chose to defer this. If/when revisited: verify Maker API token is current in Hubitat → Devices → Maker API → check the access_token.

### Nabu Casa (Alexa bridge + remote access)

- **Status:** Active. Subscription connected, Alexa skill linked to Amazon account.
- **Setup:** Settings → Home Assistant Cloud → Start Free Trial / Subscribe. ~$6.50/mo after trial.
- **Provides:**
  1. Remote URL (e.g. `https://xxxxx.ui.nabu.casa`) — accessible from anywhere
  2. Alexa Smart Home Skill integration — HA exposes entities to Alexa
  3. Google Home bridge (not used yet)
- **In Alexa app:** Devices → Add → "Other" → "Home Assistant Smart Home" → Discover Devices. HA entities appear as light/switch/etc devices.
- **Caveat:** Alexa doesn't trigger HA automations directly — Alexa controls exposed entities only. To bridge "Alexa, set movie mode" → HA scene → devices, expose a virtual switch and have an HA automation fire when it toggles.

---

## HA API Token for Nigel

### Long-lived access tokens

HA tokens are per-user. Steve's admin user has a long-lived token (created via Profile → Long-Lived Access Tokens). This is what Nigel uses to call HA's REST API.

**Token storage:** the API token itself is in `.env` somewhere on the Mac (NOT in this repo, for security). The `.env` line format is the standard `HA_TOKEN=...`.

**⚠️ Token rotation:** long-lived tokens never expire by default but can be revoked from HA's Profile page. If `curl http://nigel.local:8123/api/` returns 401, regenerate a new token.

### API endpoints Nigel will call

```
GET    /api/                                     # server info
GET    /api/states                               # all entity states
GET    /api/states/<entity_id>                   # single entity (e.g. light.bar_overhead)
POST   /api/services/<domain>/<service>          # call a service (turn_on, turn_off, etc.)
       body: {"entity_id": "light.foo"}
GET    /api/services                              # list available services
```

**Example calls** (curl):

```bash
# Read all states
curl -s -H "Authorization: Bearer $HA_TOKEN" \
  http://nigel.local:8123/api/states | jq '.[].entity_id' | head

# Turn on a light
curl -X POST -H "Authorization: Bearer $HA_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entity_id": "light.bar_overhead"}' \
  http://nigel.local:8123/api/services/light/turn_on

# Set brightness + color
curl -X POST -H "Authorization: Bearer $HA_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"entity_id": "light.bar_overhead", "brightness": 200, "rgb_color": [255, 100, 50]}' \
  http://nigel.local:8123/api/services/light/turn_on
```

### Nigel → HA code path (planned, not yet implemented)

The pattern lives in `nigel_api/` (this repo). Pseudocode:

```python
# In nigel_api/home_assistant.py (new file)
import os, httpx

HA_URL = os.environ.get("HA_URL", "http://nigel.local:8123")
HA_TOKEN = os.environ["HA_TOKEN"]

async def ha_call(service: str, entity_id: str, **data):
    """Call a HA service. service='light/turn_on', entity_id='light.foo'."""
    domain, action = service.split("/")
    async with httpx.AsyncClient() as client:
        r = await client.post(
            f"{HA_URL}/api/services/{domain}/{action}",
            headers={"Authorization": f"Bearer {HA_TOKEN}"},
            json={"entity_id": entity_id, **data},
            timeout=5.0,
        )
        r.raise_for_status()
        return r.json()
```

Then in routines or ask-bird handlers:

```python
if intent == "set_mood":
    scene = await pool_get_scene(intent.scene_name)
    for entity_id, attrs in scene["entities"].items():
        await ha_call("light/turn_on", entity_id, **attrs)
```

**When to implement:** wait for the user to explicitly say "wire up HA from Nigel" — don't preempt.

---

## Alexa Bridge Specifics

### How HA → Alexa works (Nabu Casa)

1. HA publishes a list of exposed entities to Alexa via Nabu Casa's cloud
2. Alexa treats them as smart-home devices (Lights, Switches, etc.)
3. Alexa commands ("Alexa, dim bar overhead to 30%") → Nabu Casa → HA → device
4. HA's state changes (a switch turned on by HA automation) update Alexa within ~5 seconds

### Exposing entities to Alexa

By default, only `light.*`, `switch.*`, `scene.*`, and a few other domains are exposed. To expose a specific entity:

Settings → Voice Assistants → Alexa → Manage Entities → toggle the entity on.

Or in `configuration.yaml`:

```yaml
homeassistant:
  customize:
    light.bar_overhead:
      emulated_hue: false  # not used, just an example
```

Actually that's wrong — the relevant setting is in **Settings → Home Assistant Cloud → Alexa → Manage Entities**, not configuration.yaml. Each entity has its own toggle.

### Use cases that work

- "Alexa, turn on bar overhead" → HA light turn on
- "Alexa, set bar lights to 50%" → HA light brightness
- "Alexa, run Welcome Home scene" → HA scene.activate
- "Alexa, is the kitchen light on?" → HA state query (limited phrasing)

### Use cases that DON'T work (and workarounds)

| Want | Problem | Workaround |
|------|---------|-----------|
| "Alexa, trigger HA automation" | Alexa can only control entities, not trigger automations | Expose a virtual switch; HA automation listens to that switch; toggling switch triggers automation |
| "Alexa, dim the bar to 30%" | HA calls service.turn_on with brightness; Alexa skill translates to brightness_percent | Should work out of the box for lights. If not, use `light.turn_on` with `brightness_pct` parameter |
| "Alexa, set Nigel to mellow mode" | No entity for "Nigel mood" | Expose a `select.nigel_mood` entity; have Nigel listen to its state changes via HA webhook |

---

## Steve's actual workflow for adding HA devices

When you buy a new smart device:

1. **Set up in vendor app first** (Govee, SmartLife, vendor-specific)
2. **For Govee:** confirm LAN Control is OFF if going cloud route (community HACS integration handles it)
3. **For Tuya:** confirm device is in SmartLife app, then verify it appears in Tuya IoT Platform → Cloud → Devices
4. **For Hubitat:** pair to Hubitat hub first, then expose via Maker API (Hubitat-specific, not in HA's domain)
5. **In HA:** Settings → Devices & Services → Add Integration → search vendor → onboard
6. **In Alexa (if needed):** Settings → Voice Assistants → Alexa → Manage Entities → toggle on

---

## Known Issues / TODOs

- **Hubitat Maker API auth is broken.** Investigate when lights on Hubitat need to come online. Possibilities: regenerate token in Hubitat Maker API page; verify mDNS resolution of `hubitat.local` from Dell; try a numeric IP instead of hostname.
- **No HA-side Nigel integration yet.** Nigel's REST calls to HA are planned but not implemented. When implementing: see "Nigel → HA code path" section above.
- **Nigel does not listen to HA state changes yet.** HA webhooks exist (`/api/webhook/<id>`) — useful for "Hey Nigel, the front door opened" type triggers.
- **No HA backup automation.** `/homeassistant` config dir is not in the nightly backup rotation alongside `kapu_bar.db`. TBD.
- **HA container restart will lose any state-only config.** `/homeassistant/configuration.yaml` is persistent; `ui-lovelace.yaml` (if used) is persistent; runtime-only state (history, log) is lost. Restart is safe for Nigel purposes — just avoid during active device controls.

---

## Related files

- `~/kapu-bar/docs/dell-ha-install-runbook.md` — full install steps, rollback procedures
- `~/kapu-bar/docs/nginx-nigel.conf` — current working nginx config (HA proxy removed)
- `~/ha/docker-compose.yml` — HA container config on the Dell
- `/homeassistant/` — HA config dir (persistent)
- `/homeassistant/custom_components/{hacs,hubitat,govee}/` — community integrations
- `~/.env` on Mac — `HA_TOKEN=...` (gitignored, never commit)

---

## Quick reference: HA URLs

| Where | URL |
|-------|-----|
| LAN, Dell | `http://nigel.local:8123/` |
| LAN, by IP | `http://10.0.0.206:8123/` |
| Remote (Nabu Casa) | `https://xxxxx.ui.nabu.casa/` (find yours in Settings → Home Assistant Cloud) |
| API base | `<LAN URL>/api/` |
| Landing page | `http://nigel.local/` |