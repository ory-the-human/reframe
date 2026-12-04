// The reframe slideshow: crossfades, photo pairs, orientation, the space around photos,
// the date taken and videos. The slideshow page and Home Assistant's reframe frame card
// both run it; its interface is in docs/slideshow-engine.md.
// Plain ES5 apart from the export: the page inlines this file as a classic script for
// kiosk frames' WebViews (web.py drops the export line).

var RF_ENGINE_CSS = [
  ".rf-box { position: relative; width: 100%; height: 100%; overflow: hidden; background: #000; }",
  ".rf-stage { position: absolute; left: 50%; top: 50%; overflow: hidden; }",
  ".rf-slide { position: absolute; inset: 0; display: flex; gap: 6px; opacity: 0; transition: opacity 1.2s ease; }",
  ".rf-slide.rf-pair { background: #fff; }",
  /* Two photos fill their halves (trimming a little), split by a white line. */
  ".rf-slide.rf-pair .rf-cell img { object-fit: cover; }",
  ".rf-slide.rf-shown { opacity: 1; }",
  ".rf-slide.rf-column { flex-direction: column; }",
  ".rf-cell { position: relative; flex: 1 1 0; min-width: 0; min-height: 0; overflow: hidden; }",
  ".rf-cell img, .rf-cell video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }",
  /* A tiny copy of the photo, stretched and blurred, fills the space around it. */
  ".rf-cell canvas { position: absolute; inset: -10%; width: 120%; height: 120%; object-fit: cover; filter: blur(24px) brightness(0.75); }",
  ".rf-date { position: absolute; bottom: 12px; width: 100%; text-align: center; color: #fff; font: 14px system-ui, sans-serif; text-shadow: 0 1px 4px rgba(0, 0, 0, 0.8); }",
  ".rf-message { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; color: #888; font: 18px system-ui, sans-serif; text-align: center; padding: 24px; }"
].join("\n");

