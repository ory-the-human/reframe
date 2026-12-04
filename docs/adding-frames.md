# Adding support for other frames

reframe is tested only on Cozyla frames, because that's what the owner has. If you
own another brand, this page is for you: how we got into the Cozyla, what to check
on your frame, what reframe needs from it, and where the code goes.

Before you hack anything, try the two frame types that need no access to the
frame at all (see [Start without hacking](#start-without-hacking)). They may be
all you need.

## Start without hacking

- **Browser slideshow (`web`).** reframe serves a slideshow page with a secret
  link. Any screen with a browser can play it: a frame's built-in browser, a
  kiosk app, a tablet, a TV. If your frame can open a web page full screen, this
  works today. It has no screen schedule, light-sensor sleep or health reports,
  and it stops when the server is off.
- **Folder (`folder`).** reframe copies photos into a directory: a mounted
  network share, a USB drive, or a folder a DLNA server or a frame's own
  slideshow app reads from. If your frame plays photos from a network share or
  a folder you can mount, this works today.

If one of these fits, please still tell us: a short note on what worked (and
what didn't) on your frame helps the next person with the same model.

## How we got into the Cozyla

The full findings are in [cozyla-frame.md](cozyla-frame.md). In short:

1. **Finding it.** The frame doesn't announce itself. We pinged the subnet so
   the ARP table filled, then probed TCP 5555 (adb over Wi-Fi) on every host.
   The frame's MAC address prefix narrows it down.
2. **adb was open.** `adb connect <frame>:5555` worked with no prompt on the
   screen: the firmware sets `ro.adb.secure=0` and turns on adb over Wi-Fi at
   every boot. `adb shell id` showed `uid=0(root)`.
3. **What we looked at.**
   - `getprop`: model, product, Android version, build, security patch,
     `ro.serialno`, adb properties.
   - `pm list packages` and `dumpsys package <pkg>`: the vendor app
     (`com.cozyla.frame`), a factory test app, and the WebView version.
   - The vendor app's data: its database and settings in
     `/data/data/com.cozyla.frame/`, copied off with `adb pull` and read
     on a computer. We also decompiled the APK to see how it shows photos.
   - Hardware: the screen size (`wm size`), memory, storage, temperatures,
     the light sensor, and which videos play.
   - Network: what listens on the frame, and what it talks to.
4. **What we decided.** Putting our photos inside the Cozyla app didn't last:
   its cloud syncs removed them. So reframe replaces the app with a kiosk
   browser instead ([decisions.md](decisions.md), entry 7).

Safety rules we followed, and you should too:

- **Record the original state first.** Before changing anything, write down
  (or save) the installed packages, which are disabled, the home app, the
  relevant settings, and copies of any file you'll edit. Keep that record out of
  Git if it holds serials or addresses.
- **Don't touch the boot image, `/system` or partitions.** We wanted to turn on
  adb authentication, but that means editing `/default.prop` in the boot image.
  One bad flash can brick a frame you can't reflash. We left it.
- **Prefer changes Android can undo:** `pm disable` / `pm enable`, settings, app
  installs. Not deleting vendor files.
- **Know your way back before you close a door.** If you turn off adb or the
  vendor app, know how you'll get them back (a power cycle, a USB cable, a
  factory reset) and test that first.
- **Edit an app's files only while it's stopped.** The Cozyla app deleted its
  own database when we replaced it under the running app.

## Checklist for examining a new frame

### Finding a way in

Try these, roughly in order:

- **adb over Wi-Fi.** Probe port 5555 on the frame's address. Some frames leave
  it open, like the Cozyla.
- **adb over USB.** Does the frame have a USB port that works as a device (not
  only for a stick)? Connect it to a computer and run `adb devices`.
- **Developer options.** In Android's Settings, tap "Build number" seven times.
  Many frames hide Android's Settings; look for a "system settings" or "advanced"
  entry in the vendor app, or a long press somewhere.
- **The USB debugging prompt.** With authentication on, the frame shows "Allow
  USB debugging?" the first time a computer connects. Tick "Always allow". If
  the frame has no way to show or tap it, adb won't work.
- **Root.** Does `adb shell id` say `uid=0(root)`? Does `su` exist
  (`which su`, `/system/xbin/su`), and can an app use it, not only adb?
- **A browser or launcher.** Can the frame open a web page? Does it let you
  pick a different home app? Even without adb, a frame that runs a browser can
  play the `web` slideshow.
- **Sideloading.** Can you install an APK (`adb install`, a file manager, a USB
  stick)? Can you open Android's Settings → Apps from somewhere?

### What to record

| What | How (over adb) |
|---|---|
| Model and build | `getprop ro.product.model`, `ro.build.fingerprint`, `ro.build.display.id` |
| Android version | `getprop ro.build.version.release` and `ro.build.version.sdk` |
| Security patch | `getprop ro.build.version.security_patch` |
| WebView version | `dumpsys package com.google.android.webview \| grep versionName` (or the WebView package the frame uses) |
| Screen size | `wm size`, `wm density` |
| CPU ABI and chip | `getprop ro.product.cpu.abi`, `ro.board.platform`, `/proc/cpuinfo` |
| Memory and storage | `/proc/meminfo`, `df /data` |
| adb | `getprop ro.adb.secure`, `service.adb.tcp.port`, `persist.adb.tcp.port`; does it come back after a reboot? |
| Root | `id`, `which su`, and whether an app (not only adb) can run `su` |
| SELinux | `getenforce` |
| Vendor apps | `pm list packages -3`, plus system packages from the vendor |
| Home app | `cmd package resolve-activity -a android.intent.action.MAIN -c android.intent.category.HOME` (Android 7+), or press home with two launchers installed |
| Can the vendor app be disabled? | `pm disable <pkg>` as root (or `pm disable-user` without), then reboot and check it stays off |
| Boot behaviour | What starts after a power cycle? Does an app of yours get `BOOT_COMPLETED`? |
| Background killers | Does the firmware stop apps when the screen is off? Look for vendor services in `dumpsys activity services` and settings in `settings list system` / `global` |
| Screen control | Do `input keyevent 26` (sleep) and `224` (wake) work? Is there a backlight in `/sys/class/backlight`? |
| Sensors | `dumpsys sensorservice`: a light sensor, motion, proximity |
| Temperatures | `/sys/class/thermal/thermal_zone*/type` and `temp` |
| Clock | Is the time right after a reboot with no internet? (`date`, `settings get global auto_time`) |
| Video | Which codecs and sizes play in the WebView (see the Cozyla's notes on H.264, HEVC and sizes in multiples of 32) |
| Network | What listens (`netstat -ln` or `ss -ln`), what it talks to |

Save the full `getprop` output and `pm list packages -f` somewhere private.
They're useful later and quick to redact.

### What to share

When you open an issue or a PR, include the facts above, minus anything that
identifies your frame or your home: no serial numbers, IP or MAC addresses
(a MAC vendor prefix is fine), Wi-Fi names, account names or album links. Say
which commands you ran and what changed on the frame, if anything.

## What reframe needs once you're in

A Cozyla becomes a "kiosk frame": a kiosk browser plays the slideshow as the
home screen, and reframe's agent app looks after the frame. This is what
`src/reframe/frames/kiosk.py` does, in order; the frame's profile
([below](#whats-specific-to-a-frame-and-where-it-lives)) fills in the details.
A new frame needs each step to work, or a replacement for it.

1. **A root adb shell.** Provisioning stops if `id -u` isn't 0
   (`Kiosk.require_root`). Everything below assumes it.
2. **A known frame.** It reads `ro.product.model` and `ro.build.version.sdk`
   and picks the matching profile, or stops with a message pointing here. It
   checks whether the firmware turns adb back on at power-on.
3. **Record the original state** and save it in the frame's record before
   changing anything, so a half-finished setup can still be undone: whether the
   vendor app is installed and enabled, whether the kiosk and the agent were
   already installed, the kiosk's own settings file, and the keep-alive setting.
4. **Install Webview Kiosk** (pinned version and checksum, from F-Droid). It
   runs on Android 5 and later.
5. **Write the kiosk's settings** into `/data/data/uk.nktnet.webviewkiosk/shared_prefs/user_settings.xml`
   while it's stopped, owned by its uid, with `restorecon`. This needs root.
6. **Install and start the reframe agent** (`app.reframe.agent`,
   [agent.md](agent.md)). It needs Android 6 or later (`minSdkVersion` 23).
7. **Add the agent and the kiosk to the background manager's allow list**, the
   Allwinner system setting `kill_background_services_list` on the Cozyla.
   Without it, the firmware kills both soon after the screen goes off.
8. **Set the clock**, since nothing else does on a Cozyla kiosk.
9. **Disable the vendor app** (`pm disable com.cozyla.frame`) so the kiosk is
   the only home app, then wait until Android writes the change to
   `/data/system/users/0/package-restrictions.xml`. A reboot before that brings
   the vendor app back.
10. **Press home** and check the kiosk is in front and the agent is running.

**Restore** (`deprovision`) undoes this in reverse, using the recorded state:
removes the agent (if it wasn't there before), puts the allow list back,
re-enables the vendor app, restores or removes the kiosk, and presses home.

### What the agent needs

The agent runs every privileged action through `su -c` (`agent/src/.../Root.java`).
On the Cozyla any app can use `su`. On a frame where only adb is root, the agent
can't do its job as it is today. It uses root for:

- **Screen on and off:** `input keyevent 224` / `26`.
- **The watchdog:** `pm disable` for packages in `keep_disabled`, the keep-alive
  setting, rewriting the kiosk's settings file, bringing the kiosk to the front,
  and restarting or closing adbd.
- **Reading the foreground app:** `dumpsys activity activities`, looking for
  `mFocusedActivity` on Android 6 (`AndroidVersion.java`).
- **Updates:** `pm install -r -d` of its own new APK.
- **The clock** (`date -u`), **screenshots** (`screencap -p`), **reboot**, and
  granting itself location for Wi-Fi scans (`pm grant`).

It also needs:

- **To start at boot.** It listens for `BOOT_COMPLETED`, its own update, and
  connectivity changes (the Cozyla firmware drops `BOOT_COMPLETED` for apps it
  doesn't list). If a service start is refused, it goes through an invisible
  activity.
- **To stay alive** while the screen is off: a foreground service and a wake
  lock, plus the firmware's allow list where there is one.
- **A light sensor** for dark-room sleep (Android's sensor API; optional).
- **Closing adb after boot.** Two minutes after power-on, the agent turns
  network adb off (`setprop service.adb.tcp.port -1`). On the Cozyla, the
  firmware turns it back on at every boot, so a power cycle always reopens it.
  **On a frame where you turned on adb over Wi-Fi yourself, this would close it
  for good,** so the agent only does it when setup confirmed the frame reopens
  adb at boot (the profile's `adb_boot_rc`, below).

### What's specific to a frame, and where it lives

Everything reframe assumes about a model of frame is in one of three places:

- **Its profile,** in `src/reframe/frames/profiles.py`. Today there is one,
  `COZYLA`:

  | Field | The Cozyla's | What it's for |
  |---|---|---|
  | `models` | `Cozyla CD-3X341F` | `getprop ro.product.model` values it matches |
  | `sdks` | `23` | the Android versions (`ro.build.version.sdk`) it was tested on |
  | `vendor_pkg`, `vendor_app` | `com.cozyla.frame`, "the Cozyla app" | the frame's own app: recorded, turned off, kept off by the agent (`keep_disabled`) and turned back on at restore; the wording in the UI and messages |
  | `keep_alive_setting` | `kill_background_services_list` | Allwinner's background allow list. Setup writes it, the agent puts it back. `None` if the frame has none |
  | `adb_boot_rc` | `/init.sun8i.rc` | the init script that turns adb over Wi-Fi on at every power-on (below). `None` if nothing does |

- **The Android version's shell details on the server,** `ANDROID` in the same
  file: the `dumpsys activity activities` line that names the app in front
  (`mFocusedActivity` on Android 6) and where Android saves apps being turned on
  or off (`package-restrictions.xml`). Only SDK 23 is there.
- **The Android version's commands in the agent,**
  `agent/src/app/reframe/agent/AndroidVersion.java`, chosen by
  `Build.VERSION.SDK_INT`: the app in front, the latest crash from the dropbox,
  adb's port, and closing and restarting adbd. `Android6` implements them; on any
  other version they answer null ("unknown") and the agent leaves those checks
  alone instead of guessing. Commands that are the same on every version (`su`,
  `pm`, `am`, `settings`, `screencap`, `input keyevent`) stay where they're used.

Kiosk setup reads the model and Android version, picks the profile and records
it in the frame's kiosk record (`profile`, `android_sdk`), so restore and the
agent's config use the same one later. A frame no profile matches is refused,
with a message pointing here. Kiosks set up before profiles have no `profile`
and are Cozylas; their original state uses the keys `cozyla_installed` and
`cozyla_enabled`, which are still read (and left as they are). New records use
`vendor_pkg`, `vendor_installed` and `vendor_enabled`.

**adb at boot.** Two minutes after power-on the agent closes network adb, which
is only safe if the firmware opens it again at the next boot: otherwise the
frame is locked out for good. Setup checks the profile's `adb_boot_rc` for an
uncommented `setprop service.adb.tcp.port <port>` (on the Cozyla,
`/init.sun8i.rc`). If it can't find one, it records `close_adb: false` and the
agent leaves adb open; the frame's page says so.

Still the same for every frame, so a new one has to match or change them:

- Root is assumed everywhere: provisioning, writing app files, the agent's `su`.
- The `cozyla_adb` frame kind (named for the Cozyla) is how setup reaches any
  rooted frame over adb, and how the server follows a frame whose address
  changes. A frame of that kind gets photos only once it's a kiosk.
- Kiosk frames without a reported screen size get Cozyla's photo size
  (`CozylaAdbFrame.max_px`, 1280), and every `cozyla_adb` frame crops converted
  videos to multiples of 32 (`COZYLA_VIDEO_MULTIPLE` in `frames/__init__.py`).
  Agents that report the panel's size (`screen.width`/`height`) get photos sized
  to it, and both can be set per frame (`photo_size`, `video_multiple`).
- The Add frame page calls the kiosk choice "Cozyla frame".

If your frame differs in any of these, open an issue first, so we can agree on
the shape before you write it.

## How to add a frame type in code

### Another kiosk frame (a rooted Android frame)

Most new frames are this: another model, maybe another Android version, set up
the same way.

1. **Add a profile** to `PROFILES` in `src/reframe/frames/profiles.py`: its
   models, Android versions, vendor app, keep-alive setting (or `None`) and how
   adb comes back at boot (or `None`, and the agent leaves adb open). Give it an
   `id` that won't change: it's saved in each frame's record.
2. **If it runs an Android version not in `ANDROID`,** add that version on both
   sides:
   - the server: an `Android(...)` entry in `ANDROID` with what that version
     prints (`dumpsys activity activities` names the app in front differently
     on newer versions);
   - the agent: a `case` in `AndroidVersion.forSdk` and a subclass with that
     version's commands, next to `Android6`. Leave a method out rather than
     guess: the base class answers "unknown".
   Don't raise the agent's `minSdkVersion` or `targetSdkVersion`.
3. **If setup needs a step the Cozyla doesn't,** add a profile field for it and
   use it in `provision()` and `deprovision()` in `kiosk.py`. Keep the contract:
   record the original state and `save()` it before changing anything, make
   running setup twice safe, report progress, make restore put the frame back
   exactly, and close adb when you're done.
4. **If the agent needs to know,** send it in `agent_config()` (`src/reframe/agent.py`),
   and make the agent default to today's behaviour when the field is missing, so
   any agent works with any server. Document it in [agent.md](agent.md).

### Another kind of frame (not a kiosk)

The pieces:

- **The interface:** `Frame` in `src/reframe/frames/base.py`. A frame has a
  `kind`, a `max_px` (the longest edge worth downloading; `build()` sets it from
  `photo_size()`, which follows the frame's setting, its agent's report and
  `default_photo_size()`), and three methods:
  `check()` (connect and describe the frame, or raise `FrameError`), `put()`
  (copy a file onto the frame and return where it lives) and `remove()` (delete
  something `put()` returned; missing is fine). The sync engine only calls these.
- **The registry:** `src/reframe/frames/registry.py`. `KINDS` names each type.
  `FrameConfig` holds a frame's settings in `/data/frames.json`; add a field if
  your type needs a new target. `validate()`, `target` and `_default_port()`
  handle per-type details.
- **Building an adapter:** `build()` in `src/reframe/frames/__init__.py` maps
  a `FrameConfig` to its adapter. Kiosk, browser (`web`) and Home Assistant (`ha`)
  frames build a `WebFrame`, since the server hosts their slideshow; the slideshow
  itself is `static/slideshow-engine.js` ([slideshow-engine.md](slideshow-engine.md)).
- **Kiosk setup:** `src/reframe/frames/kiosk.py`. The web UI runs it in a
  background job (`_start_kiosk` and `_run_kiosk_job` in `src/reframe/web.py`)
  and the CLI in `cmd_kiosk` (`src/reframe/cli.py`). Both only accept
  `cozyla_adb` frames.
- **The Add frame choices:** `ADD_KINDS` in `src/reframe/web.py`. The `kiosk`
  choice adds a `cozyla_adb` frame and sets it up as a kiosk in one step; it's
  the only way to add one. `FRAME_KINDS` next to it gives the label on frame
  pages. The form fields are in `templates/frame_new.html` and
  `templates/frame.html`.
- **The CLI:** `reframe frames add NAME --type ...` takes its choices from
  `registry.KINDS`.

Steps:

1. Write the adapter in `src/reframe/frames/<kind>.py`. `FolderFrame` is a short
   example.
2. Add the kind to `KINDS`, any new field to `FrameConfig`, and its checks to
   `validate()`.
3. Build it in `build()`.
4. Add it to `ADD_KINDS` and `FRAME_KINDS`, and its fields to the templates.
5. Update the README's "Add frames" section.

### Tests

Run them with `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`
([development.md](development.md#tests)).

- Unit-test the adapter without hardware: `check`, `put`, `remove`, and that
  `remove` refuses paths outside its folder.
- Test the registry: adding the kind, validation errors, `build()`.
- For a profile or provisioning, `FakeFrame` in `tests/test_profiles.py` stands
  in for the frame's shell (`Kiosk.sh` and `adb.run`): give it your frame's
  `getprop` values and files, and check that setup picks your profile, saves the
  original state before the first change, and that restore reverses it.
- For the web UI, follow `test_adding_a_cozyla_frame_sets_it_up_as_a_kiosk` in
  `tests/test_web.py`.
- `tests/test_sync.py` shows the sync engine against `folder` frames.

## What to include in a contribution

- **The frame's facts:** model, Android version and patch, WebView version,
  screen size, CPU ABI, storage, how you got in (adb over Wi-Fi or USB, root or
  not), the vendor app's package, how the home app works, boot behaviour,
  sensors. The table above is a good template.
- **What you tested on real hardware,** step by step: setup, a sync, the screen
  schedule, dark-room sleep, a reboot, a power cut, restore. Say what you didn't
  test too.
- **How to restore the frame,** both with reframe's Restore and by hand, and
  whether a factory reset brings it back.
- **Photos and logs:** a photo or screenshot of the frame playing the slideshow,
  the setup's progress output (`reframe kiosk setup`), and the agent's log
  (`adb logcat -s reframe-agent`), with addresses and serials removed.
- **Security notes:** anything like the Cozyla's open root adb, so the docs can
  warn owners.
