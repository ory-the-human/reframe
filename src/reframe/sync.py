"""The sync engine: makes each frame hold the photos of the albums it shows.

It only uses the `Source` and `Frame` interfaces (PLAN.md phase 2). Each run lists
every album that at least one frame shows, once, then for each frame adds what's
new and removes what has left the album. State lives in /data/state.sqlite, one
row per (frame, album, item).

Removals are deliberately slow, since a wrong one deletes a photo from a frame:
only complete listings count, an item must be missing from REMOVE_AFTER_RUNS of
them in a row, and if that would remove more than MAX_REMOVE_FRACTION of an album
at once, it waits MASS_EXTRA_RUNS more. Albums a frame stops showing are removed
from it straight away: that's the owner's choice, not a listing to doubt. So are
items that leave a trusted listing (a local album's folder).

Each row records the size its file was made at (`size`), so when a frame's photo
size or video multiple changes, its files are fetched or converted again once. They
get a new name then, so slideshows and the agent's copy don't keep the old file.
"""

import fcntl
import json
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from . import agent, frames as frames_mod, video
from .config import Config
from .frames import FrameConfig, FrameError
from .frames.cozyla_adb import NEEDS_KIOSK
from .sources import Album, Listing, MediaItem, Source, get_source

REMOVE_AFTER_RUNS = 2
MAX_REMOVE_FRACTION = 0.25
MASS_EXTRA_RUNS = 2

ORIGINAL = "original"  # the `size` of a video copied as the source gave it

