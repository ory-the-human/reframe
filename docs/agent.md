# The frame agent

A small Android app of ours that runs on each kiosk frame, so the frame looks
after itself. adb is only for setting the frame up and for recovery: the frames'
adb hangs now and then until the frame is power-cycled.

**Status:** the server side is done (settings, the two endpoints below, the health
pages and CLI). The app (`agent/`) runs the screen schedule, dark-room sleep, the
owner's screen control and brightness, slideshow control, the clock, the watchdog and health
reports, and kiosk setup installs it.

## Building and releasing

`agent/build.sh` builds the APK without Gradle (JDK 17, Android SDK platform 34 and
build-tools 34.0.0). The server downloads the release pinned in
`src/reframe/frames/kiosk.py` when it sets up a kiosk, like it does Webview Kiosk. To
try a local build, set `AGENT_APK` to the APK's path.

To release:

1. Bump `versionName` and `versionCode` in `agent/AndroidManifest.xml`, set its
   `reframe.min_server` meta-data to the oldest server version the release works
   with, and merge.
2. Push the tag `agent-v<versionName>` from main. The `Agent release` workflow checks
   the tag matches `versionName`, builds and signs the APK, publishes the GitHub
   release with `reframe-agent-<version>.apk` (notes: `sha256: …` and
   `min_server: …`) and opens the PR "Pin agent release
   <version>", which updates the three `AGENT_*` pins in `kiosk.py`. It then starts
   the `Tests` workflow on that PR, since a PR opened by a workflow doesn't start it.
3. Review and merge that PR once the tests pass. That is what makes frames update by default; servers
   can also take a release before their pin does (see Updates).

Fallback without CI: `agent/release.sh` builds the release and writes the pins into
`kiosk.py`; upload the APK to a release tagged `agent-v<version>` under the same name,
then commit `kiosk.py`. Put the two lines `release.sh` prints into the release
notes, or servers won't offer the release (no `min_server`).

Sign every release with the same key (`private/agent.keystore`, git-ignored, or
`$AGENT_KEYSTORE`): Android only installs an update signed like the installed app.
Keep a backup of it. CI gets it from the repository secrets `AGENT_KEYSTORE_B64`
(base64 of the keystore) and `AGENT_KEYSTORE_PASSWORD`. `build.sh` only creates a key
when `$AGENT_KEYSTORE` is unset, so a missing key in CI fails the build.

## What it does

- **Screen:** turns the screen off and on following the frame's schedule and the
  room light (below), on the frame itself, also while the server is off. From agent
  0.5.0 the owner can also turn it on or off, stop it following the schedule and set
  its brightness (see "Screen control and pings").
- **Pings:** from agent 0.5.0 it listens on port 1993 for the server's ping and checks
  in at once, so changes, screenshots and reboots arrive within a second or two
  (see "Screen control and pings").
