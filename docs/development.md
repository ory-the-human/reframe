# Development

Notes for working on reframe. To install and use it, see the [README](../README.md).

## Background

- [PLAN.md](../PLAN.md): the phased plan.
- [decisions.md](decisions.md): why reframe looks like this.
- [roadmap.md](roadmap.md): where it's going, including Home Assistant.
- [hosted-auth.md](hosted-auth.md): the planned hosted Google sign-in.
- [agent.md](agent.md): the Android app on kiosk frames.
- [api.md](api.md): the JSON API at `/api/v1`, for scripts and Home Assistant.
- [cozyla-frame.md](cozyla-frame.md): what we found on the Cozyla frames.
- [adding-frames.md](adding-frames.md): how to add support for another brand of frame.

## Run from source

The repo's `docker-compose.yml` is the development compose file: it builds the
image from the checkout and reads settings from `.env`.

```sh
cp .env.example .env
docker compose up -d --build
docker compose run --rm reframe sync --dry-run   # CLI against the same data
```

Without Docker (Python 3.9+; kiosk and video features also need `adb` and `ffmpeg`):

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
DATA_DIR=./data .venv/bin/reframe web --port 1992   # first visit sets the password; or set WEB_PASSWORD=dev
```

A server started on a copy of real data syncs to the real frames 30 seconds
after it starts. Set `SYNC_MINUTES=0` to prevent that. A frame added to it still gets
one sync of its own. It also announces itself on
the network with the same server id as the real one, so Home Assistant may take it
for the real server. Set `DISCOVERY=0` to prevent that.

## Tests

```sh
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

## Changes to main

main only changes through pull requests, and they're squash-merged. Nobody can push
to it directly, admins included. The `Tests` workflow runs the tests on every PR, and
a PR can't merge until they pass.

## Adding a source or a frame type

- Source: implement `Source` from `src/reframe/sources/base.py` and register it
  in `src/reframe/sources/__init__.py`.
- Frame: implement `Frame` from `src/reframe/frames/base.py` and register it in
  `src/reframe/frames/__init__.py`. For another brand of frame, start with
  [adding-frames.md](adding-frames.md).

## Frame agent

The agent's source is in `agent/`. Build it with `agent/build.sh`. To install a
local build on kiosk frames instead of the pinned release, set `AGENT_APK` to the
APK's path. Agent releases are built by the `Agent release` workflow from
`agent-v*` tags; see [agent.md](agent.md).
`agent/test.sh` tests the logic that needs no Android (the schedule and the screen hold)
with a plain JDK; CI runs it with the server's tests.

## As a Home Assistant add-on

The add-on ([reframe-ha-addon](https://github.com/ory-the-human/reframe-ha-addon)) runs the same
image. With `SUPERVISOR_TOKEN` set, `reframe web` runs as an add-on (`src/reframe/addon.py`):

- It reads `/data/options.json`: `web_password` sets `WEB_PASSWORD`.
- `PUBLIC_URL` defaults to the host's network address on the web port, so kiosk setups
  and slideshow links work without setting the address in Settings (which still wins).
- It asks the Supervisor for its Ingress port (`GET /addons/self/info`) and serves the
  web UI there too, for Home Assistant's sidebar. Only requests from the Supervisor
  (`172.30.32.2`) are served on that port, under the path in `X-Ingress-Path`, and they
  skip the password: Home Assistant has logged the user in. Pages must link with
  `url_for` (never a path starting with `/`), so links carry that path.
- The server's own update notice is off: Home Assistant offers add-on updates.

## Releasing the server

In a PR, set `version` in `pyproject.toml`, `version` in `deploy/nixos/reframe.nix` and the image tag in the README. Merge it, then push the tag `v<version>` from main. The
`Server release` workflow publishes `ghcr.io/ory-the-human/reframe:<version>`
(and `:latest`) for amd64 and arm64, and a GitHub release `v<version>` with generated
notes; servers find new versions through that release (their daily update check).

## Ambient API limits

The Ambient API allows 240 `mediaItems.list` calls per device per day, with up
to 100 items per call. A missing `nextPageToken` doesn't guarantee the listing
ended.
