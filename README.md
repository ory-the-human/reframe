# reframe

reframe is a small server you run at home. It copies photos and videos from
your albums to your photo frames and keeps them up to date. When a photo is
added to an album it appears on the frames, and when it's removed it leaves them.

Albums can be Google Photos shared albums (added by their share links) or local
albums you upload to in reframe's web UI. Frames can be Cozyla frames, any
screen with a browser, or a folder that a display reads from. One server drives
any number of frames, each with its own albums and settings.

## What you need

- A machine that stays on and runs Docker or NixOS, such as a NAS (amd64 or arm64).
- One or more screens:
  - a Cozyla photo frame on your Wi-Fi;
  - a tablet, TV, or kiosk with a web browser;
  - or a folder or network share that a display shows photos from.

## Install

Nothing needs setting up first: everything is set in the web UI, and the first
visit asks you to choose its password (or no password). `WEB_PASSWORD` is
optional: set it to manage the password outside the UI instead.

### Docker Compose

Create a folder, and in it a `docker-compose.yml`:

```yaml
services:
  reframe:
    image: ghcr.io/ory-the-human/reframe:0.2.0
    container_name: reframe
    ports:
      - "1992:1992"
    # So Home Assistant finds reframe by itself, use the host's network
    # instead of `ports:` (see "Home Assistant and scripts" below):
    # network_mode: host
    volumes:
      - ./data:/data
      # For a folder frame, mount the folder the display reads from:
      # - /path/to/frame-folder:/frame
    restart: unless-stopped
```

Then start it:

```sh
docker compose up -d
```

### NixOS

1. Download [deploy/nixos/reframe.nix](deploy/nixos/reframe.nix) next to your
   `configuration.nix` and add `./reframe.nix` to `imports`:

   ```sh
   sudo curl -o /etc/nixos/reframe.nix https://raw.githubusercontent.com/ory-the-human/reframe/main/deploy/nixos/reframe.nix
   ```
2. Create the settings file the module reads. It can stay empty; to manage the
   password outside the UI, put `WEB_PASSWORD=…` in it (its own file because the
   Nix store is readable by everyone):

   ```sh
   sudo mkdir -p /var/lib/reframe
   sudo install -m 600 /dev/null /var/lib/reframe/reframe.env
   ```

3. Run `sudo nixos-rebuild switch`. The container uses the host's network, and the
   module opens port 1992 (TCP) and 5353 (UDP, for discovery) in the firewall.

## Log in

Open `http://<server>:1992`. The first visit asks you to choose a password, or
to use none; after that it asks for the password. Change it or turn it off in
Settings → Password. Forgot it? Delete `web_password.json` in the data folder
and the next visit asks again.

Keep the web UI on your home network. Don't expose port 1992 to the internet.

## Add albums

On the **General** page:

- **Link external album…** asks for the service first. Today that's
  **Google Photos link**: paste an album's share link. To get it, open the album
  in Google Photos and choose **Share → Create link**. Anyone with the link can
  see the album, so treat it like a password. Turning off link sharing in Google
  Photos revokes it. Signing in to Google Photos and Immich are coming later.
- **Add local album…** creates an album kept on this server. Open it and use
  **Add photos…** to upload photos and videos, also from your phone's browser.

Linked and local albums can be mixed on any frame. Each album's page lets you rename or remove it and choose which frames show it.

## Add frames

On the **General** page, choose **Add frame…** and pick a type. A new frame
shows every album, including new ones, until you pick albums on its page.

**Cozyla frame.** Enter the frame's address, such as `192.168.1.50` (port 5555
unless you give another), and press **Add and set up**. reframe adds the frame
and sets it up as a kiosk in the same step, which takes about a minute: it
installs reframe's agent and Webview Kiosk as the home screen, and turns off the
Cozyla app. The frame then keeps playing when the server is off, and its page
gains a screen schedule, turning off in a dark room, health readings,
screenshots and a reboot button. Tap the slideshow on the frame for a settings
panel. **Restore the Cozyla app** on the frame's page puts the frame back as it
was. If the setup fails, the frame stays and **Set up as kiosk…** runs it again.