- **Watchdog:** checks every 30 s, on its own thread, and puts back:
  - the packages in `keep_disabled` (the frame's own app, on a Cozyla `com.cozyla.frame`), if they're turned on;
  - the agent and the kiosk on the firmware's keep-alive list (`keep_alive_setting`);
  - the kiosk's settings file, when a value differs from `kiosk.settings` for
    2 minutes (setup rewrites it too). It stops the kiosk, rewrites only those
    values (the password and anything else stay) and opens it again;
  - the kiosk in front, when another app has had the screen for 5 minutes while
    it's on. Going back to the kiosk sooner ends the wait;
  - the slideshow running (from agent 0.4.4), below;
  - adb, by restarting adbd when it's stuck (below);
  - adb closed: 2 minutes after power-on, once nothing is connected, it turns
    network adb off (`setprop service.adb.tcp.port -1` and restarts adbd), when
    the config's `close_adb` allows it. The Cozyla's `/init.sun8i.rc` sets the
    port to 5555 at every boot, so power-cycling opens it again for the next
    2 minutes, whatever the agent does; it stays open while someone is connected.
    Kiosk setup checks for that line and sends `close_adb: false` when it can't
    find it, so a frame that doesn't reopen adb at boot isn't locked out. The
    server disconnects after each adb job so it doesn't hold it open. Reports say
    whether adb is on, in use or off.

  Each check that depends on the Android version (the app in front, the latest
  crash, adb's port, closing and restarting adbd) lives in `AndroidVersion.java`,
  chosen by `Build.VERSION.SDK_INT`. Only Android 6 (SDK 23) is implemented; on
  any other version those checks answer "unknown" and the watchdog leaves them
  alone.

  Each fix goes into the next report. Tested by breaking each one on the frame.
- **Clock:** sets the frame's clock from the server's, since nothing else does on
  a kiosk frame.
- **Health:** reports temperatures, CPU load, memory, storage, uptime and the
  screen's state and size once a minute.
- **Local slideshow:** keeps a copy of the frame's photos and plays the slideshow
  from the frame itself, so it keeps going while the server is off (below). From agent
  0.5.0 it reports what's on screen, and the owner can pause it and move it on or back
  (see "Slideshow control").
- **Settings on the frame:** a small panel on the slideshow for the interval, sound
  and Wi-Fi (below).
- **Screenshots:** sends a picture of the screen when asked from the frame's page (below).
- **Reboot:** reboots the frame when asked from the frame's page (below).

It runs as a foreground service. The firmware drops `BOOT_COMPLETED` for apps it
doesn't list, so the agent also starts when Wi-Fi connects (about 15 s after boot)
and after it's updated. Kiosk setup installs it, adds it and the kiosk to the
firmware's keep-alive list (below), sets the clock and starts it; restoring removes
it and puts the list back.

### Slideshow check

The slideshow page asks the agent for something every 2 s (`/screen`, `/playlist`, media).
From agent 0.4.4 the watchdog notices when that stops while the slideshow should be playing:
the kiosk plays the local copy (its home URL is 127.0.0.1 and its settings file matches), the
agent has a copy, the screen is on, the kiosk is in front and the agent has been up 90 s. The
page's own address (`/show/<key>`) doesn't count, since the kiosk's waiting page probes it.

- **No request for 60 s:** the agent takes a screenshot (sent like the "Take a screenshot"
  one), notes the app in front and the latest app crash from Android's dropbox
  (`dumpsys dropbox --print data_app_crash`, only from the last hour, trimmed), reports it all
  as a watchdog fix (the crash as the fix's `detail`), and restarts the kiosk.
- **Still nothing 2 minutes later:** it reboots the frame. The first reboot is at once; each
  next one waits until the frame has been up 1 h, 1 h, 2 h, 3 h, 5 h, 8 h, 13 h, 21 h, then
  24 h (uptime, since the clock is wrong after a boot until the server sets it). Until then it
  records that it held off, and tries a kiosk restart again when a reboot is allowed. The count
  (`watchdog_reboots` in the agent's prefs) survives reboots and goes back to 0 after 24 h
  without a stall. Fixes that couldn't be sent before the reboot are sent after it.
- Webview Kiosk's own settings open on the frame for over a minute may count as a stall,
  if the hidden page stops asking.

## Talking to the server

The agent calls the server. The server only ever pings it, from agent 0.5.0, to
make it call sooner (see "Screen control and pings"). Every request
carries the frame's agent key: `Authorization: Bearer <key>`. The key is written
onto the frame at setup (`reframe agent FRAME` shows it, and the config, for
testing by hand). A wrong or missing key gets `401`.

### `GET /agent/v1/config`

```json
{
  "api": 1,
  "frame": {"id": "f-369523", "name": "Living room"},
  "screen": {
    "schedule": {"off": "23:00", "on": "07:00"},
    "dark": true, "dark_lux": 5, "dark_seconds": 30
  },
  "report_seconds": 60,
  "kiosk": {
    "package": "uk.nktnet.webviewkiosk",
    "home_url": "http://192.168.1.10:1992/show/…",
    "settings": {"web_content.home_url": "…", "device.keep_screen_on": true}
  },
  "keep_disabled": ["com.cozyla.frame"],
  "keep_alive_setting": "kill_background_services_list",
  "close_adb": true,
  "version": "e92e139b02e6"
}
```

- `schedule` is `null` for always on. Times are the frame's local time; an `off`
  later than `on` spans midnight.
- `dark`: turn the screen off after the room has been below `dark_lux` for
  `dark_seconds`, and back on when it's lit again. Outside the schedule's hours the
  screen stays off whatever the light. A touch turns it on for 5 minutes at any time.
- `hold`, `follow_schedule`, `brightness` and `brightness_seq` (from server 0.1.9): see
  "Screen control and pings".
- `slideshow` (from server 0.1.9): `{"paused": false}`; see "Slideshow control".
- `kiosk.settings` are the kiosk's `shared_prefs/user_settings.xml` keys and values
  (without its password); `kiosk` is `null` when the frame isn't a kiosk.
- `keep_disabled`, `keep_alive_setting` and `close_adb` come from the frame's
  profile and what setup found on it (`src/reframe/frames/profiles.py`):
  - `keep_alive_setting`: the Android system setting the firmware reads as a
    comma-separated list of apps not to kill in the background (Allwinner's
    `kill_background_services_list` on the Cozyla), or `null` for none.
  - `close_adb`: whether the agent may turn network adb off 2 minutes after
    power-on. `false` when setup couldn't confirm the firmware opens it again at
    boot.
  - Servers before 0.1.8 don't send these two; the agent then uses the Cozyla's
    values (the setting above, and closing adb), so any agent works with any
    server.
- The agent keeps the last config it got and uses it while the server is down.

### `POST /agent/v1/report`

Once every `report_seconds`, as JSON, at most 64 KB. Every field is optional.

```json
{
  "agent_version": "0.1.0",
  "config_version": "e92e139b02e6",
  "uptime_seconds": 86400,
  "time": "2026-11-24T21:03:00-05:00",
  "timezone": "America/New_York",
  "temperatures": {"cpu": 52.1},
  "load": [0.42, 0.35, 0.30],
  "cpus": 4,
  "memory": {"total_kb": 1015808, "available_kb": 420000},
  "storage": {"total_kb": 5200000, "free_kb": 3100000},
  "screen": {"on": true, "why": "schedule", "hold": null, "hold_ended": null, "lux": 40, "brightness": 180,
             "width": 800, "height": 1280},
  "slideshow": {"showing": {"id": "AF1Qip….1280.jpg", "kind": "photo", "since": 1795000000}, "paused": false},
  "foreground": "uk.nktnet.webviewkiosk",
  "fixes": [{"at": 1795000000, "what": "Turned the Cozyla app off again"}],
  "local_port": 1992,
  "events_port": 1993,
  "ip": "192.168.1.50"
}
```

- `temperatures` in °C, by sensor name. `screen.why`: what decided the screen's
  state (`schedule`, `dark`, `touch`, `on`, and from agent 0.5.0 `hold` and `manual`).
  `screen.hold` and `screen.hold_ended` (from agent 0.5.0): the hold being applied and
  the config's hold once it has ended, or `null`; see "Screen control and pings".
  `screen.brightness` is the raw system value (0–255), and `screen.brightness_mode`
  (from agent 0.5.0) `auto` or `fixed`. `screen.width` and `screen.height` are
  the panel's size in pixels, with the status and navigation bars
  (`Display.getRealMetrics`), in the screen's current rotation; from the agent release
  after 0.4.4. The server fits photos and videos to the longer side unless the frame's
  "Photo size" is set, and ignores sizes that aren't whole numbers from 100 to 16384.
  `fixes` are only those since the last
  report; `at` is a Unix time. A fix may have `detail` (text, kept up to 2000
  characters), shown folded under it on the frame's page.
- `local_port`: sent once the agent can serve the slideshow itself (below).
- `events_port`: sent once the agent listens for the server's ping (from agent 0.5.0;
  see "Screen control and pings").
- `slideshow` (from agent 0.5.0): what the slideshow page shows; see "Slideshow control".
- `ip`: the frame's Wi-Fi IPv4 address (from agent 0.4.2). The server keeps the frame's adb
  address current from it, keeping the port (default 5555).
- The reply is `{"ok": true, "config_version": "…"}`. When that differs from the
  agent's, it fetches the config again, so settings changes arrive within a minute.
  It has `"screenshot": true` when a screenshot was asked for, `"reboot": true`
  when a reboot was (below), and `slideshow_actions` when the owner asked for the next or
  previous photo (see "Slideshow control").

The server keeps the latest report, 12 hours of history (temperature, load, memory,
screen; at most one sample every 50 s, since reports come more often while things
change) and the last 50 fixes per frame in `/data/agents/<frame id>.json`. A frame
counts as offline after 3 minutes without a report.

## Screen control and pings (agent 0.5.0, server 0.1.9)

The owner can turn a kiosk frame's screen on or off, stop it following the schedule,
and set its brightness or make it automatic, from the frame's page, the JSON API or
Home Assistant. Changes, screenshots and reboots
reach the frame within a second or two, because the server pings it.

### The ping: `POST http://<frame ip>:1993/v1/poke`

- The agent listens on port 1993 on all interfaces. This is a separate listener from the
  local slideshow, which stays on `127.0.0.1`. It answers `POST /v1/poke` with `204` and
  everything else with `404`. It reads and ignores a body of up to 1 KB, and closes the
  connection after one request.
- A poke means "check in now": the agent sends its report at once, and runs a copy
  round of the local slideshow. The report's reply brings a new `config_version`, a
  screenshot request or a reboot, as it does every minute.
- The agent also checks in again, within the same rate limit, after any check-in that
  brought a new config (that report still had the old state), and whenever the screen's
  state differs from the last report: it turned on or off, its `why` changed (a touch, the
  dark, the schedule), a hold started or ended, or the brightness changed; and whenever
  the slideshow's state differs (what it shows, or its pause; see "Slideshow control").
  So the server sees the result of a change within a few seconds, wherever it came from.
  Only the server's ping and a new config also start a copy round; the agent's own
  changes don't.
- **Rate limit:** at most one check-in every 2 seconds. Pokes that arrive in that window
  lead to a single check-in when it ends.
- **No authentication:** a forged poke can only cause a check-in with the server the
  agent already trusts, using its own key.
- The agent reports `"events_port": 1993` once it's listening. The server pings only
  frames that report it, at the `ip` they report, with a 2-second timeout and no retry.
  A failed ping costs nothing: the frame still checks in every `report_seconds`.
- **When the server pings:** after
  - any change to the frame's config: its settings, the server-wide defaults, a hold,
    a pause, or anything else that changes `version`;
  - a screenshot, reboot, next or previous request;
  - a sync that changed the frame's files.

  Pings to one frame within 300 ms are merged into one.

### In the config: `screen.hold`, `screen.follow_schedule` and `screen.brightness`

```json
"screen": {
  "schedule": {"off": "23:00", "on": "07:00"},
  "dark": true, "dark_lux": 5, "dark_seconds": 30,
  "hold": {"id": "h-5f2a9c", "on": false, "until": null},
  "follow_schedule": true,
  "brightness": 80, "brightness_seq": 3
}
```

- `hold` is `null` when there's none. Turning the screen on or off lasts until the
  schedule next switches: while a hold lasts, the screen is on or off as it says,
  whatever the schedule and room light. A touch still wakes a screen turned off, for
  the usual 5 minutes.
  - `until` is a Unix time, or `null` for "until the schedule next switches": the hold
    ends at the first switch of the schedule (to its on or off hours) after the agent
    first saw this hold. With no schedule, or while not following it, a `null` hold
    lasts until it's removed.
  - The agent remembers the ids of holds that have ended, across restarts, and never
    applies one again. It reports the end (below), and the server then removes the hold.
  - A new hold has a new `id`. Setting the same state again makes a new hold.
- `follow_schedule` (missing means `true`): `false` means the frame ignores the night
  schedule and the dark room until the owner turns it back on. The screen stays as it
  is: with no hold the agent doesn't switch it at all, and a hold applies with no end at
  schedule switches (an `until` time still ends it). When it goes back to `true`, the
  agent decides from the schedule and the room light at once. The server removes any
  hold in the same change either way: following, so the schedule decides; not
  following, so the screen stays as it is right now (an earlier "off" doesn't switch a
  screen someone has woken since).
- `brightness`: 1–100 percent of the panel's range, or `null` for automatic brightness
  (Android's own, which follows the room's light). The agent applies it at start and
  whenever the value or `brightness_seq` changes. `brightness_seq` goes up with every
  API change of the setting, even to the value it already has, so the owner can apply
  it again.
- **Changes made on the frame become the setting.** When someone sets the brightness on
  the frame, on its settings panel or with Android's own controls (switching automatic
  on or off, or moving the level while it's fixed; the level moving by itself in
  automatic doesn't count), the agent keeps it and sends it to the server with the
  panel's settings (`POST /agent/v1/display` with `brightness`: a percent, or `null`
  for automatic). A change with Android's controls counts once it has been steady for
  2 seconds. Until the config carries the new value (at most 2 minutes), the agent
  doesn't put the old one back, unless `brightness_seq` changes meanwhile: an explicit
  change from reframe or Home Assistant wins. So the frame, reframe and Home Assistant
  always show the same brightness.
- Agents before 0.5.0 ignore all of these. The server offers screen control only for
  frames whose agent reports 0.5.0 or later.

### In the report

```json
"screen": {"on": false, "why": "hold", "hold": "h-5f2a9c", "hold_ended": null, "brightness": 204,
           "brightness_mode": "fixed", …},
"events_port": 1993
```

- `why` can now also be `hold`, and `manual`: not following the schedule, with no hold.
- `hold` is the id of the hold being applied, or `null`.
- `hold_ended` is the id of a hold that has ended, sent in every report until the config
  no longer has it.
- `brightness` stays the raw system value (0–255). `brightness_mode` is `auto` or
  `fixed` (Android's `screen_brightness_mode` 1 or 0), left out if the agent can't read it.
- `brightness_level`: in automatic only, the screen's real level in percent, read as
  root from the backlight (`/sys/class/backlight/*`), else the LCD's LED
  (`/sys/class/leds/lcd-backlight`), else the level automatic brightness picked
  (`mScreenAutoBrightness` in `dumpsys display`, 0–255). `brightness_level_from` says
  which: `backlight`, `leds` or `display`.
  Android doesn't write the level automatic brightness picks to the setting, so
  `brightness` keeps an old value then. Left out when there's no backlight to read. It's
  read with each report, so it can be up to a minute old, and changes in it don't make
  the agent check in.

### On the server

- A frame has at most one hold. Setting one replaces it. It's removed when the owner
  goes back to the schedule or turns following the schedule back on, when the agent
  reports it ended, or when `until` has passed.
- `follow_schedule` is kept in the frame's record, like the hold, so it lasts across
  restarts. A frame saved before it follows the schedule.
- `screen_brightness` is a kiosk-only frame setting: a number from 1 to 100, or empty
  for automatic. Every `PATCH /api/v1/frames/<id>` that includes it adds one to the
  frame's `brightness_seq` (kept in the frame's record).
- Details of the server's side:
  - Screen control is offered when the latest report's `agent_version` starts with a
    version of 0.5.0 or later (`0.5.0`, `0.5.1-dev`). A local build must report such a
    version too.
  - `until` is stored as whole seconds. The server removes a hold whose `until` has
    passed when it builds a config or gets a report; the agent ends it at `until` by
    itself.
  - `hold_ended` removes the hold only when it's the current hold's id. Others are
    ignored.
  - The ping is `POST /v1/poke` with an empty body. The server ignores the reply.
    It uses the latest report's `ip` (IPv4) and `events_port` (a whole number from 1
    to 65535), so reports must keep sending both.
  - "Its settings" includes the slideshow settings (`/agent/v1/slideshow`'s `display`),
    which aren't in the config.
  - The server doesn't ping after the agent's own calls: reports, and settings
    changed on the frame (`/agent/v1/display`).

### On the frame

How agent 0.5.0 fills in what the above leaves open:

- **Pings:** pokes are handled one at a time, with a 2-second socket timeout and at most
  8 KB of headers. The 2-second window counts from the start of the last check-in,
  including the regular one, and a poke's check-in also restarts the `report_seconds`
  wait. The copy round starts at once, or right after the one running. If the listener
  fails, it listens again 5 s later (also while the port is taken), and the report leaves
  out `events_port` until it does.
- **A hold until the schedule switches:** when the agent first sees a hold, it saves its
  id and the time (wall clock), so a restart doesn't move its end. The end is the first
  time after that at which the local time reaches the schedule's `off` or `on`, worked
  out from the schedule in the current config: a schedule changed meanwhile moves it,
  and one whose switch already passed ends the hold at once. Before the clock has been
  set since boot (earlier than 2024), the agent applies holds but neither starts one's
  wait nor ends one.
- **Switching:** a hold starting, ending or being removed switches the screen to what it
  now should be, even if a change made on the frame made it differ; except while not
  following the schedule, when a hold ending leaves the screen as it is. Following the
  schedule again also switches the screen to what it should be. The room light is
  watched also while not following, so a room that has been dark long enough turns the
  screen off at once. A new hold also
  ends a touch's 5 minutes from before it.
- **Ended holds:** the last 20 ids are kept in the agent's prefs (`holds_ended`). The
  report's `hold_ended` is the config's hold when it's one of them.
- **Brightness:** the percent maps to `round(percent × 255 / 100)` (80 → 204). The agent
  sets `screen_brightness_mode` 0 and `screen_brightness` with `settings put system`
  as root, like its other system settings; for `null` it sets `screen_brightness_mode`
  1 and leaves the value alone. It does this at start (once it has a config) and
  whenever the value or `brightness_seq` changes, retrying a failed write after a
  minute.

## Slideshow control (agent 0.5.0, server 0.1.9)

The frame says what its slideshow shows, and the owner can pause it, play it again and
move it to the next or previous photo, from the frame's page, the JSON API or Home
Assistant. Like screen control, the server offers this only for kiosk frames whose agent
reports 0.5.0 or later, and the ping makes it take effect within a few seconds.

### In the config: `slideshow.paused`

```json
"slideshow": {"paused": true}
```

- The owner's pause. The server keeps it (`paused` in the frame's record), so it lasts
  across reboots of the frame until the owner plays the slideshow again. Changing it
  changes the config's `version`, so the ping brings it.
- While paused, the page doesn't move on by itself and a video stands still. Swipes on
  the frame, and next and previous from the owner, still move it, and it stays paused.
- It's apart from the screen being off: the page also stands still while the screen is
  off, as before, and goes on when it's back on only if the owner hasn't paused it.
- Agents before 0.5.0 ignore it.

### In the report reply: `slideshow_actions`

```json
{"ok": true, "config_version": "…", "slideshow_actions": [{"id": "a-3f9c01", "action": "next"}]}
```

- Each next or previous the owner asked for since the last report, oldest first:
  `action` is `next` or `previous`. The server gives each one out once and then forgets
  it, like screenshots and reboots, and drops one the frame hasn't checked in for within
  60 s. It keeps at most 10.
- The agent keeps the last 50 ids and ignores one it has had. It hands each one to the
  page once, at the page's next poll, and drops one the page hasn't fetched within 30 s.

### In the report: `slideshow`

```json
"slideshow": {"showing": {"id": "AF1Qip….1280.jpg", "kind": "photo", "since": 1795000000}, "paused": true}
```

- `showing`: what's on screen, as the page last said, or `null` before it has.
  - `id` is the file's name in the playlist (`items[].name`). With two photos side by
    side, it's the first.
  - `kind` is `photo` or `video`.
  - `since` is when it came on screen (Unix time), as the page says; the agent's own
    time if the page's is before 2024. The same `id` keeps its `since`.
- `paused`: whether the page is paused by the owner, as it last said; `null` before it
  has. The server's view shows its own `paused` (the owner's choice), not this.
