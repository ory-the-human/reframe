# Plan: Home Assistant frames (a dashboard card)

A frame that lives on a Home Assistant dashboard: a **reframe frame** card that shows
the slideshow itself, drawn by Home Assistant's frontend, not a web page in an iframe.
The card comes with the integration, and a new frame can be created from the card's
editor. Planned for integration 0.2.0, after server 0.1.9 / agent 0.5.0 / integration
0.1.0.

## What the owner sees

1. In a dashboard, **Add card → reframe frame**.
2. The card's editor lists only **Home Assistant frames** (the new `ha` kind), and
   offers **New frame…**: a name and, if reframe has albums, an album to show
   (default: every album). The integration asks reframe to add it.
3. The card plays the slideshow with the frame's settings and albums from reframe:
   crossfades, photo pairs, orientation, space around photos, the date taken, videos.
4. The frame is a device in Home Assistant like any other, with its album and
   slideshow settings, managed from Home Assistant or from reframe.

## Status: not "offline"

A card plays only while a dashboard with it is open. That's normal for this kind, so
reframe never calls it offline or shows it as a problem:

- While a card shows it, the card checks in every minute (through the integration) with
  what it shows. The frame's status: **Showing on 2 screens** (or 1), and its *Now
  showing* image works as for kiosk frames.
- With no card open for 3 minutes: **Not on screen** — a neutral state (`off`, like a
  frame that's switched off), not `warn` or `error`. Home Assistant's frame device stays
  available; only its *Showing* sensor says 0 screens.

## Parts

| Part | Where | What |
|---|---|---|
| `ha` frame kind | reframe | A frame kind "Home Assistant" with the slideshow settings of a browser frame (no screen or agent settings). Its page in reframe shows where it's shown and how to add the card. `POST /api/v1/frames` takes `{"kind": "ha", "name": …}`, plus `albums` (ids) so a new frame starts with its album in one call. |
| Check-ins from cards | reframe | `POST /api/v1/frames/<id>/viewers` with `{"viewer": "<card instance id>", "showing": {…}}` about once a minute while shown; the frame's view gains `viewers` (count, last seen) and `slideshow.showing`. |
| Pass-through | integration | Views under `/api/reframe/<entry>/<frame>/` for the playlist, photos and videos (with range requests), authenticated by Home Assistant. The card never talks to reframe directly: no `https` mixed content, no reframe address or keys in the browser. |
| Adding a frame | integration | A websocket command (and a `reframe.add_frame` action) for the card's editor: name and optional album, `kind: ha`. |
| The card | integration | A Lit custom card, `custom:reframe-frame-card`, with a visual editor (Home Assistant frames only, or New frame…). Served by the integration and registered with the frontend at startup (`add_extra_js_url`), so there's nothing to add in HACS or under Resources. |
| Shared slideshow code | reframe + integration | The slideshow logic in `slideshow.html` moves into a module both the page and the card use, so they behave the same. |

## Order

1. reframe: the `ha` kind, `albums` on create, viewers and their status, the playlist
   and media in the API, and the shared engine
   ([slideshow-engine.md](slideshow-engine.md), [api.md](api.md)).
2. Integration: pass-through, the add-frame command, entities for `ha` frames.
3. Integration: the card and its editor.
4. Release server 0.2.0 and integration 0.2.0.

## Open questions

- Two tablets showing the same frame run two separate slideshows, each at its own pace.
  Keep it that way, or sync them?
- Should a card pause the slideshow while the dashboard is in the background (the
  browser does throttle it anyway)?