A new Cozyla has adb open. A frame that already ran the agent opens it only for
2 minutes after power-on: unplug it, plug it back in, and add it within
2 minutes. For kiosks to reach the server, set Settings → "Address frames use to
reach this server" if the address you opened the web UI with won't work from the
frame. See [docs/agent.md](docs/agent.md) for how kiosk frames work.

> **Security:** a Cozyla's adb connection has no password and runs as root.
> Anything on the same network can take over the frame. Keep it on an isolated
> network, such as a guest Wi-Fi. See [docs/cozyla-frame.md](docs/cozyla-frame.md).

**Browser slideshow.** The frame's page shows a slideshow link and a QR code.
Open it on the screen. The link works as that screen's password, so share it
only with the screen. Swipe or use the arrow keys to go back and forth. To change
a setting on one screen only, add it to the link, such as `?interval=10`.

**Home Assistant.** A slideshow on a Home Assistant dashboard, drawn by the
**reframe frame** card that comes with the Home Assistant integration (from 0.2.0).
Give it a name and, if you like, the album it shows. In Home Assistant, edit a
dashboard, choose **Add card → reframe frame** and pick the frame; the card's editor
can also add a new one. Its page in reframe says how many screens show it ("Showing
on 2 screens", or "Not on screen" when no dashboard with the card is open, which is
normal and not a problem).

**Folder.** Mount the folder into the container (see the commented line in the
compose file), then enter the path inside the container, such as `/frame`.

A Cozyla frame added by an older version without the kiosk setup gets no photos
until it's set up: its page says so, and **Set up as kiosk…** there does it.
Pushing photos into the Cozyla app didn't work, because its cloud sync deletes
them ([docs/decisions.md](docs/decisions.md), entry 11).

reframe sets up only frames it knows (today the Cozyla CD-3X341F); to add
another, see [docs/adding-frames.md](docs/adding-frames.md).

## Frame settings

You can change:

- **Slideshow:** seconds per photo, one photo or two side by side, orientation,
  shuffle, a blurred or black background, the date taken, and video sound and
  volume (kiosk frames).
- **Size:** the longest side photos and videos are fitted to. Left empty, it's
  the screen's size as a kiosk frame reports it, else 1280 for Cozyla frames
  and 1920 for others. When it changes, the next sync fetches the frame's
  photos and videos again at the new size.
- **Videos:** re-encode videos to fit the frame's screen (on by default), with
  sides cropped to a multiple of 32 on Cozyla frames (their decoder needs it)
  and of 2 on others.
- **Screen** (kiosk frames): turn off at night, or when the room is dark.

The defaults are in **Settings → Frame defaults**. Each frame can change them
on its own page.

## Sync

reframe checks for new photos every hour. Change this with "Check for new
photos" on the General page, or press **Sync now**. The General page shows when
the last sync ran and any problems, and each frame's page shows what it added
and removed per album. An album's page has its own **Sync now** that syncs just
that album to the frames showing it; while automatic checks are on, an album is
also synced by itself a minute or two after it's added, turned on for a frame,
or has photos uploaded or deleted.

To be safe, a photo that leaves an album is only removed from the frames after
two complete checks in a row are missing it.

## Update

When a new release is out:

- **Docker Compose:** change the version in `image:`, then run
  `docker compose pull && docker compose up -d`.
- **NixOS:** change `version` in `reframe.nix`, then run `sudo nixos-rebuild switch`.