- A change of `paused` makes the agent check in (within the 2-second limit), and so
  does the item that comes on screen within 15 s of a next or previous. A photo changing
  by itself doesn't: the next minute's report carries it, so `showing` can be up to a
  minute old.

### Between the page and the agent: `POST /show/<key>/screen`

The page's 2-second poll (above, "Screen off") is a POST from agent 0.5.0, and the page
also sends it at once when a new photo comes on screen and when its pause changes:

```json
{"showing": {"id": "AF1Qip….1280.jpg", "kind": "photo", "since": 1795000000}, "paused": false}
```

The agent answers

```json
{"on": true, "paused": true, "actions": [{"id": "a-3f9c01", "action": "next"}]}
```

`paused` is the config's, and `actions` are the nexts and previouses not yet handed to
the page. The page does each id once. Older agents answer the POST as they did the GET
(`{"on": …}`), so a new page works with them, without control. In a browser the page
doesn't poll at all.

### On the server

- The image on screen (`GET /api/v1/frames/<id>/showing`, docs/api.md) is made from the
  server's own copy of the file in `/data/frames/<frame id>/`: a JPEG at most 1280 px on
  its longer side, and for a video a still from 1 s in (by ffmpeg), kept in
  `/data/thumbs/`. The frame uploads nothing.
