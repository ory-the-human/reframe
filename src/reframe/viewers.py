"""Who shows a Home Assistant frame: its dashboard cards check in while they're on screen.

Kept in memory only: after a restart a frame reads "Not on screen" until its cards'
next check-in, about a minute later.
"""

import re
import threading
import time
from typing import Any, Optional

VIEWER_SECONDS = 180  # a card counts this long after its last check-in
MAX_VIEWERS = 50  # per frame; the oldest go first
VIEWER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
EARLIEST = 1704067200  # 2024-01-01: a card's clock before this is wrong

_lock = threading.Lock()
# frame id -> viewer id -> {"at", "showing"}
_seen: dict[str, dict[str, dict[str, Any]]] = {}


def check_showing(showing: Any) -> Optional[dict[str, Any]]:
    """A card's `showing`, cleaned; raises ValueError if it isn't null or {id, kind, since}."""
    if showing is None:
        return None
    if not isinstance(showing, dict) or set(showing) - {"id", "kind", "since"}:
        raise ValueError('showing: give null or {"id": name, "kind": "photo"|"video", "since": unix time}')
    name, kind, since = showing.get("id"), showing.get("kind"), showing.get("since")
    if not isinstance(name, str) or not name or "/" in name or len(name) > 255:
        raise ValueError("showing.id: give the item's name")
    if kind not in ("photo", "video"):
        raise ValueError("showing.kind: photo or video")
    if isinstance(since, bool) or not isinstance(since, (int, float)):
        raise ValueError("showing.since: a Unix time")
    return {"id": name, "kind": kind, "since": int(since) if since >= EARLIEST else int(time.time())}


def check_in(frame_id: str, viewer: str, showing: Optional[dict[str, Any]], now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        seen = _seen.setdefault(frame_id, {})
        seen.pop(viewer, None)
        seen[viewer] = {"at": now, "showing": showing}
        for old in [v for v, s in seen.items() if s["at"] <= now - VIEWER_SECONDS]:
            del seen[old]
        while len(seen) > MAX_VIEWERS:
            del seen[next(iter(seen))]


def view(frame_id: str, now: Optional[float] = None) -> dict[str, Any]:
    """{"count", "last_seen", "showing"}: the cards seen in the last 3 minutes, the latest check-in,
    and what the most recent of those cards shows."""
    now = time.time() if now is None else now
    with _lock:
        seen = list((_seen.get(frame_id) or {}).values())
    live = [s for s in seen if s["at"] > now - VIEWER_SECONDS]
    latest = max(live, key=lambda s: s["at"]) if live else None
    return {"count": len(live), "last_seen": int(max(s["at"] for s in seen)) if seen else None,
            "showing": dict(latest["showing"]) if latest and latest["showing"] else None}


def forget(frame_id: str) -> None:
    with _lock:
        _seen.pop(frame_id, None)
