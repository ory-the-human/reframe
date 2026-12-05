# The slideshow engine

`src/reframe/static/slideshow-engine.js` plays a frame's slideshow: crossfades, two
photos together when they fit the screen better, orientation, the space around photos,
the date taken, and videos. The slideshow page (`templates/slideshow.html`, which
browser and kiosk frames open) and Home Assistant's **reframe frame** card both run it,
so they behave the same. This interface is what the card relies on: keep it stable,
and add to it rather than change it.

## Getting it

- `GET /static/slideshow-engine.js` on the server: an ES module that exports `start`.
  No password. Add `?v=<page_version>` (from the playlist) so caches keep one copy per
  version. The Home Assistant integration serves it to the card from behind Home
  Assistant's own sign-in.
- The slideshow page carries the same code inline, as a classic script without the
  `export` line (`web._engine_script()`), so a kiosk's offline copy of the page needs
  nothing else and older WebViews without module support still run it. The file is
  plain ES5 apart from that line, and `web.py` refuses to start if it can't be inlined.
- It fetches nothing itself and makes no assumption about where it's served from: every
  URL comes from the options.

## `start(root, options)`

Renders into `root`, an element or a shadow root, and returns the controls. It appends
a `<style>` (classes prefixed `rf-`) and a box that fills `root`'s content box
(`width` and `height` 100 %), so give `root` (or the shadow host) a size. It never
looks elements up by id, so several can run on one page.

Options:

| Option | | |
|---|---|---|
| `playlist()` | required | Returns a promise of the playlist JSON: `GET /api/v1/frames/<id>/playlist`, or `/show/<key>/playlist` on the page. The engine uses `display` and `items`. |
| `mediaUrl(item)` | required | The URL of an item's file (`item.name`), as a string or a promise of one. The engine waits for it before loading the item. A rejected promise skips the item. |
| `onShowing(showing)` | | Called with `{id, kind, since}` each time a slide comes on screen (`kind` is `photo` or `video`, `since` a Unix time; for two photos together, the first). |
| `refreshMs` | 10000 | How often to fetch the playlist again, for new photos and setting changes. |
| `sound(display)` | never | Whether videos play with sound. Browsers only start videos by themselves when muted, so leave it off unless the page may play sound (kiosk frames). |
| `swipe` | true | Swiping left or right on the slideshow goes to the next or previous slide. |
| `overrides(display)` | | Returns the display settings to use instead of the playlist's (the page applies its `?interval=…` link overrides). |
| `onPlaylist(data)` | | Called with each playlist before the engine applies it (the page reads `agent`, `update` and `page_version`). |
| `onDisplay(display)` | | Called when the display settings change, and with the first playlist. |
| `beforeAdvance()` | | Called before each move to the next slide; returning true stops it (the page reloads itself for a new version). |
| `control(action)` | | Timeline mode (below): moves the frame's timeline on the server (`pause`, `play`, `next`, `previous`), as a promise. The engine fetches the playlist again once it's done. |

The last four are hooks the slideshow page uses for the kiosk's agent and its
settings panel; a card doesn't need them.

The playlist's `display` has `interval` (seconds), `layout` (`pair` or `single`),
`orientation` (`auto`, `landscape`, `portrait`, `landscape-flipped`,
`portrait-flipped`), `shuffle`, `fill` (`blur` or `black`) and `date`; its `items` are
`[{"name", "type": "image"|"video", "taken": "YYYY-MM-DD…"|null}]`. If the first
playlist can't be fetched, the engine says so and tries again every 10 s; after that a
failed fetch keeps what it has.

**Timeline mode.** When the playlist has a `timeline` (Home Assistant frames, see
[api.md](api.md)), the engine shows the slide the timeline is on instead of keeping its
own queue: it works out where the timeline is from the clock (corrected by the
timeline's `now`), shows that slide, and wakes up when the next one is due. Every
screen showing the frame shows the same slide, and a screen that joins partway starts a
video partway. Pairs come from the timeline's slides, stacked on a portrait screen. The
pause comes from `paused_at`; `next()`, `previous()`, `pause(on)` and swipes call
`control` instead of moving by themselves.

Controls returned:

| | |
|---|---|
| `stop()` | Stops the timers, the playlist fetches and any video, and removes what it added to `root`. |
| `next()`, `previous()` | Move one slide, as a swipe does. `previous()` goes back through up to 50 slides. In timeline mode they ask `control`. |
| `pause(on)` | Pauses (true) or plays: no moving on, and a video stands still. In timeline mode it asks `control`. |
| `sleep(off)` | For a screen that's off (true): no moving on, and a playing video gives way to a photo, so nothing plays sound in the dark. In timeline mode it also suits a hidden card: it stops, and on waking goes to where the timeline is now. |
| `refresh()` | Fetches the playlist now; returns a promise. |
| `display()` | The display settings in use, or null before the first playlist. |

## Changing it

Changing the engine changes the page's version, so open slideshows reload themselves
and the integration fetches the new engine. Run the slideshow in a browser and on a
kiosk frame (the page's own hooks), and check it still works in a shadow root.