- The next and previous waiting for a frame are in `/data/agents/<frame id>-slideshow-actions.json`.

## Local slideshow

From agent 0.3.0 the kiosk plays the slideshow from the agent on
`http://127.0.0.1:1992/show/<key>`, with the server's URL layout, so the page is the
same `slideshow.html`. The page carries the slideshow engine
([slideshow-engine.md](slideshow-engine.md)) inline, as a classic script, so the
agent's copy needs nothing else from the server. Photos and videos keep playing while the server is off, with
the last display settings and dates.

- **Copy:** once a minute, and when the server pings (from agent 0.5.0), on its own thread, the agent fetches
  `GET /agent/v1/slideshow`: the playlist `/show/<key>/playlist` gives
  (`display`, `items` with `name`, `type`, `taken`) plus the rendered page as `page`.
  It saves that as `files/slideshow.json`, deletes files no longer listed and downloads
  missing ones from `GET /agent/v1/media/<name>`, each to `<name>.part` and then renamed,
  so a half file is never shown. Files are in `/data/data/app.reframe.agent/files/media/`.
  A failed download ends the round; the next one carries on.
- **Serving:** a small HTTP server on 127.0.0.1 only: `/show/<key>` (the page),
  `/show/<key>/playlist` (only files already on the frame, so new photos appear as
  they arrive) and `/show/<key>/media/<name>`, with byte ranges (`206`), which the
  WebView's video needs. The key isn't checked: only apps on the frame can connect.
