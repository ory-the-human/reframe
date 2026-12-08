# JSON API

The server's status and actions as JSON, under `/api/v1`, beside the web UI. It's
meant for scripts and for a Home Assistant integration. Each route calls the same
code as the matching web page, so it checks input the same way.

## Authentication

When the server has a password (chosen on the first visit to the web UI, or
`WEB_PASSWORD`), every API request needs one of these:

- **An API token** (best for Home Assistant and scripts). Send it as
  `Authorization: Bearer rf_…`. Make one in Settings → API tokens, or with
  `reframe token create "Home Assistant"`. The token is shown once; the server keeps
  only its hash. A token opens the API and nothing else: not the web UI, not the
  slideshow or agent routes. Settings and `reframe token list` show when each token
  was last used (updated at most once a minute). Revoke a token there, or with
  `reframe token revoke <name>`.
- **The password**, with HTTP basic auth. Any username works.
- **A browser session.** A browser that's signed in to the web UI can use its session
  cookie.

A wrong or revoked token gets a 401 `unauthorized`, and so does a request without one
to a server whose password isn't chosen yet. With no password the API is open, like the
web UI, and needs no token. A token that is sent is still checked, so
a client can tell a revoked token from a good one.

## Basics

- **POST bodies are JSON.** Every POST must send `Content-Type: application/json`,
  even with no body (send `{}`), or it gets a 415. This stops other websites from
  sending requests through a signed-in browser: a form can't send that content type,
  and a script on another site needs a CORS preflight, which reframe never answers.
  Browsers also ask first before cross-site PATCH and DELETE requests. A POST with an
  `Origin` or `Referer` from another host is refused with a 403, as in the web UI.
- **Errors** are JSON with an HTTP status, never a redirect or an HTML page:

  ```json
  {"error": {"code": "invalid", "message": "interval: give a whole number from 3 to 3600."}}
  ```

  Codes: `bad_request`, `invalid` (a value the web UI would refuse too),
  `unauthorized` (401), `cross_origin` (403), `not_found`, `method_not_allowed`,
  `conflict`, `busy`, `kiosk`, `no_agent`, `agent_too_old`, `no_control`, `no_update` (409),
  `json_required` (415), `server_error` (500).
- **Times** are Unix timestamps in seconds.
- **Polling.** `GET /api/v1/state` returns everything in one reply. Every JSON GET
  reply has an `ETag`. Send it back as `If-None-Match`, and you get a bare `304` while
  nothing has changed. Kiosk frames report once a minute, and at once when something
  changes that you'd wait for (the screen, a pause, a next or previous). Each report
  changes the state, so with kiosk frames about one poll a minute per frame gets a full
  reply.

## Discovery

The server announces itself on the local network over mDNS (zeroconf), so Home
Assistant can offer to add it:

- Service type `_reframe._tcp.local.`, on the web UI's port.
- Instance name `reframe on <host name>`.
- TXT records: `id` (the same as `id` in `GET /api/v1/server`), `version` (the
  server's version) and `api` (`/api/v1`).

It's on by default; `DISCOVERY=0` turns it off. mDNS needs the machine's own network:
in Docker, run the container with host networking (`network_mode: host`). If the
announcement fails, the server logs one warning and runs without it.

## Frame ids

A frame's `id` (`f-` and 6 hex digits, like `f-3a9c01`) is set when the frame is
added and never changes, including on a rename. Use it as the unique id of the
frame's Home Assistant device. Frame URLs also accept the frame's name, but names
can change.

## Reading

### `GET /api/v1/state`

Everything, for a poll: `{"server": …, "frames": [ … ], "albums": [ … ], "albums_error": …}`,
each as below. With the Google Photos Ambient source, its albums here can be up to
10 minutes old, so polls don't ask Google each time; `GET /api/v1/albums` always asks.

### `GET /api/v1/server`

```json
{
  "id": "s-5d0e7a12c4b9",
  "version": "0.1.8",
  "agent_version": "0.4.5",
  "agent_local": false,
  "updates": {
    "check": true,
    "auto_update_agent": false,
    "checked_at": 1764700000.0,
    "error": null,
    "server": {"version": "0.1.9", "url": "https://github.com/…/releases/tag/v0.1.9"},
    "agent": {"version": "0.4.6", "sha256": "…", "url": "…", "min_server": "0.1.8", "compatible": true}
  },
  "sync": {
    "running": false,
    "minutes": 60,
    "last": {"started": 1764700000.0, "finished": 1764700042.0, "error": null, "frames": 3, "frames_failed": 0}
  }
}
```

- `id`: this server's id, `s-` and 12 hex digits. It's made once and kept in the
  data folder, so it stays the same across restarts and updates. It's the `id` the
  server announces on the network (see Discovery). Use it as the unique id of the
  server's Home Assistant config entry.
- `agent_version`: the agent release kiosk frames are told to run. `agent_local` is
  true when the server serves a local build (`AGENT_APK`) instead.
- `updates.server` and `updates.agent` are null unless a newer release is out. An
  agent update can be approved when `compatible` is true.
- `sync.minutes`: minutes between automatic syncs, 0 when they're off. New frames are
  still synced once, on their own.
  `sync.last`: the last sync of every album, or null.

### `GET /api/v1/frames` and `GET /api/v1/frames/<id>`

`{"frames": [frame, …]}`, or one frame:

```json
{
  "id": "f-3a9c01",
  "name": "Kitchen",
  "kind": "cozyla_adb",
  "kind_label": "Cozyla frame",
  "kiosk": true,
  "needs_kiosk": false,
  "profile": "cozyla",
  "address": "192.168.1.50:5555",
  "folder": "",
  "every_album": false,
  "albums": [{"id": "local-1a2b3c4d5e6f", "name": "Family"}],
  "settings": {"display_interval": "15", "display_shuffle": "yes", "screen_schedule": "23:00-07:00", "…": "…"},
  "own_settings": ["screen_schedule"],
  "status": {"state": "ok", "text": "Online"},
  "photos": 412,
  "last_sync": {"finished": 1764700042.0, "error": null, "note": "",
                "albums": [{"album": "Family", "added": 2, "kept": 410, "removed": 0, "resized": 0, "waiting": 0, "failed": 0, "note": ""}]},
  "agent": {
    "online": true, "reported_at": 1764700100, "agent_version": "0.5.0", "update_error": null, "config_current": true,
    "temperatures": {"cpu": 48.0}, "temp": 48.0, "load": [0.8, 0.7, 0.6], "cpus": 4, "mem_pct": 61.2,
    "mem_total_mb": 1985.0, "storage_free_mb": 9120.5, "storage_total_mb": 11900.0, "uptime": 86400.0,
    "time": "…", "timezone": "Europe/Amsterdam", "screen": {"on": true, "lux": 120.0},
    "foreground": "…", "adb": "off", "fixes": [{"at": 1764600000, "what": "restarted the kiosk"}]
  },
  "screen": {"on": false, "why": "hold", "text": "Off: set by you until 07:00",
             "hold": {"id": "h-5f2a9c", "on": false, "until": null}, "hold_pending": false,
             "follow_schedule": true, "brightness_auto": false, "brightness_setting_auto": false,
             "brightness": 30, "lux": 120.0, "hand_control": true},
  "slideshow": {"control": true, "paused": false,
                "showing": {"id": "AF1Qip….1280.jpg", "kind": "photo", "since": 1764700080, "url": "/api/v1/frames/f-3a9c01/showing"}},
  "screenshot": {"at": 1764690000.0, "requested": false},
  "reboot_requested": false,
  "slideshow_url": "http://192.168.1.10:1992/show/…",
  "viewers": null,
  "check": null,
  "kiosk_job": null
}
```

- `kind`: `cozyla_adb`, `web` (browser slideshow), `ha` (a Home Assistant dashboard
  card, below) or `folder`. `kiosk` is true once a Cozyla frame is set up as a kiosk;
  `needs_kiosk` until then.
- `albums`: the albums the frame shows. Empty, with `every_album` true, means every album.
- `settings`: the current value of each setting that applies to this frame, as
  strings (see `/frame-settings`). `own_settings`: the ones the frame sets itself;
  the others follow the server's defaults.
- `status`: what the frame's card in the web UI shows. `state` is `ok`, `warn`,
  `error` or `off`. A Home Assistant frame is `ok` with `Showing on 2 screens` (or
  `1 screen`) while cards show it, and otherwise `off` with `Not on screen`: never a
  problem by itself. Sync problems show as on other frames.
- `photos`: files on the frame after the last sync.
- `last_sync`: this frame's part of the last full sync, or of its own sync when it was
  added after it; null before either.
- `agent`: the kiosk agent's last report, or null for frames without an agent or
  before the first report. `online` is false after 3 minutes without a report.
- `screen`: the screen of a frame with an agent; null for other frames.
  - `on` and `why`: the screen as the agent last reported it, or null before it does.
    `why` is what decided it: `schedule`, `dark` (the room), `touch`, `hold` (set by
    you), `manual` (not following the schedule) or `on`.
  - `text`: the same in a sentence, as the frame's page and the CLI show it, with
    times on the frame's clock (the date only when it's not today):

    | When | `text` |
    |---|---|
    | the schedule's night hours | `Off for the night until 08:00` |
    | its day hours; with no schedule | `On until 20:30`; `On` |
    | the room is dark | `Off: the room is dark` |
    | a touch woke it | `On for a few minutes: woken by a touch` |
    | turned on or off, until the schedule switches | `On: set by you until 20:30` |
    | turned on or off until a time | `Off: set by you until 18:00` |
    | turned on or off while not following the schedule | `Off: set by you` |
    | not following the schedule | `On: not following the schedule` |
    | the frame hasn't picked the change up yet | `Turning off…` |
    | no report yet | `Not reported yet` |

  - `hold`: the screen turned on or off by you (below), or null. `until` is a Unix
    time, or null for "until the schedule next switches".
  - `hold_pending`: true while the frame hasn't reported the current hold yet, which
    is usually a few seconds. Meanwhile `on` is still the frame's old state.
  - `follow_schedule`: whether the frame follows the night schedule and the dark room
    (below).
  - `brightness_auto`: whether the frame has automatic brightness, as it last reported
    it; before it does (or with agents before 0.5.0), whether `screen_brightness` is
    empty. `brightness_setting_auto`: whether `screen_brightness` is empty, which is
    what reframe asks the frame for.
  - `brightness`: the screen's brightness as the frame last reported it, 0–100 %, or
    null before it does. It's what the frame has, whether reframe set it (the
    `screen_brightness` setting) or someone changed it on the frame. In automatic it's
    the level automatic brightness picked, read from the screen's backlight with each
    report (up to a minute old).
  - `lux`: the light in the room as the frame last reported it, or null for frames
    without a light sensor.
  - `hand_control`: whether the screen can be turned on or off and stop following the
    schedule from here: from agent 0.5.0.