Log = Callable[[str], None]

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    frame_id TEXT NOT NULL,
    album_id TEXT NOT NULL,
    media_id TEXT NOT NULL,
    frame_path TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    missing_runs INTEGER NOT NULL DEFAULT 0,
    taken TEXT,  -- RFC 3339, when the source knows it
    size TEXT,  -- what the file was made at (_size()); NULL from before it was recorded
    PRIMARY KEY (frame_id, album_id, media_id)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started REAL NOT NULL,
    finished REAL,
    summary TEXT
);
"""


class SyncBusy(RuntimeError):
    pass


@dataclass
class AlbumResult:
    album: str
    added: int = 0
    kept: int = 0
    removed: int = 0
    resized: int = 0  # fetched or converted again for a new size
    waiting: int = 0  # missing, not removed yet
    failed: int = 0
    note: str = ""


@dataclass
class FrameResult:
    frame: str
    albums: list[AlbumResult] = field(default_factory=list)
    error: str = ""
    note: str = ""


def _db(cfg: Config) -> sqlite3.Connection:
    db = sqlite3.connect(cfg.data_dir / "state.sqlite", timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    columns = {r["name"] for r in db.execute("PRAGMA table_info(items)")}
    for column in ("taken", "size"):
        if column not in columns:
            db.execute(f"ALTER TABLE items ADD COLUMN {column} TEXT")
    return db


@contextmanager
def exclusive(cfg: Config, wait: bool = False) -> Iterator[None]:
    """One sync at a time, also across processes (the web server and the CLI). A restore
    waits for a running sync and keeps syncs out until it's done."""
    with open(cfg.data_dir / "sync.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SyncBusy("a sync is already running")
        yield


def _size(item: MediaItem, max_px: int, multiple: int, convert: bool) -> str:
    """What a file is made at: '1280' for a photo, '1280/32' for a converted video."""
    if item.is_video:
        return f"{max_px}/{multiple}" if convert else ORIGINAL
    return str(max_px)


def file_name(item: MediaItem, size: str = "") -> str:
    """The item's file name on a frame; the same item always gets the same one, and
    another one for each size it's made again at."""
    stem = re.sub(r"[^A-Za-z0-9_-]", "", item.id)[:64] or "item"
    tag = "." + size.replace("/", "-") if size else ""
    return stem + tag + (".mp4" if item.is_video else ".jpg")


def run(cfg: Config, source: Optional[Source] = None, dry_run: bool = False, log: Log = lambda s: None,
        album: Optional[str] = None, frame: Optional[str] = None) -> dict[str, Any]:
    """Sync every frame once, or only `album` on the frames that show it, or only the frame `frame`;
    returns the run's summary."""
    with exclusive(cfg):
        db = _db(cfg)
        started = time.time()
        run_id = None
        if not dry_run:
            run_id = db.execute("INSERT INTO runs (started) VALUES (?)", (started,)).lastrowid
            db.commit()
        try:
            results, error = _sync(cfg, db, source or get_source(cfg), dry_run, log, album, frame), ""
        except Exception as e:
            db.rollback()
            results, error = [], str(e)
            log(f"sync failed: {e}")
        if dry_run:
            db.rollback()
        summary = {
            "started": started,
            "finished": time.time(),
            "dry_run": dry_run,
            "album": album,
            "frame": frame,
            "error": error,
            "frames": [
                {"frame": r.frame, "error": r.error, "note": r.note, "albums": [a.__dict__ for a in r.albums]} for r in results
            ],
        }
        if run_id is not None:
            db.execute("UPDATE runs SET finished = ?, summary = ? WHERE id = ?", (summary["finished"], json.dumps(summary), run_id))
            db.execute("DELETE FROM runs WHERE id <= ?", (run_id - 50,))
            db.commit()
        db.close()
        return summary


def _sync(cfg: Config, db: sqlite3.Connection, source: Source, dry_run: bool, log: Log, only: Optional[str] = None,
          only_frame: Optional[str] = None) -> list[FrameResult]:
    frames = frames_mod.load_all(cfg)
    # If this fails the run stops: without the album list nothing can be judged removed.
    albums = {a.id: a for a in source.albums()}
    if only and only not in albums:
        raise ValueError(f"no album {only}")

    # Rows of frames that no longer exist.
    known = {f.id for f in frames}
    for (frame_id,) in db.execute("SELECT DISTINCT frame_id FROM items").fetchall():
        if frame_id not in known:
            db.execute("DELETE FROM items WHERE frame_id = ?", (frame_id,))
    if only_frame:
        frames = [f for f in frames if f.id == only_frame]

    listings: dict[str, Optional[Listing]] = {}
    for album_id in sorted({a for f in frames if not f.needs_kiosk for a in albums if f.shows(a) and only in (None, a)}):
        try:
            listings[album_id] = source.list_album(albums[album_id])
            log(f"{albums[album_id].name}: {len(listings[album_id].items)} items"
                + ("" if listings[album_id].complete else " (incomplete)"))
        except Exception as e:
            listings[album_id] = None
            log(f"{albums[album_id].name}: couldn't list it: {e}")

    results = []
    for frame in frames:
        if only and not frame.shows(only):
            continue
        if frame.needs_kiosk:
            # Skipped, rows and all: it gets photos once it's a kiosk.
            results.append(FrameResult(frame.name, note=NEEDS_KIOSK))
            log(f"{frame.name}: {NEEDS_KIOSK}")
            continue
        adapter = frames_mod.build(cfg, frame)
        result = FrameResult(frame.name)
        try:
            _sync_frame(db, source, frame, adapter, albums, listings, result, dry_run, frames_mod.converts_videos(cfg, frame),
                        frames_mod.video_multiple(cfg, frame), log, only)
        except FrameError as e:
            # Typically unreachable: try again next run, with the state as far as it got.
            result.error = str(e)
            log(f"{frame.name}: {e}")
        finally:
            if hasattr(adapter, "close"):
                adapter.close()
        if not dry_run:
            db.commit()
            if frame.agent_key and any(a.added or a.removed or a.resized for a in result.albums):
                agent.poke(cfg, frame)
        results.append(result)
    return results


def _sync_frame(db, source, frame: FrameConfig, adapter, albums: dict[str, Album], listings, result: FrameResult,
                dry_run: bool, convert: bool, multiple: int, log: Log, only: Optional[str] = None) -> None:
    now = time.time()
    rows = db.execute("SELECT * FROM items WHERE frame_id = ?", (frame.id,)).fetchall()
    paths = {r["media_id"]: r["frame_path"] for r in rows}  # files already on this frame
    users: dict[str, int] = {}  # frame_path -> rows using it
    made: dict[str, Optional[str]] = {}  # media_id -> the size its file was made at
    for r in rows:
        users[r["frame_path"]] = users.get(r["frame_path"], 0) + 1
        # Rows sharing a file that disagree make it be made again.
        made[r["media_id"]] = r["size"] if made.get(r["media_id"], r["size"]) == r["size"] else "?"
    tried: set[str] = set()  # media made again (or tried) this run

    def resize(item: MediaItem, res: AlbumResult) -> None:
        """Makes an item's file on the frame again if it was made at another size."""
        want = _size(item, adapter.max_px, multiple, convert)
        current = made[item.id]
        if current is None:
            # From before sizes were recorded: the frame type's photo size. Videos count as made at
            # the current multiple, so an upgrade doesn't convert them all again for a few pixels.
            current = _size(item, frames_mod.default_photo_size(frame), multiple, convert)
        # Videos copied as they came, or now left as they come, stay as they are.
        if want != ORIGINAL and current not in (want, ORIGINAL) and item.id not in tried:
            tried.add(item.id)
            old = paths[item.id]
            try:
                path = _copy(source, adapter, item, dry_run, convert, multiple, file_name(item, want))
                current = want
                res.resized += 1
                db.execute("UPDATE items SET frame_path = ? WHERE frame_id = ? AND media_id = ?", (path, frame.id, item.id))
                if path != old:
                    paths[item.id] = path
                    users[path] = users.pop(old)
                    if not dry_run:
                        adapter.remove(old)
            except FrameError:
                raise
            except Exception as e:
                res.failed += 1
                log(f"{frame.name}: couldn't resize {item.id}: {e}")
        if current != made[item.id]:
            made[item.id] = current
            db.execute("UPDATE items SET size = ? WHERE frame_id = ? AND media_id = ?", (current, frame.id, item.id))

    def drop(album_id: str, media_id: str) -> None:
        db.execute("DELETE FROM items WHERE frame_id = ? AND album_id = ? AND media_id = ?", (frame.id, album_id, media_id))
        path = paths[media_id]
        users[path] -= 1
        # The same photo in two albums shares one file.
        if users[path] == 0:
            del users[path]
            paths.pop(media_id, None)
            if not dry_run:
                adapter.remove(path)

    # Albums this frame no longer shows (or that were removed from the source).
    # An album sync leaves the frame's other albums alone.
    for album_id in [] if only else sorted({r["album_id"] for r in rows} - {a for a in albums if frame.shows(a)}):
        gone = [r for r in rows if r["album_id"] == album_id]
        for r in gone:
            drop(album_id, r["media_id"])
        name = albums[album_id].name if album_id in albums else album_id
        result.albums.append(AlbumResult(album=name, removed=len(gone), note="no longer shown"))
        log(f"{frame.name}: removed {len(gone)} photos of an album it no longer shows")

    for album_id in sorted(a for a in albums if frame.shows(a) and only in (None, a)):
        album = albums[album_id]
        res = AlbumResult(album=album.name)
        result.albums.append(res)
        listing = listings.get(album_id)
        have = {r["media_id"]: r for r in rows if r["album_id"] == album_id}
        if listing is None:
            res.note = "couldn't list the album"
            continue

        for item in listing.items:
            if item.id in paths:
                resize(item, res)
            if item.id in have:
                db.execute("UPDATE items SET last_seen = ?, missing_runs = 0, taken = ? WHERE frame_id = ? AND album_id = ? AND media_id = ?",
                           (now, item.created, frame.id, album_id, item.id))
                res.kept += 1
                continue
            path = paths.get(item.id)
            if path is None:
                try:
                    path = _copy(source, adapter, item, dry_run, convert, multiple, file_name(item))
                    made[item.id] = _size(item, adapter.max_px, multiple, convert)
                except FrameError:
                    raise
                except Exception as e:
                    res.failed += 1
                    log(f"{frame.name}: couldn't copy {item.id}: {e}")
                    continue
                paths[item.id] = path
            users[path] = users.get(path, 0) + 1
            db.execute("INSERT INTO items (frame_id, album_id, media_id, frame_path, first_seen, last_seen, taken, size) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (frame.id, album_id, item.id, path, now, now, item.created, made[item.id]))
            res.added += 1

        listed = {i.id for i in listing.items}
        missing = [r for m, r in have.items() if m not in listed]
        # An empty listing of an album we hold photos of is more likely a glitch.
        if not listing.complete or (not listing.items and have and not listing.trusted):
            res.note = "listing incomplete: nothing removed"
            res.waiting = len(missing)
            continue
        for r in missing:
            db.execute("UPDATE items SET missing_runs = missing_runs + 1 WHERE frame_id = ? AND album_id = ? AND media_id = ?",
                       (frame.id, album_id, r["media_id"]))
        due = missing if listing.trusted else [r for r in missing if r["missing_runs"] + 1 >= REMOVE_AFTER_RUNS]
        if not listing.trusted and len(due) > MAX_REMOVE_FRACTION * len(have):
            sure = [r for r in due if r["missing_runs"] + 1 >= REMOVE_AFTER_RUNS + MASS_EXTRA_RUNS]
            if len(sure) < len(due):
                res.note = "many photos left at once: waiting to be sure"
            due = sure
        for r in due:
            drop(album_id, r["media_id"])
        res.removed = len(due)
        res.waiting = len(missing) - len(due)
        if res.added or res.removed or res.resized or res.failed:
            log(f"{frame.name} / {album.name}: +{res.added} -{res.removed}"
                + (f", {res.resized} resized" if res.resized else "") + (f", {res.failed} failed" if res.failed else "")
                + (f" ({res.note})" if res.note else ""))


def _copy(source: Source, adapter, item: MediaItem, dry_run: bool, convert: bool, multiple: int, name: str) -> str:
    if dry_run:
        return name
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        source.fetch(item, local, adapter.max_px)
        if convert and item.is_video:
            local = video.convert(local, adapter.max_px, multiple)
        return adapter.put(local, name)


def last_run(cfg: Config, album: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The latest finished full run's summary, or with `album` the latest run that synced it.
    A full run carries the results of the single-frame runs after it, each with its `finished`."""
    if not (cfg.data_dir / "state.sqlite").exists():
        return None
    db = _db(cfg)
    try:
        rows = db.execute("SELECT summary FROM runs WHERE summary IS NOT NULL ORDER BY id DESC")
        newer: dict[str, dict[str, Any]] = {}
        first_frame_run = None
        for s in (json.loads(r["summary"]) for r in rows):
            if s.get("frame"):
                if album is None:
                    first_frame_run = first_frame_run or s
                    for r in s["frames"]:
                        newer.setdefault(r["frame"], {**r, "finished": s["finished"]})
                continue
            if s.get("album") in (None, album):
                if newer:
                    s = {**s, "frames": list(newer.values()) + [r for r in s["frames"] if r["frame"] not in newer]}
                return s
        return first_frame_run
    finally:
        db.close()


def _grouped(cfg: Config, query: str) -> dict[str, int]:
    if not (cfg.data_dir / "state.sqlite").exists():
        return {}
    db = _db(cfg)
    try:
        return {r[0]: r[1] for r in db.execute(query)}
    finally:
        db.close()


def counts(cfg: Config) -> dict[str, int]:
    """Items on each frame (by frame id)."""
    return _grouped(cfg, "SELECT frame_id, COUNT(DISTINCT frame_path) FROM items GROUP BY frame_id")


def album_counts(cfg: Config) -> dict[str, int]:
    """Items synced from each album (by album id), over all frames."""
    return _grouped(cfg, "SELECT album_id, COUNT(DISTINCT media_id) FROM items GROUP BY album_id")


def taken(cfg: Config, frame_id: str) -> dict[str, str]:
    """When each file on a frame was taken (by file name), where known."""
    if not (cfg.data_dir / "state.sqlite").exists():
        return {}
    db = _db(cfg)
    try:
        rows = db.execute("SELECT frame_path, MAX(taken) FROM items WHERE frame_id = ? AND taken IS NOT NULL GROUP BY frame_path",
                          (frame_id,))
        return {Path(r[0]).name: r[1] for r in rows}
    finally:
        db.close()


def album_files(cfg: Config) -> dict[str, list[Path]]:
    """Files from each album that this server keeps for its browser and kiosk frames, newest first."""
    if not (cfg.data_dir / "state.sqlite").exists():
        return {}
    db = _db(cfg)
    try:
        rows = db.execute("SELECT album_id, frame_id, frame_path FROM items ORDER BY first_seen DESC").fetchall()
    finally:
        db.close()
    found: dict[str, dict[str, Path]] = {}
    for album_id, frame_id, frame_path in rows:
        path = frames_mod.web_media_dir(cfg.data_dir, frame_id) / Path(frame_path).name
        if path.name not in found.setdefault(album_id, {}) and path.exists():
            found[album_id][path.name] = path
    return {album_id: list(paths.values()) for album_id, paths in found.items()}