- **Switch-over:** once the agent has a copy, its reports carry `"local_port": 1992`.
  The server then gives `http://127.0.0.1:1992/show/<key>` as the kiosk's home URL in
  the config, and the watchdog rewrites the kiosk's settings (2 minutes later) and
  reopens it. Agents that don't send `local_port` keep the server's URL. The frame's
  page shows which one the kiosk uses. "Update kiosk settings" writes the server's URL;
  the watchdog moves it back 2 minutes later.
- **Starting up:** Webview Kiosk opens at boot about 20 s before the agent runs, so the
  kiosk's home URL isn't the slideshow itself but a small dark "Starting…" page, a
  `data:text/html;base64,…` URL that the server builds around the slideshow's address
  (`kiosk.waiting_url`). It asks that address every 2 s (`fetch`, `no-cors`) and opens it
  as soon as anything answers: the agent's copy, or the server for frames without one.
  After a minute it adds a line on what it's waiting for. The kiosk retries a page that
  failed to load every 10 s. Until the agent has a copy (from 0.4.4), it answers the
  page with its own "Starting…" page that reloads itself, not a 404, which the kiosk
  never retries. The agent starts its local server first and keeps trying if the port
  is taken.
- **Page updates:** the playlist carries `page_version`, a hash of `slideshow.html`.
  An open page whose version differs reloads at its next photo (once per version), so
  a new page reaches frames and browsers within a minute or two, without a reboot.
  Agents before 0.4.0 don't pass it on, and pages from before it don't check it.