- `slideshow`: the slideshow on a kiosk frame or a Home Assistant frame.
  - `control`: whether it can be paused and moved (below): kiosk frames from agent
    0.5.0, and Home Assistant frames. False for every other frame, and then `paused` is
    false and `showing` null.
  - `paused`: whether the owner paused it. It stays paused, also across reboots of the
    frame, until it's played again. The frame stands still within a few seconds.
  - `showing`: what's on screen as the frame last reported it, or null until it does.
    `id` is the file's name on the frame, `kind` is `photo` or `video`, `since` when it
    came on screen (a Unix time) and `url` the image (below). It stays as it was while
    the screen is off or the frame is offline; check `screen` and `agent.online`. For a
    Home Assistant frame, it's what the last card to check in showed.
  - `timeline` (Home Assistant frames only): `{"start", "paused_at"}`, the frame's
    shared timeline (see the playlist). It changes with every pause, play, next and
    previous, so a change here means cards should look again.
    Frames report a new photo with their once-a-minute report, so it can be up to a
    minute behind the screen; after a next or previous it's there within seconds.
  A Home Assistant frame has no control either; its `showing` is what the card that
  checked in last shows (below), or null when no card has in the last 3 minutes.
- `viewers`: on Home Assistant frames, `{"count": 2, "last_seen": 1764700100}`: the
  cards that checked in during the last 3 minutes, and the last check-in (a Unix time,
  null before any since the server started). Null on other frames.
