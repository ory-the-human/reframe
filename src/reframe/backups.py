"""Encrypted backups of reframe's data, kept in /data/backups/.

A backup holds the files in FILES and DIRS, the sync state (copied with sqlite's backup API)
and, if the setting is on, the photos of local albums. Nothing else is ever included:
synced copies, caches, thumbnails, agent reports and screenshots are made again. The key,
/data/backup.key, is never put in a backup.

Each backup is one sealed file, <id>.rfb: a tar of manifest.json and data/<path>. Photos are
sealed once each into store/<id[:2]>/<id>, named by a keyed hash of their content, and a
backup's manifest lists the ones it had. A downloaded backup is a tar of the header, the
.rfb and its photos, all still encrypted, so it restores on a fresh install with the key.
"""

import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tarfile
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable, ContextManager, Iterator, Optional

from . import sealed, sync
from .config import Config
from .store import read_json, write_json

FORMAT = 1
DUE_HOUR = 3
FREE_MARGIN = 1 << 30
PRE_RESTORE_KEEP = 2
RETRY_SECONDS = 3600
# Days, weeks, months to keep.
KEEP = {"full": (7, 4, 3), "one": (1, 1, 1)}
KINDS = {"auto": "Automatic", "manual": "Manual", "pre-restore": "Before restoring"}

# Everything a backup holds besides photos and state.sqlite.
FILES = ("settings.json", "frames.json", "albums.json", "local_albums.json", "token.json", "device.json", "updates.json",
         "server.json", "api_tokens.json")
DIRS = ("kiosk", ".android")  # every file in them: the kiosk app's original settings, adb's key

ID = re.compile(r"\d{8}T\d{6}Z(-\d+)?")
BLOB = re.compile(r"[0-9a-f]{64}")

Progress = Callable[[str, int], None]


class BackupError(RuntimeError):
    pass


class Busy(BackupError):
    pass


def _quiet(step: str, pct: int) -> None:
    pass


def folder(cfg: Config) -> Path:
    return cfg.data_dir / "backups"


def key_file(cfg: Config) -> Path:
    return cfg.data_dir / "backup.key"