- **Screen off:** the page asks the agent every 2 s (`GET /show/<key>/screen`,
  `{"on": false}`) and pauses while the screen is off. A playing video stops and a
  photo takes its place, so no sound plays in the dark or at once when the screen
  comes back on; the slideshow carries on from that photo. From agent 0.4.1; older
  agents answer 404 and the page keeps going as before. From agent 0.5.0 the poll is a
  POST that also carries the owner's pause and next and previous (see "Slideshow control").

## Settings on the frame

From agent 0.4.0, tapping the slideshow shows a gear for 15 s; it opens a panel with
seconds per photo (− / + in steps of 5, from 5 to 300), videos' sound on or off, the
volume, and **Wi-Fi**. Anyone at the frame can use it. It closes after 45 s
without a touch. The gear only shows when the agent serves the page (its playlist has
`"agent": true`), not in a browser or on older agents. When the playlist has
`update` (from agent 0.4.2), a down arrow with a red dot shows next to the gear;
tapping it says to go to the reframe server at that address to update.

- **Applying:** the page posts the change to the agent (`POST /show/<key>/settings`,
  e.g. `{"interval": 20}`). The agent puts it in its copy of the display settings, so
  the page and the playlist have it at once, and sets Android's media volume
  (`AudioManager`, `STREAM_MUSIC`) when sound is on. With sound off the page mutes
  videos and the volume is left alone. Webview Kiosk plays sound without a tap since
  setup sets `web_engine.media_playback_requires_user_gesture` to false.