- `screenshot`: when the last screenshot arrived, and whether one has been asked
  for. Null for frames without an agent.
- `check`: the result of the last connection check since the server started.
- `kiosk_job`: a kiosk setup or restore that's running or just finished; see below.

### `GET /api/v1/frame-settings`

What each setting is, to build controls from:

```json
{"settings": [
  {"key": "display_interval", "name": "interval", "label": "Show each photo for", "kind": "number",
   "group": "Slideshow", "applies": "slideshow", "default": "15", "options": null,
   "min": 3, "max": 3600, "unit": "seconds", "hint": ""},
  {"key": "display_shuffle", "name": "shuffle", "label": "Shuffle", "kind": "switch", "group": "Slideshow",
   "applies": "slideshow", "default": "yes", "options": {"yes": "On", "no": "Off"}, "min": null, "max": null, "unit": "", "hint": ""}
]}
```

`kind` is `number`, `choice`, `switch` (`yes` or `no`) or `schedule`: the hours the
screen is off, like `23:00-07:00`, or `always` for always on. `always 23:00-07:00` is
always on too, keeping the hours for when the night is turned back on; the frame page
saves that when you turn the night off. `applies` is `all`, `slideshow`
(browser and kiosk frames) or `kiosk`. `default` is the server's default.

### `GET /api/v1/albums`

```json
{"albums": [{"id": "local-1a2b3c4d5e6f", "name": "Family", "service": "local", "kind_label": "Local album",
             "photos": 120, "frames": ["f-3a9c01"]}],
 "albums_error": null}
```

`frames`: the frames that show the album. `albums_error` is set when the photo
source couldn't be asked; the list then has local albums only.

### `GET /api/v1/frames/<id>/screenshot.png`

The latest screenshot as a PNG, or 404 when there's none.

### `GET /api/v1/frames/<id>/showing`

The photo on screen as a JPEG, at most 1280 px on its longer side; for a video, a still
from it. It's made from the server's own copy, so it's there while the frame is offline
too. It has an `ETag`: send it back as `If-None-Match` to get a bare `304` while the
image is the same. 404 when nothing is known (`slideshow.showing` is null), or the file
is no longer on the frame. The URL stays the same; poll it when `showing.id` or
`showing.since` changes.

### `GET /api/v1/frames/<id>/playlist`

What the slideshow page gets: `{"display": {…}, "page_version": "…", "items": [{"name",
"type", "taken"}, …]}` (kiosk frames may also have `update`), for a slideshow drawn
somewhere else, like the Home Assistant card. `display` holds the slideshow settings by
name (`interval`, `layout`, `orientation`, `shuffle`, `fill`, `date`, `sound`,
`volume`); `type` is `image` or `video`; `taken` is the date taken, or null. A new
`page_version` means a new slideshow engine (below). Browser, Home Assistant and kiosk
frames; 409 `no_slideshow` for the others. It has an `ETag` for `If-None-Match`.

A Home Assistant frame's playlist also has `timeline`, which every card showing the
frame follows, so they all show the same slide at the same time:

```json
"timeline": {"start": 1764700000.0, "paused_at": null, "now": 1764700123.4,
             "slides": [{"items": ["a.jpg", "b.jpg"], "seconds": 15},
                        {"items": ["clip.mp4"], "seconds": 42.5}]}
```