def _write_private(path: Path, data: bytes, exclusive: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
        f.write(data)


def key(cfg: Config) -> str:
    """The backup key as shown to the owner, made the first time it's needed."""
    path = key_file(cfg)
    if not path.exists():
        try:
            _write_private(path, (sealed.new_key() + "\n").encode(), exclusive=True)
        except FileExistsError:
            pass
    return path.read_text().strip()


def keys(cfg: Config) -> sealed.Keys:
    return sealed.Keys.from_text(key(cfg))


def _state(cfg: Config) -> dict[str, Any]:
    return read_json(folder(cfg) / "state.json") or {}


def _save_state(cfg: Config, **changes: Any) -> None:
    folder(cfg).mkdir(parents=True, exist_ok=True)
    write_json(folder(cfg) / "state.json", {**_state(cfg), **changes})


def mark_key_saved(cfg: Config) -> None:
    if not _state(cfg).get("key_saved_at"):
        _save_state(cfg, key_saved_at=time.time())


@contextmanager
def _locked(cfg: Config) -> Iterator[None]:
    """One backup, restore or prune at a time, also across processes."""
    folder(cfg).mkdir(parents=True, exist_ok=True)
    with open(folder(cfg) / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("A backup or restore is already running.")
        yield


def _version() -> str:
    try:
        from .updates import server_version

        return server_version()
    except Exception:
        return "unknown"


def _blob_path(cfg: Config, blob: str) -> Path:
    return folder(cfg) / "store" / blob[:2] / blob


def _data_files(cfg: Config) -> list[str]:
    found = [name for name in FILES if (cfg.data_dir / name).is_file()]
    for name in DIRS:
        base = cfg.data_dir / name
        if base.is_dir():
            found += sorted(p.relative_to(cfg.data_dir).as_posix() for p in base.rglob("*")
                            if p.is_file() and not p.name.endswith(".tmp"))
    return found


def _allowed(rel: str) -> bool:
    parts = Path(rel).parts
    if not parts or rel.startswith("/") or ".." in parts:
        return False
    return rel in FILES or rel == "state.sqlite" or (len(parts) > 1 and parts[0] in DIRS)


def _album_photos(cfg: Config) -> list[tuple[str, Path]]:
    from .sources import local

    found = []
    for album in local.saved_albums(cfg):
        base = local.album_dir(cfg, album["id"])
        if base.is_dir():
            found += [(p.relative_to(cfg.data_dir).as_posix(), p) for p in sorted(base.iterdir())
                      if p.is_file() and not p.name.startswith(".")]
    return found


class _Hashing:
    """Reads a file while hashing what was read."""

    def __init__(self, f: BinaryIO, h):
        self.f, self.h = f, h

    def read(self, n: int = -1) -> bytes:
        data = self.f.read(n)
        self.h.update(data)
        return data


def _store(cfg: Config, k: sealed.Keys, path: Path) -> str:
    """Seals a photo into the store unless it's there already; its blob id."""
    with open(path, "rb") as f:
        blob = k.blob_id(f)
    if _blob_path(cfg, blob).exists():
        return blob
    store = folder(cfg) / "store"
    store.mkdir(parents=True, exist_ok=True)
    part = store / f".{secrets.token_hex(6)}.tmp"
    h = k.hasher()
    try:
        with open(path, "rb") as f, open(part, "wb") as out:
            sealed.seal(_Hashing(f, h), out, k)
            out.flush()
            os.fsync(out.fileno())
        # Named after what was sealed, in case the file changed since it was hashed.
        blob = h.hexdigest()
        dest = _blob_path(cfg, blob)
        dest.parent.mkdir(exist_ok=True)
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return blob


def _new_id(cfg: Config, created: float) -> str:
    base = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(created))
    backup_id, n = base, 1
    while (folder(cfg) / f"{backup_id}.rfb").exists():
        n += 1
        backup_id = f"{base}-{n}"
    return backup_id


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
    tar.addfile(info, io.BytesIO(data))


def _create(cfg: Config, kind: str, progress: Progress, photos: bool) -> dict[str, Any]:
    """Makes a backup; the caller holds the lock."""
    k = keys(cfg)
    base = folder(cfg)
    work = base / ".tmp"
    work.mkdir(parents=True, exist_ok=True)
    created = time.time()
    backup_id = _new_id(cfg, created)

    listed: list[dict[str, Any]] = []
    if photos:
        progress("Backing up photos", 5)
        cache = read_json(base / "hashes.json") or {}
        todo = _album_photos(cfg)
        unknown = 0
        for rel, path in todo:
            c = cache.get(rel)
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            if not (c and c[:2] == [st.st_size, st.st_mtime_ns]):
                unknown += st.st_size
        free = shutil.disk_usage(base).free
        if unknown + FREE_MARGIN > free:
            raise BackupError(f"Not enough free space for the backup (needs {size(unknown + FREE_MARGIN)}, {size(free)} free).")
        hashes = {}
        for n, (rel, path) in enumerate(todo):
            try:
                st = path.stat()
                c = cache.get(rel)
                if c and c[:2] == [st.st_size, st.st_mtime_ns] and _blob_path(cfg, c[2]).exists():
                    blob = c[2]
                else:
                    blob = _store(cfg, k, path)
            except FileNotFoundError:  # deleted while backing up
                continue
            hashes[rel] = [st.st_size, st.st_mtime_ns, blob]
            listed.append({"path": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "blob": blob})
            progress(f"Backing up photos ({n + 1} of {len(todo)})", 5 + 75 * (n + 1) // len(todo))
        write_json(base / "hashes.json", hashes)

    progress("Backing up settings, frames and albums", 85)
    header = {"format": FORMAT, "id": backup_id, "created": created, "kind": kind, "reframe_version": _version(),
              "photos_included": photos, "photo_count": len(listed), "photo_bytes": sum(p["size"] for p in listed)}
    tar_path, db_path, part = work / f"{backup_id}.tar", work / f"{backup_id}.sqlite", work / f"{backup_id}.rfb"
    try:
        files = []
        with tarfile.open(tar_path, "w") as tar:
            if (cfg.data_dir / "state.sqlite").exists():
                src, dst = sqlite3.connect(cfg.data_dir / "state.sqlite", timeout=30), sqlite3.connect(db_path)
                try:
                    src.backup(dst)
                finally:
                    src.close()
                    dst.close()
                files.append(("state.sqlite", db_path.read_bytes()))
            for rel in _data_files(cfg):
                try:
                    files.append((rel, (cfg.data_dir / rel).read_bytes()))
                except FileNotFoundError:
                    continue
            for rel, data in files:
                _add_bytes(tar, f"data/{rel}", data)
            manifest = {**header, "key_id": k.key_id, "photos": listed,
                        "files": [{"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for rel, data in files]}
            _add_bytes(tar, "manifest.json", json.dumps(manifest).encode())
        with open(tar_path, "rb") as f, open(part, "wb") as out:
            sealed.seal(f, out, k, header)
            out.flush()
            os.fsync(out.fileno())
        os.replace(part, base / f"{backup_id}.rfb")
    finally:
        for p in (tar_path, db_path, part):
            p.unlink(missing_ok=True)
    return header


def run(cfg: Config, kind: str = "manual", progress: Progress = _quiet) -> dict[str, Any]:
    """A backup, then the retention choice's pruning (none when it's Off)."""
    try:
        with _locked(cfg):
            header = _create(cfg, kind, progress, cfg.backup_local_photos == "yes")
            if cfg.backup_keep in KEEP:
                progress("Removing old backups", 95)
                _prune(cfg, cfg.backup_keep)
    except Busy:
        raise
    except Exception as e:
        _save_state(cfg, last={"at": time.time(), "error": str(e)})
        raise
    _save_state(cfg, last={"at": time.time(), "id": header["id"], "error": None})
    return header


def list_backups(cfg: Config) -> list[dict[str, Any]]:
    """Every backup's header, newest first, with `bytes` (its size to download, about)."""
    found = []
    for path in folder(cfg).glob("*.rfb"):
        if not ID.fullmatch(path.stem):
            continue
        try:
            with open(path, "rb") as f:
                header = sealed.read_header(f)
        except (OSError, sealed.Damaged):
            continue
        if header.get("id") == path.stem and isinstance(header.get("created"), (int, float)):
            found.append({**header, "bytes": path.stat().st_size + int(header.get("photo_bytes") or 0)})
    return sorted(found, key=lambda b: b["created"], reverse=True)


def keep(backups: list[dict[str, Any]], choice: str) -> set[str]:
    """The ids a retention choice keeps.

    Daily keeps the last backup of each day; weekly (ISO weeks) and monthly keep the first of
    each, which reaches further back and stays the same all period. "The last N" counts
    periods that have a backup, so a server that was off doesn't lose everything. The newest
    backup is always kept, and so are the PRE_RESTORE_KEEP newest pre-restore backups. Off
    (or an unknown choice) keeps everything."""
    if choice not in KEEP:
        return {b["id"] for b in backups}
    newest_first = sorted(backups, key=lambda b: b["created"], reverse=True)
    kept = {b["id"] for b in [b for b in newest_first if b["kind"] == "pre-restore"][:PRE_RESTORE_KEEP]}
    regular = [b for b in newest_first if b["kind"] != "pre-restore"]
    if not regular:
        return kept
    kept.add(regular[0]["id"])
    periods = (
        (lambda t: t.date(), True),
        (lambda t: tuple(t.isocalendar())[:2], False),
        (lambda t: (t.year, t.month), False),
    )
    for (period, last), n in zip(periods, KEEP[choice]):
        groups: dict[Any, list[dict[str, Any]]] = {}
        for b in regular:
            groups.setdefault(period(datetime.fromtimestamp(b["created"])), []).append(b)
        for p in list(groups)[:n]:
            kept.add(groups[p][0]["id"] if last else groups[p][-1]["id"])
    return kept


def _manifest(cfg: Config, k: sealed.Keys, src: BinaryIO) -> dict[str, Any]:
    work = folder(cfg) / ".tmp"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=work) as t:
        sealed.unseal(src, t, k)
        t.seek(0)
        with tarfile.open(fileobj=t) as tar:
            return json.load(tar.extractfile("manifest.json"))


def manifest(cfg: Config, backup_id: str) -> dict[str, Any]:
    with open(_rfb(cfg, backup_id), "rb") as f:
        return _manifest(cfg, keys(cfg), f)


def _rfb(cfg: Config, backup_id: str) -> Path:
    path = folder(cfg) / f"{backup_id}.rfb"
    if not ID.fullmatch(backup_id) or not path.exists():
        raise BackupError(f"There's no backup {backup_id}.")
    return path


def _prune(cfg: Config, choice: str) -> None:
    backups = list_backups(cfg)
    kept = keep(backups, choice)
    for b in backups:
        if b["id"] not in kept:
            (folder(cfg) / f"{b['id']}.rfb").unlink(missing_ok=True)
    _prune_store(cfg)


def _prune_store(cfg: Config) -> None:
    """Deletes photos no backup references any more, and leftovers of interrupted jobs."""
    base, k = folder(cfg), keys(cfg)
    referenced = set()
    for b in list_backups(cfg):
        try:
            with open(base / f"{b['id']}.rfb", "rb") as f:
                referenced |= {p["blob"] for p in _manifest(cfg, k, f)["photos"]}
        except (OSError, ValueError, KeyError, tarfile.TarError) as e:
            print(f"backups: not pruning photos, couldn't read backup {b['id']}: {e}")
            return
    store = base / "store"
    if store.is_dir():
        for path in store.glob("*/*"):
            if path.name not in referenced:
                path.unlink(missing_ok=True)
        for path in store.glob(".*.tmp"):
            path.unlink(missing_ok=True)
    hashes = read_json(base / "hashes.json") or {}
    if any(v[2] not in referenced for v in hashes.values()):
        write_json(base / "hashes.json", {rel: v for rel, v in hashes.items() if v[2] in referenced})
    shutil.rmtree(base / ".tmp", ignore_errors=True)
    for path in base.glob(".restore-*"):
        if not (path / "journal.json").exists():
            shutil.rmtree(path, ignore_errors=True)
    for path in base.glob(".upload-*"):
        if time.time() - path.stat().st_mtime > 86400:
            path.unlink(missing_ok=True)


def delete(cfg: Config, backup_id: str) -> None:
    with _locked(cfg):
        _rfb(cfg, backup_id).unlink()
        _prune_store(cfg)


def due(cfg: Config, now: Optional[float] = None) -> bool:
    """A nightly backup: after DUE_HOUR, when today has none yet. A failed one retries hourly."""
    if cfg.backup_keep not in KEEP:
        return False
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now)
    if today.hour < DUE_HOUR:
        return False
    last = _state(cfg).get("last") or {}
    if last.get("error") and now - (last.get("at") or 0) < RETRY_SECONDS:
        return False
    return not any(b["kind"] != "pre-restore" and datetime.fromtimestamp(b["created"]).date() == today.date()
                   for b in list_backups(cfg))


def _tree_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def status(cfg: Config) -> dict[str, Any]:
    backups = list_backups(cfg)
    kept = keep(backups, cfg.backup_keep)
    return {
        "backups": backups,
        "last": _state(cfg).get("last"),
        "key_saved": bool(_state(cfg).get("key_saved_at")),
        "will_delete": sum(1 for b in backups if b["id"] not in kept),
        "total_bytes": _tree_bytes(folder(cfg)),
    }


def size(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("bytes", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return ""


def when(ts: float, today: Optional[date] = None) -> str:
    """'Today, 03:00', 'Yesterday, 03:00' or 'Tuesday 1 December, 03:00', in server local time."""
    t = datetime.fromtimestamp(ts)
    today = today or date.today()
    if t.date() == today:
        day = "Today"
    elif t.date() == today - timedelta(days=1):
        day = "Yesterday"
    else:
        day = f"{t:%A} {t.day} {t:%B}" + (f" {t.year}" if t.year != today.year else "")
    return f"{day}, {t:%H:%M}"


# Downloads ----------------------------------------------------------------------------------

def _tar_header(name: str, length: int) -> bytes:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = length, int(time.time()), 0o600
    return info.tobuf(format=tarfile.GNU_FORMAT)


def _padding(length: int) -> int:
    return -length % tarfile.BLOCKSIZE


def bundle(cfg: Config, backup_id: str) -> tuple[int, Iterator[bytes], str]:
    """A backup as one file (size, its bytes, a file name): the header, the sealed .rfb and
    every photo it references, still encrypted."""
    rfb = _rfb(cfg, backup_id)
    with open(rfb, "rb") as f:
        header = sealed.read_header(f)
    blobs = sorted({p["blob"] for p in manifest(cfg, backup_id)["photos"]})
    head = json.dumps(header, indent=2).encode()
    entries: list[tuple[str, Any, int]] = [("reframe-backup.json", head, len(head)), ("backup.rfb", rfb, rfb.stat().st_size)]
    for blob in blobs:
        path = _blob_path(cfg, blob)
        entries.append((f"photos/{blob}", path, path.stat().st_size))
    total = sum(tarfile.BLOCKSIZE + n + _padding(n) for _, _, n in entries) + 2 * tarfile.BLOCKSIZE

    def chunks() -> Iterator[bytes]:
        for name, content, n in entries:
            yield _tar_header(name, n)
            if isinstance(content, bytes):
                yield content
            else:
                with open(content, "rb") as f:
                    for chunk in iter(lambda: f.read(sealed.CHUNK), b""):
                        yield chunk
            yield b"\0" * _padding(n)
        yield b"\0" * (2 * tarfile.BLOCKSIZE)

    name = time.strftime("reframe-backup-%Y%m%d-%H%M.tar", time.localtime(header["created"]))
    return total, chunks(), name


def export(cfg: Config, backup_id: str, path: Path) -> Path:
    _, chunks, name = bundle(cfg, backup_id)
    if path.is_dir():
        path = path / name
    with open(path, "wb") as out:
        for chunk in chunks:
            out.write(chunk)
    return path


# Restore ------------------------------------------------------------------------------------

class _Local:
    def __init__(self, cfg: Config, backup_id: str):
        self.cfg, self.path = cfg, _rfb(cfg, backup_id)
        with open(self.path, "rb") as f:
            self.header = sealed.read_header(f)

    def meta(self) -> BinaryIO:
        return open(self.path, "rb")

    def blob(self, blob: str) -> BinaryIO:
        try:
            return open(_blob_path(self.cfg, blob), "rb")
        except FileNotFoundError:
            raise sealed.Damaged(f"A photo of this backup is missing from {folder(self.cfg) / 'store'}.")

    def close(self) -> None:
        pass


class _Bundle:
    def __init__(self, path: Path):
        try:
            self.tar = tarfile.open(path, "r:")
        except tarfile.TarError:
            raise sealed.Damaged("That isn't a reframe backup file.")
        try:
            with self.meta() as f:
                self.header = sealed.read_header(f)
        except Exception:
            self.tar.close()
            raise

    def _member(self, name: str) -> BinaryIO:
        try:
            f = self.tar.extractfile(name)
        except KeyError:
            f = None
        if f is None:
            raise sealed.Damaged("The backup file is incomplete." if name != "backup.rfb" else "That isn't a reframe backup file.")
        return f

    def meta(self) -> BinaryIO:
        return self._member("backup.rfb")

    def blob(self, blob: str) -> BinaryIO:
        return self._member(f"photos/{blob}")

    def close(self) -> None:
        self.tar.close()


def _source(cfg: Config, source: str):
    if ID.fullmatch(source) and (folder(cfg) / f"{source}.rfb").exists():
        found = _Local(cfg, source)
    elif Path(source).is_file():
        found = _Bundle(Path(source))
    else:
        raise BackupError(f"There's no backup or file {source}.")
    if found.header.get("format") != FORMAT:
        found.close()
        raise BackupError("This backup was made by a newer reframe; update reframe first.")
    return found


def _restore_keys(cfg: Config, header: dict[str, Any], key_text: str) -> sealed.Keys:
    if key_text.strip():
        k = sealed.Keys.from_text(key_text)
        if k.key_id != header.get("key_id"):
            raise sealed.WrongKey("That key doesn't fit this backup.")
        return k
    if key_file(cfg).exists() and keys(cfg).key_id == header.get("key_id"):
        return keys(cfg)
    raise sealed.WrongKey("This backup was made with another key; enter it to restore.")


def check(cfg: Config, source: str, key_text: str = "") -> dict[str, Any]:
    """The backup's header if it can be restored with this key; raises otherwise. Changes nothing."""
    src = _source(cfg, source)
    try:
        _restore_keys(cfg, src.header, key_text)
        return src.header
    finally:
        src.close()


def _stage(cfg: Config, src, k: sealed.Keys, staging: Path, progress: Progress) -> dict[str, Any]:
    """Decrypts and checks everything into staging; nothing in the data dir changes."""
    if src.header.get("photos_included"):
        need, free = int(src.header.get("photo_bytes") or 0) + FREE_MARGIN, shutil.disk_usage(cfg.data_dir).free
        if need > free:
            raise BackupError(f"Not enough free space to restore (needs {size(need)}, {size(free)} free).")
    progress("Checking the backup", 10)
    with tempfile.TemporaryFile(dir=staging) as t:
        with src.meta() as f:
            sealed.unseal(f, t, k)
        t.seek(0)
        with tarfile.open(fileobj=t) as tar:
            manifest = json.load(tar.extractfile("manifest.json"))
            if manifest.get("format") != FORMAT:
                raise BackupError("This backup was made by a newer reframe; update reframe first.")
            for entry in manifest["files"]:
                rel = entry["path"]
                if not _allowed(rel):
                    raise sealed.Damaged(f"The backup holds an unexpected file, {rel}.")
                data = tar.extractfile(f"data/{rel}").read()
                if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise sealed.Damaged("The backup file is damaged.")
                dest = staging / "data" / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                _write_private(dest, data)
    if manifest["photos_included"]:
        albums = staging / "albums"
        albums.mkdir()
        photos = manifest["photos"]
        for n, photo in enumerate(photos):
            parts = Path(photo["path"]).parts
            if len(parts) != 3 or parts[0] != "albums" or ".." in parts or not BLOB.fullmatch(photo["blob"]):
                raise sealed.Damaged(f"The backup holds an unexpected file, {photo['path']}.")
            dest = staging / photo["path"]
            dest.parent.mkdir(exist_ok=True)
            h = k.hasher()
            with src.blob(photo["blob"]) as f, open(dest, "wb") as out:
                sealed.unseal(f, _Writing(out, h), k)
            if h.hexdigest() != photo["blob"]:
                raise sealed.Damaged("A photo in the backup is damaged.")
            # Local album item ids include the mtime: the same mtime means frames keep their copies.
            os.utime(dest, ns=(photo["mtime_ns"], photo["mtime_ns"]))
            progress(f"Checking photos ({n + 1} of {len(photos)})", 10 + 50 * (n + 1) // len(photos))
    (staging / "manifest.json").write_text(json.dumps(manifest))
    return manifest


class _Writing:
    def __init__(self, f: BinaryIO, h):
        self.f, self.h = f, h

    def write(self, data: bytes) -> int:
        self.h.update(data)
        return self.f.write(data)


def _replace_dir(target: Path, staged: Optional[Path], old: Path) -> None:
    if target.exists():
        if old.exists():
            shutil.rmtree(old)
        os.replace(target, old)
    if staged is not None:
        os.replace(staged, target)


def _swap(cfg: Config, staging: Path, manifest: dict[str, Any]) -> None:
    """Moves the staged backup into place. Safe to run again after a crash part way."""
    d, data = cfg.data_dir, staging / "data"
    (staging / "journal.json").write_text(json.dumps({"started": time.time()}))
    names = {f["path"] for f in manifest["files"]}
    for rel in FILES:
        if (data / rel).exists():
            os.replace(data / rel, d / rel)
        elif rel not in names:
            (d / rel).unlink(missing_ok=True)
    for name in DIRS:
        if (data / name).exists():
            _replace_dir(d / name, data / name, staging / f"old-{name}")
        elif not any(n.startswith(f"{name}/") for n in names):
            _replace_dir(d / name, None, staging / f"old-{name}")
    live = d / "state.sqlite"
    if (data / "state.sqlite").exists():
        src, dst = sqlite3.connect(data / "state.sqlite"), sqlite3.connect(live, timeout=30)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
    elif "state.sqlite" not in names and live.exists():
        live.unlink()
    if manifest["photos_included"] and (staging / "albums").exists():
        _replace_dir(d / "albums", staging / "albums", staging / "old-albums")


def _reconcile(cfg: Config) -> None:
    """Makes the sync state match the files on this server after a restore."""
    from .frames import registry
    from .sources import local

    d = cfg.data_dir
    frames = registry.load_all(cfg)
    known = {f.id for f in frames}
    if (d / "frames").is_dir():
        for path in (d / "frames").iterdir():
            if path.is_dir() and path.name not in known:
                shutil.rmtree(path, ignore_errors=True)
    if (d / "agents").is_dir():
        for path in (d / "agents").iterdir():
            if not any(path.name == f"{i}.json" or path.name.startswith(f"{i}-") for i in known):
                path.unlink(missing_ok=True)
    if (d / "state.sqlite").exists():
        db = sqlite3.connect(d / "state.sqlite", timeout=30)
        try:
            if db.execute("SELECT name FROM sqlite_master WHERE name = 'items'").fetchone():
                for frame in frames:
                    _reconcile_frame(cfg, db, frame)
            db.commit()
        finally:
            db.close()
    for album in local.saved_albums(cfg):
        local.album_dir(cfg, album["id"]).mkdir(parents=True, exist_ok=True)
    updates = read_json(d / "updates.json")
    if updates and updates.pop("checked_at", None) is not None:
        write_json(d / "updates.json", updates)


def _reconcile_frame(cfg: Config, db: sqlite3.Connection, frame) -> None:
    from .frames import registry

    rows = db.execute("SELECT album_id, media_id, frame_path FROM items WHERE frame_id = ?", (frame.id,)).fetchall()

    def forget(album_id: str, media_id: str) -> None:
        db.execute("DELETE FROM items WHERE frame_id = ? AND album_id = ? AND media_id = ?", (frame.id, album_id, media_id))

    if frame.shows_slideshow:
        # Copies kept on this server: forget the ones that aren't here, delete the ones nobody
        # owns, and point the rest at this data dir (it may have moved).
        media = registry.web_media_dir(cfg.data_dir, frame.id)
        owned = set()
        for album_id, media_id, frame_path in rows:
            name = Path(frame_path).name
            if (media / name).is_file():
                owned.add(name)
                db.execute("UPDATE items SET frame_path = ? WHERE frame_id = ? AND album_id = ? AND media_id = ?",
                           (str(media / name), frame.id, album_id, media_id))
            else:
                forget(album_id, media_id)
        if media.is_dir():
            for path in media.iterdir():
                if path.is_file() and path.name not in owned:
                    path.unlink(missing_ok=True)
    elif frame.kind == "folder" and Path(frame.folder).is_dir():
        # Never delete files in a folder: they may not be reframe's.
        for album_id, media_id, frame_path in rows:
            if not Path(frame_path).is_file():
                forget(album_id, media_id)
    # Other frames keep their rows: a Cozyla frame that isn't a kiosk yet gets no files, and
    # the rows are what a later sync goes by.


def restore(cfg: Config, source: str, key_text: str = "", progress: Progress = _quiet,
            sync_lock: Optional[ContextManager] = None) -> dict[str, Any]:
    """Restores a backup (an id, or a downloaded file) over this server's data.

    Waits for a running sync and keeps syncs out until done, saves a backup of how things are
    first, then swaps the backup in. Frames get their photos again at the next sync."""
    src = _source(cfg, source)
    try:
        k = _restore_keys(cfg, src.header, key_text)
        with _locked(cfg):
            progress("Waiting for the running sync to finish", 5)
            with sync_lock or nullcontext(), sync.exclusive(cfg, wait=True):
                staging = folder(cfg) / f".restore-{secrets.token_hex(4)}"
                staging.mkdir()
                try:
                    manifest = _stage(cfg, src, k, staging, progress)
                    adopted = not key_file(cfg).exists()
                    if adopted:
                        _write_private(key_file(cfg), (sealed.format_key(k.raw) + "\n").encode(), exclusive=True)
                    progress("Saving a backup of how things are now", 65)
                    _create(cfg, "pre-restore", _quiet, photos=True)
                    progress("Restoring", 85)
                    _swap(cfg, staging, manifest)
                    _reconcile(cfg)
                    (staging / "journal.json").unlink()
                finally:
                    if not (staging / "journal.json").exists():
                        shutil.rmtree(staging, ignore_errors=True)
                choice = (read_json(cfg.data_dir / "settings.json") or {}).get("backup_keep") or cfg.backup_keep
                if choice in KEEP:
                    _prune(cfg, choice)
    finally:
        src.close()
    return {"id": src.header["id"], "created": src.header["created"], "photos_included": src.header.get("photos_included"),
            "adopted_key": adopted, "own_key_kept": not adopted and k.key_id != keys(cfg).key_id}


def recover(cfg: Config) -> None:
    """Finishes a restore that stopped part way through moving files into place."""
    base = folder(cfg)
    if not base.is_dir():
        return
    for staging in base.glob(".restore-*"):
        if (staging / "journal.json").exists() and (staging / "manifest.json").exists():
            print(f"backups: finishing the restore that was interrupted ({staging.name})")
            with _locked(cfg), sync.exclusive(cfg, wait=True):
                _swap(cfg, staging, json.loads((staging / "manifest.json").read_text()))
                _reconcile(cfg)
        shutil.rmtree(staging, ignore_errors=True)