- **To the server:** unsent changes are kept in the agent's prefs. At the start of each
  copy round (once a minute) the agent sends them to `POST /agent/v1/display`
  (`{"interval": 20, "sound": true, "volume": 60}`, any of them), which saves them as
  the frame's `display_interval`, `display_sound` and `display_volume`, then fetches
  the slideshow with them. While the server is off they stay on the frame and are
  sent when it's back. The frame's page shows them as Seconds per photo, Sound and
  Volume; the agent applies a volume set there within a minute.
- **Wi-Fi:** the panel lists the nearby networks (`GET /show/<key>/wifi`, refreshed
  every 5 s while open), strongest first, marking the connected and saved ones. Tapping
  one asks for its password (left empty, a saved network keeps its own) and joins it
  (`POST /show/<key>/wifi`, `{"ssid": …, "password": …}`); open networks join at
  once. It stays in the panel, and has no switch to turn Wi-Fi off. WPA and open
  networks only. Android 6 shows scan results only to apps with location, so the agent
  grants itself `ACCESS_COARSE_LOCATION` as root.
- **Who can call it:** like the rest of the local server, only apps on the frame, which
  can all be root anyway. The most one could do is change those three settings for this
  frame, or move it to another nearby network.

## Screenshots

"Take a screenshot" on the frame's page flags the frame; the reply to its next report
has `"screenshot": true` (once). The agent runs `screencap -p` as root and sends the
PNG to `POST /agent/v1/screenshot` (`image/png`, at most 8 MB). The server keeps the
latest in `/data/agents/<frame id>-screenshot.png` and shows it on the frame's page
with its time. It arrives within a minute; a screen that's off comes out black.

## Reboot

"Reboot" on the frame's page flags the frame; the reply to its next report has
`"reboot": true` (once), and the agent runs `reboot` as root. The frame restarts
within a minute and is back in about 30 s. Like any boot, it opens adb for 2 minutes,
which is a way to get adb back for setup or restore. The agent never reboots on its own.

## Updates

The agent updates itself from the server, without adb or internet. The config
names the APK frames should run:

```json
"agent": {"version": "0.3.0", "sha256": "…", "url": "/agent/v1/apk"}
```

That's the release pinned in `kiosk.py`, a newer release the owner approved (below),
or the `AGENT_APK` build (version `"local"`). When its sha256 differs from the agent's own installed APK, the agent
downloads it from `GET /agent/v1/apk` (same key; the server fetches the pinned
release once into `/data/cache`), checks the sha256 and installs it as root with
`pm install -r -d`. Android then restarts the agent. A failed version is tried
again after an hour at the earliest. Until it works, the report's `update_error`
(`"Couldn't update to 0.3.0: …"`) is shown on the frame's page. To roll back, pin
the previous release.

### Newer releases than the pin