- `slides`: what's on screen, in order: one item, or two photos that share the screen
  (with the `pair` layout, photos whose orientation is the opposite of the frame's:
  portrait ones, unless `orientation` is portrait). A photo lasts `interval` seconds, a
  video as long as it plays (up to 5 minutes; 60 seconds when ffprobe can't tell).
  With `shuffle`, the order is the same for every card and stays put as photos come
  and go.
- `start`, `paused_at` (seconds since the epoch): at time t the slideshow is
  `(t - start) mod total` seconds in, where `total` adds up the slides' `seconds`.
  While paused (`paused_at` not null), it stays where it was at `paused_at`.
- `now`: the server's clock when it answered, to correct the screen's. It's left out
  of the `ETag`, so a playlist that hasn't changed still gets a 304.

### `GET /api/v1/frames/<id>/media/<name>`

One of the playlist's files. It takes `Range` requests (206 with `Content-Range`),
which videos need, and has an `ETag` and `Last-Modified`. 404 for a file that isn't
there (a sync may just have removed it), 409 `no_slideshow` as above.

Both need the API token or the password like the rest of the API; the frame's
slideshow key isn't used.

### `GET /static/slideshow-engine.js`

The slideshow engine, an ES module (`export { start }`), described in
[slideshow-engine.md](slideshow-engine.md). Not under `/api/v1` and open without a
password, like the web UI's other static files. Add `?v=<page_version>` from the
playlist so a cache keeps one copy per engine version.

### `GET /api/v1/frames/<id>/kiosk`

```json
{"kiosk": false, "profile": null,
 "job": {"action": "setup", "step": "Installing the agent", "pct": 50, "done": false}}
```

`job` is null when nothing has run since the server started. When done, it has
`result` (a sentence) or `error`. Opening the frame's page in the web UI clears a
finished job, so `kiosk` is the lasting answer.

## Changing

### `PATCH /api/v1/frames/<id>`

```json
{"name": "Kitchen", "address": "192.168.1.51", "settings": {"display_interval": 20, "display_shuffle": false, "screen_schedule": null}}
```

Every field is optional. `settings` takes strings as the web UI stores them; numbers
and true or false work too. `null` or `""` goes back to the server's default. Values
are checked as on the frame's page, and nothing is saved if one is invalid (400).
Returns the frame.

`screen_brightness` sets a kiosk frame's brightness, from 1 to 100 (percent); `null`
makes it automatic. Every PATCH that includes it makes the frame apply it again, even
when it's the value it already has, so `null` turns automatic brightness back on after
someone fixed the brightness on the frame. Agents before 0.5.0 ignore it.

### `PUT /api/v1/frames/<id>/screen` and `DELETE …/screen`

```json
{"on": false, "until": 1764730000}
```

`PUT` turns the screen on or off, whatever the schedule and room light, until `until`
(a Unix time). Without `until`, or with `null`, it lasts until the schedule next
switches the screen on or off; with no schedule, or while not following it (below),
until it's released. A touch still wakes a screen turned off for 5 minutes. A new one
replaces the one before. `DELETE` releases it: back to the schedule, or while not
following it, the screen stays as it is. Both return the frame; the frame picks the
change up within a few seconds.

Frames without an agent get a 409 `no_agent`, and frames whose agent is older than
0.5.0 a 409 `agent_too_old` (see `screen.hand_control`). An `until` that has passed
gets a 400 `invalid`.

### `PUT /api/v1/frames/<id>/screen/schedule`

```json
{"follow": false}
```

`false`: the frame ignores the night schedule and the dark room until it's turned back
on. The screen stays exactly as it is now (any earlier on or off is released, so it
can't switch a screen someone has woken since); turning it on or off then lasts until
it's released. `true`: the schedule and the room light decide again at once, and any
screen turned on or off is released. It's kept across restarts (`screen.follow_schedule`). Returns
the frame, with the same errors as `PUT …/screen`.

### `POST /api/v1/frames/<id>/slideshow`

```json
{"action": "pause"}
```

`action` is one of:

- `pause`: the slideshow stops moving on, and a video stands still, until `play`. The
  server keeps the pause, so it lasts across reboots of the frame. Pausing a paused
  slideshow changes nothing.
- `play`: it goes on.
- `next`, `previous`: one photo on or back. A paused slideshow moves and stays paused.

On a Home Assistant frame they move its timeline, so every card showing it follows:
`next` and `previous` go to the start of the next or previous slide.
  Each is done once; one the frame doesn't pick up within a minute (it's offline) is
  dropped.

Returns 202 `{"requested": true}`; the frame acts within a few seconds, and `slideshow`
shows the result once it reports. 409 `no_control` for frames where
`slideshow.control` is false, 400 `bad_request` for another action. The screen being off
also stops the slideshow, separately: playing doesn't turn the screen on (see `PUT
…/screen`).

### `POST /api/v1/frames/<id>/albums`

`{"album": "<album id>", "show": true}` shows one album or hides it, and
`{"every": true}` shows every album. `{"every": false}` lists every current album,
so later ones aren't added. As in the web UI, hiding a frame's only album gives a
409, as does turning albums off while the source can't be asked. Returns the frame.

### `PUT /api/v1/frames/<id>/albums`

Sets the frame's whole album list in one change: `{"albums": ["<album id>", …]}`
shows exactly those, in that order, and `{"every": true}` shows every album. Albums
new to the frame are copied to it in a minute or two. 400 for an empty list, 404 for
an album the frame can't pick, and 409 when the list has an album reframe can't check
because the photo source couldn't be asked. Returns the frame.

### `POST /api/v1/frames`

```json
{"kind": "kiosk", "name": "Kitchen", "address": "192.168.1.50"}
```

`kind`: `kiosk` (a Cozyla frame, set up as a kiosk straight away; needs `address`),
`web` (a browser slideshow), `ha` (a Home Assistant card) or `folder` (needs
`folder`). `albums` (optional, any kind): `["<album id>", …]`, the albums it shows,
checked as in `PUT …/albums` (400 for an empty list, 404 for an unknown album, 409
when the source can't be asked), and nothing is added when they're wrong. Without it
the frame shows every album. Its photos are copied in a minute or two, by a sync of just
that frame, even when automatic syncs are off. Returns 201
with the frame and a `Location` header. For a kiosk, the setup takes a minute or two; poll
`GET /api/v1/frames/<id>/kiosk` about once a second until `job.done`. If the setup
fails, the frame stays added and can be set up again with `kiosk/provision`.

Adding a kiosk needs the address frames use to reach this server. That's the
"Address frames use to reach this server" setting, or else the address the request
was sent to. A request sent to `localhost` gets a 400.

### `DELETE /api/v1/frames/<id>`

204. A kiosk frame must be restored first (`kiosk/deprovision`), or it gets a 409
with the code `kiosk`.

### `POST /api/v1/frames/<id>/kiosk/provision` and `…/kiosk/deprovision`

Set the frame up as a kiosk again (this also updates its kiosk settings), or restore
it to how it was before. Cozyla frames only. Returns 202 with `{"job": …}`, the same
job as `GET …/kiosk`. If a job is already running for the frame, you get that one.

### `POST /api/v1/frames/<id>/viewers`

```json
{"viewer": "c-7f3a2b", "showing": {"id": "AF1Qip….1280.jpg", "kind": "photo", "since": 1764700080}}
```

A Home Assistant card checks in while it shows the frame: about once a minute, and
when a new photo comes on screen (at most every 10 s). `viewer` is the card's own id,
1 to 64 letters, digits, `-` or `_`; `showing` is what it shows (as in `slideshow.showing`,
without `url`), or null. 204. A card counts in `viewers` for 3 minutes after its last
check-in. The server keeps check-ins in memory, so after a restart a frame is "Not on
screen" until its cards next check in. 409 `not_ha` for other frames, 400 for a bad
body.

## Actions

| Request | Reply |
|---|---|
| `POST /api/v1/sync` | 202 `{"started": true}`. Syncs every album. `{"album": "<id>"}` syncs one album. 409 `busy` while a sync runs. |
| `POST /api/v1/frames/<id>/screenshot` | 202. The agent sends one within a few seconds, or within about a minute with agents before 0.5.0; watch `screenshot.at`. |
| `POST /api/v1/frames/<id>/reboot` | 202. The frame reboots within a few seconds, or at its next report with agents before 0.5.0. |
| `POST /api/v1/frames/<id>/check` | 200 `{"ok": true, "info": {…}}` or `{"ok": false, "error": "…"}`: whether the server can reach the frame. |
| `POST /api/v1/updates/agent` | 200 `{"approved": "0.4.6"}`: kiosk frames update to the newer agent. 409 `no_update` if there's none, or it needs a newer server. |

Screenshots and reboots need the frame's agent, so they're for kiosk frames only
(409 `no_agent` otherwise).
