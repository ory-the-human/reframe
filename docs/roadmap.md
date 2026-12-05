# Roadmap

Where reframe could go, and the decisions each path needs. Settled decisions move
to [decisions.md](decisions.md); the step-by-step plan for the current work is in
[PLAN.md](../PLAN.md).

Status: **now** (in progress or next), **next** (after now), **later** (wanted, not
scheduled), **idea** (worth recording, undecided).

## Get the owner's frame working

| Item | Status | Notes |
|---|---|---|
| Second source: Google Photos share link | done | `share_link`, the default: shared albums added by their links in Settings → Albums or with `reframe albums`, kept in `/data/albums.json`. The link is a secret and Google can change the page, so anything unexpected makes a listing incomplete and nothing is removed. Immich stays an option for later. |
| Local albums | done | Albums kept on the server in `/data/albums/<id>/`, created in Settings → Albums and filled by uploading on their page (or copying files into the folder), with any source. Photos are fitted and written as JPEG with Pillow; a folder listing is trusted, so deleted files leave frames at the next sync. |
| Sync engine (pass-through, safe removal) | done | PLAN.md phase 2. Uses only the `Source` and `Frame` interfaces. The web server runs it every `SYNC_MINUTES`; Sync now and the last run's results are on the dashboard and each frame's page, and `reframe sync [--dry-run]` runs it by hand. |
| Remove `reframe frame-put` | done | A testing tool from before the sync engine, which calls the same `Frame.put` itself. `frame-check` stays. |
| Show synced photos in the Cozyla app | idea | Works only with the frame kept offline ([cozyla-frame.md](cozyla-frame.md)); the kiosk below replaced it. |
| Cozyla frames as kiosks | done | One-click setup and exact restore from the frame's page ([decisions.md](decisions.md), entry 7). |
| Store kiosk photos on the frame | done | The agent keeps a copy of the page and files and serves the slideshow on 127.0.0.1, so it keeps playing with the server off; also a screenshot button ([agent.md](agent.md#local-slideshow), agent 0.3.0). |
| On-frame agent | done | Our own small Android app on the frame, so it manages itself and adb is only for setup and recovery. It calls the server, never the other way round, and keeps working with the server off. Screen schedule and light-sensor sleep, clock, a watchdog that keeps the kiosk in front and its settings as written, adb closed 2 minutes after power-on, health reports, the local slideshow, screenshot and reboot buttons, and self-update. Releases are built by a GitHub Action from `agent-v*` tags (0.3.0) ([agent.md](agent.md)). |
| Settings on the frame | done | Tap the slideshow, then the gear: seconds per photo, videos' sound and volume, and joining a nearby Wi-Fi network. Saved on the server as the frame's settings, also when it was off at the time ([agent.md](agent.md#settings-on-the-frame), agent 0.4.0). |
| Frame health in the admin app | done | Temperatures, CPU load, memory, storage, uptime, adb and the watchdog's last fixes per frame, on its page, the dashboard and `reframe health`. |
| Video conversion in the sync engine | done | New videos are re-encoded with ffmpeg: H.264 8-bit, fitted to the frame's photo size and cropped to sides a multiple of the frame's `video_multiple` (32 on Cozyla frames, [cozyla-frame.md](cozyla-frame.md#video-on-the-frame-tested-2026-11-24); 2 on others). `convert_videos`, default on, per frame. The photo size is the frame's `photo_size`, else the screen its agent reports, else 1280 (Cozyla) or 1920; a change makes the next sync fetch and convert the frame's files again. No tone mapping. |
| Video conversion extras | later | Cap at 30 fps if the frame stutters at 60; HDR tone mapping (`zscale` + `tonemap`); stop re-downloading files ffmpeg can't read (now retried every sync). Share links don't need these: Google's copy is SDR and at most 30 fps. |
| MQTT for frames | dropped | The server now pings kiosk frames' agents directly after a change (see "Pushes to frames" below), with no broker to run. |
| Unattended on the NAS | done | Published image (`v*` tags, amd64 and arm64) and a NixOS module ([deploy/nixos/reframe.nix](../deploy/nixos/reframe.nix)); the server syncs every `SYNC_MINUTES`. |
| Backups | done | Daily, encrypted, in the data folder: 7 daily, 4 weekly, 3 monthly (or one of each, or off). Linked albums as records only; local album photos optional, each stored once. Restore and download in Settings or with `reframe backup`. |
| Copy backups off the machine | later | Backups live on the same disk as the data, so a disk failure loses both. Until then, download one now and then. Options: a second folder (another disk or a network share), or an S3-compatible bucket. |
| Alerts | later | Sync failures, an album link that stops working, a frame that stops reporting, runs hot or fills up. Leaning ntfy (one URL setting); email the alternative. |
| Several frames per worker | done | Each with its own type, albums and display settings ([decisions.md](decisions.md), entry 5). |
| Browser slideshow frame (`web`) | done | Full-screen slideshow for any browser, with shared display settings and per-screen overrides. |
| One-step Cozyla setup | done | Add a Cozyla frame and it is set up as a kiosk in the same step. Plain "Cozyla over adb" (photos pushed into the Cozyla app) was removed: the app's cloud sync deleted them ([decisions.md](decisions.md), entry 11). The agent reports its IP, so the server follows a frame whose address changes. |
| Per-album sync | done | Sync now on an album's page, and an automatic sync of just that album a minute or two after it's added, turned on for a frame, or changed. |
| Login page | done | Password only, with a 30-day session; basic auth still works for scripts. |
| Update check and agent updates | done | Daily check of GitHub releases (can be turned off), shown on the General page and as an arrow on kiosk frames. Agent releases name the oldest server they work with; the owner approves each one, or turns on automatic agent updates. The pinned agent stays the floor for new frames. |
| Recovery after a power loss | done | The kiosk shows a waiting page until the agent's slideshow answers. The agent restarts a kiosk whose slideshow stops asking for anything for a minute, with a screenshot and any crash on the frame's page, and reboots the frame if that doesn't help, at most once per 1, 1, 2, 3, 5 … hours (agent 0.4.4). |
| Date taken caption | done | Each photo's date at its bottom (`display_date`). Shown in the time zone where it was taken. |

## Google Photos for everyone (hosted auth)

| Item | Status | Notes |
|---|---|---|
| Apply to the Google Photos partner program | now | Draft in [hosted-auth.md](hosted-auth.md). Gates everything below. |
| Find out whether the Ambient scope is sensitive or restricted | now | Decides whether a ~$540/year security assessment is needed. |
| Auth broker in Go | after acceptance | Tiny: about 4 endpoints and one table. Running cost about $3 a month on Fly.io ([hosted-auth.md](hosted-auth.md#running-cost-estimate-2026-11-23)). |
| OAuth verification + integration review | after acceptance | Domain, homepage, privacy policy, demo video. |
| `google_ambient` source uses the broker | after acceptance | Instead of the user's own OAuth client. |

## Home Assistant

Goal: people who run Home Assistant can install, set up and manage reframe
from there, without touching Docker or a terminal.

| Item | Status | Notes |
|---|---|---|
| **Home Assistant add-on** | next | The worker is already a container, so packaging it as an add-on is mostly a `config.yaml` and a repository. The web UI opens inside HA's sidebar through Ingress, so no extra port or password is needed. Add-on options map to `SOURCE`, `FRAME`, etc. Covers HA OS and Supervised installs. |
| Entities over MQTT discovery | dropped | The custom integration below does this through the JSON API, with no broker to run. |
| Worker JSON API | done | `/api/v1` beside the HTML UI ([api.md](api.md)): server, frames, albums and settings in one poll with an ETag; frame settings and albums; sync, screenshot, reboot, connection check, agent update approval; adding a frame (with kiosk setup progress) and removing one. Same password as the web UI, or an API token. The server announces itself over mDNS (`_reframe._tcp`) for discovery. For the custom integration below and for scripts. |
| Custom integration (HACS) | done | [reframe-homeassistant](https://github.com/ory-the-human/reframe-homeassistant): a config flow with discovery and API tokens, every frame its own device (like Music Assistant), the slideshow as a media player with now showing, screen on/off, Follow schedule, automatic or fixed brightness, the screen's status, album and per-frame settings, screenshots, restart, sensors, sync and agent updates. Needs server 0.1.9 and agent 0.5.0 for the screen and slideshow controls. |
| Pushes to frames | done | The server pings a kiosk frame's agent (`POST /v1/poke`, port 1993) after any change, so it checks in at once instead of within a minute; the agent checks in at once when its own state changes ([agent.md](agent.md), agent 0.5.0). |
| Home Assistant frames (a dashboard card) | done | The `ha` frame kind: a **reframe frame** card that comes with the integration (0.2.0) and plays the slideshow itself, created from the card's editor (name and album) or with `reframe.add_frame`. Its status is "Showing on N screens" or "Not on screen", never offline; a new frame gets its photos within a minute or two. Every card showing a frame shows the same photo at the same time, following a timeline reframe keeps, and pause, play, next and previous move them all. Server 0.2.0 ([ha-frame-card.md](ha-frame-card.md)). |
| Messages on the frame | next | Show a message over the slideshow from an HA automation ("Someone's at the door"), for a while or until dismissed. |
| Events instead of polling | later | A stream (server-sent events) so HA hears changes at once; polling with ETags is cheap enough for now. |
| Listed in HACS's default store | later | Once the integration has releases. |
| Slideshow on HA dashboards and wall tablets | done | A browser frame's slideshow link works in a Webpage card or on a kiosk tablet (README, "On a dashboard"); the integration's *Now showing* image works in a Picture entity card. The add-on can surface it later. |
| **HA as a frame**: `media_player` adapter | idea | A `Frame` that shows photos on any HA `media_player` (Chromecast, smart TVs, Fire TV) through HA's API. Reaches every display HA already knows. Not planned: few players show pictures through `play_media` (Cast and DLNA mostly), and the layout would have to be drawn on the server. For a Chromecast, casting a dashboard with a reframe frame card is simpler. |
| HA as a source: Media Source / local media | later | Use photos HA can already see (`/media`, Immich via HA) as a source. Together with Immich as a source. |
| Bluetooth proxy on kiosk frames | later | The agent speaks ESPHome's native API (TCP 6053) and forwards BLE advertisements, so HA sees each frame as a Bluetooth proxy (BTHome sensors, room presence). Advertisements only; no GATT connections. The Cozyla has an RTL8723DS (BT 4.2, BLE) that is on by default, with no hardware scan filters. Unencrypted API first. Next step: a scan-only agent build to measure what it hears. |
| Automations | done | Come with the integration's entities: pause at night, sync when someone arrives home, a different album per season. |

Next: messages on the frame, then the add-on.

## More frames and sources

| Item | Status | Notes |
|---|---|---|
| Discover frames on the network | idea | Probably not needed: people can find a frame's IP, and kiosk frames report theirs. If done: a button on Add frame that probes TCP 5555 across the subnet (worked out from the web UI's address, since the container can't see the LAN or MACs), identifies Cozylas by `getprop` model, marks already-added frames by serial, and offers the matching add flow. Kiosks close adb 2 minutes after power-on, so it only finds new frames. mDNS doesn't help (see [cozyla-frame.md](cozyla-frame.md#finding-frames-on-a-network)). Related: the agent could find the server over mDNS if its IP changes. |
| Lock down Cozyla adb from the worker | idea | On each connect, add an `iptables` rule on the frame allowing only the worker. A backup to network isolation ([cozyla-frame.md](cozyla-frame.md#recommendations)). |
| Samsung The Frame TVs | later | A `Frame` for The Frame's Art Mode: upload synced photos to the TV's art store, remove the ones that leave, pick what shows, and turn Art Mode on or off from the server. Uses the TV's local WebSocket API (port 8002, the art channel, as in the `samsungtvws` library), approved once on the TV. Unofficial, and it has changed between TV years, so needs testing on a real TV. |
| Other rooted Android frames as kiosks | later | A profile per model, plus the Android version's commands if it isn't Android 6 ([adding-frames.md](adding-frames.md)). |
| Slideshow extras | idea | Clock or date overlay, quiet hours (dim or blank screen), place captions (shared albums strip GPS), transition choices. |
| DLNA/UPnP media server | idea | Many TVs and frames can browse a DLNA server. The worker would serve the synced folder. |
| Chromecast / Google TV slideshow | idea | Directly, or through the HA `media_player` adapter above. |
| Immich, Nextcloud, plain folders as sources | later | Each is one `Source` implementation. |

## Decisions to make

| Question | Options | Leaning |
|---|---|---|
| Language for the auth broker | Go, Python | Go: one small binary, cheap to run. |
| Rewrite the worker in Go too? | Keep Python; rewrite in Go | Keep Python until the worker settles. Revisit if the HA add-on image size or memory on small devices becomes a problem. |
| Where to host the broker | Fly.io, AWS serverless, VPS | Fly.io: simplest and about $3/month. |
| First non-Google source | Share link, Immich | Share link, built first. Immich stays an option for later. |