Once a day (and 30 s after start) the server reads this repo's GitHub releases
(`GET /repos/ory-the-human/reframe/releases`, unauthenticated; setting "Check for
updates", on by default). It sends nothing else. When an `agent-v*` release is newer
than the release frames run, the General page offers it:

- **Compatible** (its notes' `min_server` is at most the running server's version):
  "Update kiosk frames" approves it. The server keeps it in `/data/updates.json` and
  serves it as the config's `agent` instead of the pin, so frames update within a
  few minutes. A server whose pin is newer serves its pin again.
- **Incompatible, or no `min_server`:** shown as "Needs reframe ≥ X" (or "a newer
  reframe") and can't be approved, by hand or automatically.
- **Update kiosk frames automatically** (off by default, on Settings and next to the
  button): the daily check approves compatible releases by itself.

The sha256 is the asset's `digest` from the GitHub API, which GitHub computes on
upload, for the asset `reframe-agent-<v>.apk` under this repo's release
`agent-v<v>`. The server and the agent both check the download against it. A pin is
reviewed in a PR; an approved release isn't. Trust then rests on GitHub's digest plus
Android's rule that an update must be signed with the installed agent's key, so a
release signed with another key won't install (with auto-update there's no person in
between). The kiosk slideshow also gets the playlist field `update` (the server's
address) while the owner has something to do: a newer server release, or a compatible
agent release waiting for approval. Agents from 0.4.2 pass it on (below).

- 0.2.0 frames can't update themselves: they get the first self-updating version
  through kiosk setup.
- Android only installs an update signed with the same key, so sign every release
  with `private/agent.keystore`. A build signed with another key fails with
  `INSTALL_FAILED_UPDATE_INCOMPATIBLE`.

## What the frame offers (checked 2026-11-24)

- **Root for apps:** the frame's `/system/xbin/su` gives root to any app's user id,
  not only to adb (tested as the kiosk app's uid). The agent uses it for the
  watchdog. It's also a security finding: any app on the frame can become root.
- **Screen:** `input keyevent 26` puts it to sleep and `input keyevent 224` wakes
  it; the kiosk is back in front after waking. There's no backlight file in `/sys`.
  Brightness is Android's own setting (auto-brightness is on).
- **Light sensor:** `pt3r850`, in lux, about one reading a second (122 lux in a lit
  room). Android stops listening to it when the screen is off, but it keeps
  reporting to the agent (which holds a wake lock), so a lit room can wake the frame. It reads 0–200 lux, so all bright rooms look
  the same. Tested: covered, the screen went off after `dark_seconds`; uncovered
  (without touching), it came back about 3 seconds after the light did.
- **Touch:** a tap wakes a screen that's fully off (Android's own wake). The agent
  takes any wake it didn't cause as a touch and keeps the screen on for 5 minutes.
- **Auto-brightness:** Android's adaptive brightness is on and dims the screen as
  soon as the room darkens, before the agent turns it off. While the config sets a
  brightness, the agent turns it off (`settings put system screen_brightness_mode 0`
  as root, then `screen_brightness`).
- **Temperatures:** `/sys/class/thermal/thermal_zone0` (`sunxi-therm`, the chip, in
  °C, 47–50 idle) and an ambient temperature sensor (`AW`).
- **Load and memory:** 2 cores, 1 GB RAM. `/proc/meminfo` has no `MemAvailable`, so
  available memory is `MemFree + Cached + Buffers`. `/data` is 25.7 GB.
- **Clock:** after a reboot the frame's clock was at 1969: network time is off
  (`auto_time` 0) and the Cozyla app, which is off on a kiosk, seems to have been
  setting it. The agent sets the clock from the server's time (the `Date` header of
  its replies), so schedules work without internet. The timezone
  (`persist.sys.timezone`) survives reboots.
- **Background manager:** Allwinner's `BackgroundManagerService` force-stops any
  app that isn't on its allow list about 2 minutes after the screen goes off, and
  refuses to start a service for an app that hasn't opened an activity. Its list
  of allowed apps is the system setting `kill_background_services_list`
  (comma-separated, read live; the setting `kill_background_services` turns the
  manager on, read at boot). Setup adds the agent and the kiosk to it.
- **adb hangs:** adbd serves one connection at a time. Any other connection is
  accepted and then left waiting, its first message unread, even from a real adb
  client. So when the connection it serves dies without closing (Wi-Fi drops, the
  host sleeps), every new one waits forever and adb says "device offline" until a
  power cycle. The watchdog reads `/proc/net/tcp`: a connection to the adb port
  still waiting with the same unread bytes 30 s later is stuck, and it restarts
  adbd (`stop adbd; start adbd`); clients reconnect on their own. With no
  connection at all it sends adb's opening message (`CNXN`) itself and restarts
  adbd after two unanswered tries. Tested with a held, unanswered connection: adbd
  restarted within a minute and the host's adb reconnected. A side effect: two
  hosts using one frame's adb at once take turns, since the second one's wait
  ends in a restart.
- **Shell tools:** the frame's `grep` crashes as it exits and its `sed` mangles the
  lines it edits, so the agent filters and edits in Java.
