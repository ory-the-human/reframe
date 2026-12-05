"""The shared timeline of a Home Assistant frame.

Every card showing the frame works out the slide on screen from the clock and the same list
of slides, so tablets showing one frame stay in step without talking to each other, and a
card can stop while it's hidden and pick up where the timeline is when it's back. Pause,
play, next and previous move the timeline itself, for every card at once.

The timeline is the frame's `timeline`: {"start", "paused_at"} in seconds since the epoch.
At time t the slideshow is (t - start) seconds in, wrapping around after the last slide;
while paused it stays where it was at paused_at.
"""

import hashlib
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from .config import Config
from .frames import registry

VIDEO_UNKNOWN_SECONDS = 60  # a video whose length ffprobe can't tell
VIDEO_MAX_SECONDS = 5 * 60  # as the slideshow engine's MAX_VIDEO_MS

# Facts about a file that only change with it: (path, mtime, size) -> value.
_probed: dict[tuple[str, float, int], Any] = {}
_probed_lock = threading.Lock()


def _cached(path: Path, compute: Any) -> Any:
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime, st.st_size)
    with _probed_lock:
        if key in _probed:
            return _probed[key]
    value = compute(path)
    with _probed_lock:
        if len(_probed) > 20000:
            _probed.clear()
        _probed[key] = value
    return value


def _portrait(path: Path) -> Optional[bool]:
    """Whether a photo is taller than wide, from its header; None if it can't be read."""
    try:
        with Image.open(path) as img:
            w, h = img.size
            # Photos the camera turned: EXIF orientations 5-8 swap the sides.
            if (img.getexif().get(0x0112) or 1) in (5, 6, 7, 8):
                w, h = h, w
            return h > w
    except Exception:
        return None


def _duration(path: Path) -> Optional[float]:
    """A video's length in seconds, from ffprobe; None if it can't tell."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             check=True, capture_output=True, text=True, timeout=20).stdout
        seconds = float(out.strip())
        return seconds if seconds > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _order(frame_id: str, names: list[str], shuffle: bool) -> list[str]:
    """Shuffled the same way for every card, and stable: a new photo goes in one place without moving the rest."""
    if not shuffle:
        return sorted(names)
    return sorted(names, key=lambda n: hashlib.sha256(f"{frame_id}/{n}".encode()).hexdigest())


def slides(frame_id: str, media_dir: Path, media: list[dict[str, Any]], display: dict[str, Any]) -> list[dict[str, Any]]:
    """[{"items": [name] or [name, name], "seconds"}]: what's on screen, in order, and for how long.

    With the pair layout, two photos whose orientation is the opposite of the frame's share a
    slide. A card on a screen of the other shape stacks them instead of putting them side by side.
    """
    by_name = {m["name"]: m for m in media}
    names = _order(frame_id, list(by_name), bool(display.get("shuffle")))
    interval = max(1, int(display.get("interval") or 15))
    pairs = display.get("layout") == "pair"
    portrait_frame = str(display.get("orientation") or "auto").startswith("portrait")

    def fits_badly(name: str) -> bool:
        if not pairs or by_name[name]["type"] != "image":
            return False
        portrait = _cached(media_dir / name, _portrait)
        return portrait is not None and portrait != portrait_frame

    out: list[dict[str, Any]] = []
    i = 0
    while i < len(names):
        name = names[i]
        if by_name[name]["type"] == "video":
            seconds = _cached(media_dir / name, _duration) or VIDEO_UNKNOWN_SECONDS
            out.append({"items": [name], "seconds": round(min(seconds, VIDEO_MAX_SECONDS), 2)})
            i += 1
        elif i + 1 < len(names) and fits_badly(name) and fits_badly(names[i + 1]):
            out.append({"items": [name, names[i + 1]], "seconds": interval})
            i += 2
        else:
            out.append({"items": [name], "seconds": interval})
            i += 1
    return out


def position(slide_list: list[dict[str, Any]], state: dict[str, Any], now: float) -> tuple[int, float]:
    """(index of the slide on screen, seconds into it)."""
    total = sum(s["seconds"] for s in slide_list)
    if not slide_list or total <= 0:
        return 0, 0.0
    at = (state["paused_at"] if state.get("paused_at") is not None else now) - state["start"]
    at %= total
    for i, s in enumerate(slide_list):
        if at < s["seconds"]:
            return i, at
        at -= s["seconds"]
    return len(slide_list) - 1, 0.0


def state(cfg: Config, frame: registry.FrameConfig) -> dict[str, Any]:
    """The frame's timeline, started now if it has none yet."""
    if not frame.timeline:
        registry.set_timeline(cfg, frame, {"start": round(time.time(), 3), "paused_at": None})
    assert frame.timeline is not None
    return frame.timeline


def act(cfg: Config, frame: registry.FrameConfig, action: str, slide_list: list[dict[str, Any]],
        now: Optional[float] = None) -> dict[str, Any]:
    """Pause, play, or move to the next or previous slide's start; returns the new timeline."""
    now = time.time() if now is None else now
    current = dict(state(cfg, frame))
    start, paused_at = current["start"], current.get("paused_at")
    if action == "pause":
        if paused_at is None:
            paused_at = now
    elif action == "play":
        if paused_at is not None:
            start += now - paused_at
            paused_at = None
    elif slide_list:
        index, into = position(slide_list, current, now)
        if action == "next":
            start -= slide_list[index]["seconds"] - into
        else:
            start += into + slide_list[index - 1]["seconds"]
    new = {"start": round(start, 3), "paused_at": None if paused_at is None else round(paused_at, 3)}
    registry.set_timeline(cfg, frame, new)
    return new