function start(root, options) {
  var o = options || {};
  var REFRESH_MS = o.refreshMs || 10 * 1000;  // how often to check for new photos and settings
  var MAX_VIDEO_MS = 5 * 60 * 1000;
  var HISTORY_MAX = 50;
  // Android's WebView draws a grey play button on a video without a poster.
  var NO_POSTER = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  var overrides = o.overrides || function (d) { return d; };
  var withSound = o.sound || function () { return false; };
  var doc = root.ownerDocument || document;

  var style = doc.createElement("style");
  style.textContent = RF_ENGINE_CSS;
  var box = doc.createElement("div");
  box.className = "rf-box";
  var stage = doc.createElement("div");
  stage.className = "rf-stage";
  var message = doc.createElement("div");
  message.className = "rf-message";
  message.textContent = "Loading\u2026";
  stage.appendChild(message);
  box.appendChild(stage);
  root.appendChild(style);
  root.appendChild(box);

  var display = null;   // settings from the server, after `overrides`
  var items = [];       // [{name, type, taken}]
  var queue = [];       // names still to show this round
  var timer = null;
  var current = null;   // the slide element on screen
  var history = [];     // names on each slide shown, for going back
  var pos = -1;         // index in history of the slide on screen
  var seq = 0;          // bumped per slide change, so a slow load can't override a newer one
  var asleep = false;   // the screen is off: no timer, and no video
  var paused = false;   // paused by the owner: no timer, a video stands still
  var stopped = false;
  var retryTimer = null;

  // Orientation: "auto" follows the box. A fixed choice that doesn't match rotates the
  // picture, for screens mounted sideways.
  function screenIsPortrait() { return box.clientHeight > box.clientWidth; }

  function targetIsPortrait() {
    var orientation = display ? display.orientation : "auto";
    if (orientation === "auto") return screenIsPortrait();
    return orientation.indexOf("portrait") === 0;
  }

  function layoutStage() {
    var orientation = display ? display.orientation : "auto";
    var flipped = /-flipped$/.test(orientation);
    var mismatch = orientation !== "auto" && targetIsPortrait() !== screenIsPortrait();
    var angle = mismatch ? (flipped ? 270 : 90) : (flipped ? 180 : 0);
    var w = box.clientWidth, h = box.clientHeight;
    if (mismatch) { var t = w; w = h; h = t; }
    stage.style.width = w + "px";
    stage.style.height = h + "px";
    stage.style.transform = "translate(-50%, -50%) rotate(" + angle + "deg)";
  }

  function shuffled(list) {
    var a = list.slice();
    for (var i = a.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a;
  }

  function byName(name) {
    for (var i = 0; i < items.length; i++) if (items[i].name === name) return items[i];
    return null;
  }

  function nextItem() {
    // Drop names that were removed since the queue was built.
    while (queue.length && !byName(queue[0])) queue.shift();
    if (!queue.length) {
      var names = items.map(function (i) { return i.name; });
      queue = display.shuffle ? shuffled(names) : names;
    }
    return queue.length ? byName(queue.shift()) : null;
  }

  function peekItem() {
    while (queue.length && !byName(queue[0])) queue.shift();
    return queue.length ? byName(queue[0]) : null;
  }

  function loadImage(item) {
    return new Promise(function (resolve) {
      var img = doc.createElement("img");
      img.taken = item.taken;
      img.itemName = item.name;
      img.onload = function () { resolve(img); };
      img.onerror = function () { resolve(null); };
      mediaUrl(item).then(function (url) { img.src = url; }, function () { resolve(null); });
    });
  }

  // options.mediaUrl may give the URL or a promise of it (Home Assistant signs each one).
  function mediaUrl(item) {
    return Promise.resolve().then(function () { return o.mediaUrl(item); });
  }

  function isPortrait(img) { return img.naturalHeight > img.naturalWidth; }

  // A photo "fits badly" when its orientation is the opposite of the screen's,
  // e.g. a portrait photo on a landscape frame. Two of those share the screen.
  function fitsBadly(img) { return isPortrait(img) !== targetIsPortrait(); }

  function blurredCopy(img) {
    var canvas = doc.createElement("canvas");
    canvas.width = 24;
    canvas.height = Math.max(1, Math.round(24 * img.naturalHeight / img.naturalWidth));
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    return canvas;
  }

  function cell(el, alone) {
    var div = doc.createElement("div");
    div.className = "rf-cell";
    if (alone && el.tagName === "IMG" && display.fill !== "black") div.appendChild(blurredCopy(el));
    div.appendChild(el);
    if (display.date && el.taken) {
      var date = doc.createElement("div");
      date.className = "rf-date";
      // The date where it was taken: the stamp's own YYYY-MM-DD, not the screen's zone.
      date.textContent = new Date(el.taken.slice(0, 10) + "T12:00:00Z").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
      div.appendChild(date);
    }
    return div;
  }

  function currentVideo() { return current && current.querySelector("video"); }

  function show(elements, stacked) {
    var first = elements[0];
    var showing = { id: first.itemName, kind: first.tagName === "VIDEO" ? "video" : "photo", since: Math.floor(Date.now() / 1000) };
    if (o.onShowing) o.onShowing(showing);
    var slide = doc.createElement("div");
    slide.className = "rf-slide" + (stacked ? " rf-column" : "") + (elements.length > 1 ? " rf-pair" : "");
    elements.forEach(function (el) { slide.appendChild(cell(el, elements.length === 1)); });
    stage.appendChild(slide);
    message.style.display = "none";
    // Force a layout so the fade-in transition runs.
    void slide.offsetWidth;
    slide.classList.add("rf-shown");
    var old = current;
    current = slide;
    if (old) setTimeout(function () { old.remove(); }, 1300);
  }

  function schedule(ms) {
    clearTimeout(timer);
    if (!asleep && !paused && !stopped) timer = setTimeout(advance, ms);
  }

  function showVideo(item) {
    var my = seq;
    var video = doc.createElement("video");
    video.poster = NO_POSTER;
    video.preload = "auto";
    video.muted = !withSound(display);
    video.autoplay = !paused;
    video.itemName = item.name;
    video.playsInline = true;
    video.taken = item.taken;
    video.onended = function () { schedule(0); };
    video.onerror = function () { if (my === seq) schedule(0); };
    // Keep the photo on screen until the video's first frame is ready.
    var shown = false;
    function reveal() {
      if (shown) return;
      shown = true;
      if (my !== seq || asleep || stopped) { video.removeAttribute("src"); video.load(); return; }
      show([video], false);
      if (paused) video.pause(); else video.play().catch(function () {});
    }
    video.addEventListener("loadeddata", reveal);
    schedule(MAX_VIDEO_MS);
    mediaUrl(item).then(function (url) {
      if (my !== seq || stopped) return;
      setTimeout(reveal, 3000);
      video.src = url;
    }, function () { if (my === seq) schedule(0); });
  }

  function showImages(imgs) {
    // Two photos: side by side on a landscape screen, stacked on a portrait one.
    show(imgs, imgs.length > 1 && targetIsPortrait());
    schedule(display.interval * 1000);
  }

  function record(names) {
    history.push(names);
    if (history.length > HISTORY_MAX) history.shift();
    pos = history.length - 1;
  }

  // Show a slide from history again (after going back, or forward again).
  function go(index) {
    var my = ++seq;
    var list = history[index].map(byName).filter(Boolean);
    if (!list.length) { history.splice(index, 1); pos = Math.min(pos, history.length - 1); advance(); return; }
    pos = index;
    if (list[0].type === "video") { showVideo(list[0]); return; }
    Promise.all(list.map(loadImage)).then(function (imgs) {
      if (my !== seq || stopped) return;
      imgs = imgs.filter(Boolean);
      if (imgs.length) showImages(imgs); else schedule(0);
    });
  }

  function advance() {
    if (stopped || !display) return;
    if (o.beforeAdvance && o.beforeAdvance()) return;
    if (pos < history.length - 1) { go(pos + 1); return; }
    var my = ++seq;
    if (!items.length) {
      message.textContent = "No photos yet. They appear here once reframe has synced some.";
      message.style.display = "flex";
      if (current) { current.remove(); current = null; }
      schedule(REFRESH_MS);
      return;
    }
    var item = nextItem();
    // With the screen off, hold on a photo: a video could play its sound in the dark.
    for (var n = 0; asleep && item.type === "video" && n < items.length; n++) item = nextItem();
    if (asleep && item.type === "video") return;
    if (item.type === "video") { record([item.name]); showVideo(item); return; }
    loadImage(item).then(function (img) {
      if (my !== seq || stopped) return;
      if (!img) { schedule(0); return; }
      var candidate = display.layout === "pair" && fitsBadly(img) ? peekItem() : null;
      var second = candidate && candidate.type === "image" && candidate.name !== item.name
        ? loadImage(candidate) : Promise.resolve(null);
      return second.then(function (img2) {
        if (my !== seq || stopped) return;
        if (img2 && fitsBadly(img2)) {
          queue.shift();
          record([item.name, candidate.name]);
          showImages([img, img2]);
        } else {
          record([item.name]);
          showImages([img]);
        }
      });
    });
  }

  function back() {
    if (stopped || !display) return;
    if (pos > 0) go(pos - 1);
  }

  function refresh(first) {
    return Promise.resolve().then(function () { return o.playlist(); })
      .then(function (data) {
        if (stopped) return;
        if (o.onPlaylist) o.onPlaylist(data);
        var before = display ? JSON.stringify(display) : null;
        display = overrides(data.display);
        items = data.items || [];
        if (before !== JSON.stringify(display)) {
          queue = [];
          layoutStage();
          if (o.onDisplay) o.onDisplay(display);
          var video = currentVideo();
          if (video) video.muted = !withSound(display);
          // A new interval applies to the photo on screen too, not only the next one.
          if (!first && current && !currentVideo()) schedule(display.interval * 1000);
        }
        if (first) advance();
      })
      .catch(function () {
        // Keep showing what we have; try again later.
        if (first && !stopped) {
          message.textContent = "Can't reach reframe. Retrying\u2026";
          retryTimer = setTimeout(function () { refresh(true); }, 10000);
        }
      });
  }

  // Screen off (true) or back on: a playing video stops and a photo takes its place.
  function sleep(off) {
    off = !!off;
    if (off === asleep) return;
    asleep = off;
    var video = currentVideo();
    if (asleep && video) { video.pause(); pos = history.length - 1; advance(); }
    else if (asleep) clearTimeout(timer);
    else if (display) schedule(display.interval * 1000);
  }

  // The owner's pause, apart from the screen's: a video stands still on screen instead of moving on.
  function pause(on) {
    paused = !!on;
    var video = currentVideo();
    if (paused) {
      clearTimeout(timer);
      if (video) video.pause();
    } else if (video) {
      if (!asleep) video.play().catch(function () {});
      schedule(MAX_VIDEO_MS);
    } else if (display) {
      schedule(display.interval * 1000);
    }
  }

  // Swipe for the next or previous photo.
  var touchX = null, touchY = null;
  function touchStart(e) {
    touchX = e.changedTouches[0].clientX;
    touchY = e.changedTouches[0].clientY;
  }
  function touchEnd(e) {
    if (touchX === null) return;
    var dx = e.changedTouches[0].clientX - touchX, dy = e.changedTouches[0].clientY - touchY;
    touchX = null;
    if (Math.abs(dx) < 50 || Math.abs(dx) < Math.abs(dy)) return;
    if (dx < 0) advance(); else back();
  }
  if (o.swipe !== false) {
    box.addEventListener("touchstart", touchStart, { passive: true });
    box.addEventListener("touchend", touchEnd, { passive: true });
  }

  var win = doc.defaultView || window;
  win.addEventListener("resize", layoutStage);
  win.addEventListener("orientationchange", layoutStage);
  var resized = typeof ResizeObserver === "function" ? new ResizeObserver(function () { layoutStage(); }) : null;
  if (resized) resized.observe(box);

  layoutStage();
  refresh(true);
  var refreshTimer = setInterval(function () { refresh(false); }, REFRESH_MS);

  return {
    stop: function () {
      if (stopped) return;
      stopped = true;
      clearTimeout(timer);
      clearTimeout(retryTimer);
      clearInterval(refreshTimer);
      win.removeEventListener("resize", layoutStage);
      win.removeEventListener("orientationchange", layoutStage);
      if (resized) resized.disconnect();
      var video = currentVideo();
      if (video) { video.pause(); video.removeAttribute("src"); video.load(); }
      box.remove();
      style.remove();
    },
    next: advance,
    previous: back,
    pause: pause,
    sleep: sleep,
    refresh: function () { return refresh(false); },
    display: function () { return display; }
  };
}

export { start };