reframe checks GitHub for new releases once a day and shows them on the General
page; it sends nothing about you or your frames, and Settings can turn it off.
Kiosk frames update their agent from the server once you approve a new release
there (it must work with your server's version), or by themselves if you turn on
"Update kiosk frames automatically". Kiosk frames also show a small arrow next to
the gear when there's something to update on the server.

Your albums, frames and settings are kept in the data folder (`./data` or
`/var/lib/reframe`). Keep it private: it holds your album links, the photos in
local albums and your backup key. reframe can back it up for you (see below).

## Back up and restore

reframe can back up its settings, frames, albums and sync state every night at
3:00, into `backups/` in the data folder. Automatic backups are off until you
turn them on in Settings → Backups, which also sets how many are kept:

- **Off** (the default): no automatic backups. **Back up now** still works, and
  existing backups are kept until you delete them.
- **7 daily, 4 weekly, 3 monthly**: the last backup of each of the last 7 days,
  plus the first of each of the last 4 weeks and 3 months.
- **One of each**: one backup each for the day, the week and the month.

When you switch to fewer backups, the extra ones are deleted at the next backup.
3:00 is the server's time zone, which is UTC in the container unless you set
`TZ` (e.g. `TZ=Europe/Amsterdam` in `.env` for Docker Compose, or in
`reframe.env` on NixOS).

Linked albums are backed up as links only; their photos stay in Google Photos.
The photos of local albums are included too, unless you turn off **Include
photos of local albums**. Each photo is stored once, however many backups have
it, so all the backups together take about one extra copy of your photos.
Photos you have deleted are kept until no backup has them any more. Synced
copies, downloads, thumbnails and screenshots aren't backed up; reframe makes
them again.

Backups are always encrypted with your **backup key**. reframe makes it once;
open Settings → Backups → **Show key…** and keep it in a password manager. You
need it to restore a backup on another machine, and nobody can recover it for
you.

The backups are on the same disk as everything else, so press **Download** on
one now and then and keep the file somewhere else. A downloaded backup is one
file with everything in it, including its photos.

To restore, press **Restore…** next to a backup, or, on a new install, choose a
downloaded file under **Restore from a file** and enter your backup key.
Restoring:

- first waits for a running sync to finish, and keeps syncs from starting until
  it's done;
- saves a backup of how things are now ("Before restoring"), so a restore can
  be undone; reframe keeps the last two of these;
- replaces settings, frames and albums with the backup's. Frames and albums
  added since the backup was made are removed. If the backup doesn't have the
  photos of local albums, the photos already on this server are left as they are;
- has frames get their photos again at the next sync.

A new install keeps the key of the backup you restore. A server that already
has its own key keeps its own key.

Uploading a backup in the web UI works up to 10 GB. For bigger backups, put the
file in the data folder and restore it from the command line:

```sh
reframe backup list                                  # backups on this server
reframe backup create                                # back up now
reframe backup export <id> /data/                    # save one as a file, like Download
reframe backup restore /data/reframe-backup-….tar --key XXXX-XXXX-…
reframe backup key                                   # show the backup key
```

## If the server's address changes

Kiosk frames remember the address they reach the server at. To avoid this, give
the server a fixed address in your router (a DHCP reservation). If it changes
anyway:

1. If the frames can't reach the server at the address you open the web UI
   with, set Settings → "Address frames use to reach this server".
2. Unplug each kiosk frame and plug it back in.
3. Within 2 minutes, press **Update kiosk settings** on the frame's page. If the
   frame's own address changed too, correct it on its page first.

The frame keeps its albums, settings and photos, and **Restore the Cozyla app**
still works.

To move reframe to another machine, download a backup (Settings → Backups),
install reframe on the new machine and restore the backup there with your
backup key (see [Back up and restore](#back-up-and-restore)). Then follow the
same steps. Copying the data folder across works too. Without either you'd add
each frame again, and reframe would no longer know how to restore it: you'd have
to turn the Cozyla app back on yourself.

## Advanced

### Command line

Everything in the web UI can also be done from the command line. Run commands in
the container with `docker compose exec reframe reframe …`, or `sudo reframe …`
on NixOS:

```sh
reframe albums                          # list albums
reframe albums add https://photos.app.goo.gl/… --name "Holidays"
reframe albums new "Uploads"            # a local album
reframe frames                          # list frames
reframe frames add "Kitchen" --type web
reframe frames add "Hall" --type cozyla_adb --address 192.168.1.50   # and sets it up as a kiosk
reframe sync --dry-run                  # what a sync would change
reframe health                          # what kiosk frames report
reframe backup create                   # back up now
reframe backup restore /data/reframe-backup-….tar --key …
reframe token create "Home Assistant"   # an API token
reframe --help                          # all commands
```

### Home Assistant and scripts

**The Home Assistant integration**
([reframe-homeassistant](https://github.com/ory-the-human/reframe-homeassistant))
makes every frame a device in Home Assistant:
- the slideshow as a media player: pause, play, next and previous, with the photo on
  screen as its picture;
- the screen: on or off, Follow schedule, Automatic brightness and a brightness
  slider, and its status ("Off for the night until 08:00");
- the album and each frame's slideshow and screen settings;
- screenshots, restart, light, temperature and when the frame was last seen;
- for the server: sync, its status, and updates for kiosk frames' agent.

Install it from HACS as a custom repository (type Integration), restart Home
Assistant, then add reframe: Home Assistant usually finds it by itself (see
Discovery below). It asks for an API token. Frames are added and removed in reframe;
Home Assistant follows.

**On a dashboard.** From integration 0.2.0, add a Home Assistant frame (above) and
the reframe frame card. Before that, add a browser frame in reframe, copy its
slideshow link from the frame's page, and put it in a Webpage card. If Home Assistant is on `https`, the browser won't load an `http`
link inside it: open reframe over `https` too, or use the Picture entity card with
the frame's *Now showing* image instead.

reframe has a JSON API at `/api/v1` for Home Assistant and your own scripts
([docs/api.md](docs/api.md)).

**API tokens.** Give Home Assistant or a script an API token instead of your
password. In **Settings → API tokens**, choose **New token…** and give it a name,
such as "Home Assistant". reframe shows the token once: copy it then. The list
shows when each token was made and last used. **Revoke…** stops a token from
working. A token only opens the API, not the web UI. From the command line:

```sh
reframe token create "Home Assistant"   # prints the token
reframe token list
reframe token revoke "Home Assistant"
```

**Discovery.** reframe announces itself on your network, so Home Assistant shows
"reframe found" by itself. This needs the server's own network: on Docker, use
`network_mode: host` instead of `ports:` in the compose file. The NixOS module does
this for you. To turn it off, set `DISCOVERY=0`.

### Google Photos Ambient source

Next to linked and local albums, reframe can read albums through Google's
[Photos Ambient API](https://developers.google.com/photos/ambient/guides/about).
This only works for a Google Cloud project accepted into the
[Google Photos partner program](https://developers.google.com/photos/partner-program/overview).
Otherwise signing in fails with 403 `PERMISSION_DENIED`.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a
   project and enable the **Photos Ambient API**.
2. On the OAuth consent screen, choose **External**, add the scope
   `https://www.googleapis.com/auth/photosambient.mediaitems`, and add your
   Google account as a test user.
3. Create an OAuth client ID of type **TVs and Limited Input devices**.
4. Set `SOURCE=google_ambient` (in the environment, or
   `reframe settings set source google_ambient`); Settings shows the Google Photos
   options only then. In reframe's **Settings**, enter the client ID and secret, and press **Connect Google Photos**. Sign in with
   the code or QR code, then pick the albums.

While the OAuth app is in testing, Google's sign-in expires after 7 days.

## Development

To build from source, run the tests, or work on reframe, see
[docs/development.md](docs/development.md). To add support for another brand
of frame, see [docs/adding-frames.md](docs/adding-frames.md).

## License

reframe is under the [MIT license](LICENSE).

The Docker image also contains other software under its own licenses: Debian
packages (including `adb`), Python and the Python packages reframe depends on, and
a static build of [ffmpeg](https://ffmpeg.org/) (GPL-3.0-or-later) from
[static-ffmpeg](https://github.com/wader/static-ffmpeg) 7.1. Its build script is
in that repository, and `/usr/local/share/doc/ffmpeg/versions.json` in the image
lists the source versions it was built from. Debian packages' sources are at
[sources.debian.org](https://sources.debian.org/) and
[snapshot.debian.org](https://snapshot.debian.org/).

On kiosk frames, reframe installs [Webview Kiosk](https://github.com/nktnet1/webview-kiosk)
(AGPL-3.0-or-later), downloaded from F-Droid.

reframe isn't affiliated with or endorsed by Cozyla, Google, Immich, Samsung or
Home Assistant. Their names are used only to say what reframe works with, and
are trademarks of their owners.
