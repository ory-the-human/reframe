"""Web UI for setup, sign-in and the listing test, so the NAS needs no SSH.

Single-user and meant for the LAN. The first visit sets a password (or none), which
Settings can change; it's kept hashed in web_password.json, and deleting that file
starts setup again. WEB_PASSWORD, when set, overrides it. The password is asked on a
login page and remembered for 30 days in a session cookie. Scripts can send it
with HTTP basic auth instead (any username), and the JSON API also takes API tokens
(tokens.py). This UI can read the photos the source is authorized for.
"""

import collections
import hashlib
import zlib
import hmac
import os
import re
import secrets
import signal
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from functools import wraps
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlparse

import qrcode
import qrcode.image.svg
import requests
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from markupsafe import Markup
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

from . import addon, agent, backups, config, discovery, frames, sealed, snapshots, sources, sync, timeline, tokens, updates, video, viewers
from .frames import kiosk, profiles, registry
from .frames import web as web_frame
from .sources import local, share_link
from .sources.google_ambient.api import AmbientClient
from .sources.google_ambient.auth import TokenStore
from .sources.google_ambient.login import LoginFlow
from .store import read_json, write_json

app = Flask(__name__)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(days=30))
ENGINE_FILE = Path(__file__).parent / "static" / "slideshow-engine.js"
# Open slideshows reload themselves when this differs from the version they were served.
PAGE_VERSION = hashlib.sha256((Path(__file__).parent / "templates" / "slideshow.html").read_bytes()
                              + ENGINE_FILE.read_bytes()).hexdigest()[:12]


def _engine_script() -> Markup:
    """The slideshow engine as a classic script for the page: kiosk WebViews and the agent's
    offline copy of the page get it inline, without its export."""
    source = ENGINE_FILE.read_text(encoding="utf-8")
    script = source.replace("\nexport { start };\n", "\n")
    if script == source or "</script" in script.lower() or re.search(r"^\s*(export|import)\b", script, re.M):
        raise RuntimeError("slideshow-engine.js can't be inlined into the page")
    return Markup(script)


ENGINE_SCRIPT = _engine_script()

_login_lock = threading.Lock()
_login: Optional[LoginFlow] = None
# Results of the last test run, kept in memory to render on the dashboard.
_last_listing: Optional[dict[str, Any]] = None
_frame_checks: dict[str, dict[str, Any]] = {}  # by frame id


def _secret_key() -> bytes:
    path = config.data_dir() / "web_secret"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    return path.read_bytes()


def _password() -> Optional[str]:
    """WEB_PASSWORD, else the stored hash; "" means no password, None not set up yet."""
    if os.environ.get("WEB_PASSWORD"):
        return os.environ["WEB_PASSWORD"]
    saved = read_json(config.data_dir() / "web_password.json")
    return None if saved is None else saved["hash"] or ""


def _password_ok(given: str) -> bool:
    password = _password()
    if os.environ.get("WEB_PASSWORD"):
        return hmac.compare_digest(given.encode(), password.encode())
    return bool(password) and check_password_hash(password, given)


def _save_password(new: Optional[str]) -> None:
    """None chooses no password."""
    # Not werkzeug's default scrypt: Python built against LibreSSL (macOS) lacks hashlib.scrypt.
    write_json(config.data_dir() / "web_password.json", {"hash": new and generate_password_hash(new, "pbkdf2")})


def _session_token(password: str) -> str:
    # Changing the password (or its hash's salt) ends every session.
    return hmac.new(app.secret_key, password.encode(), hashlib.sha256).hexdigest()


def _authorized() -> bool:
    auth = request.authorization
    if auth and auth.type == "basic" and auth.password and _password_ok(auth.password):
        return True
    return hmac.compare_digest(session.get("auth", ""), _session_token(_password()))


@app.before_request
def _protect() -> Optional[Response]:
    # Kiosks can't answer a password prompt; slideshow URLs carry their own
    # secret, and frame agents send their key.
    if request.path.startswith(("/show/", "/agent/")):
        return None
    password = _password()
    json_api = request.path.startswith("/api/")
    ingress = bool(request.environ.get(addon.INGRESS))
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and request.path.startswith("/api/v1/"):
        # A token grants the API only; one that's sent is checked even without a password.
        if not tokens.check(config.load(), token.strip()):
            return api_error(401, "unauthorized", "Unknown or revoked API token")
    elif password != "" and not ingress and request.endpoint not in ("login", "setup", "static") and not (password and _authorized()):
        if json_api:
            return api_error(401, "unauthorized", "Authentication required")
        if "text/html" in request.headers.get("Accept", ""):
            return redirect(url_for("setup" if password is None else "login", next=request.full_path.rstrip("?") if request.method == "GET" else None))
        return Response("Authentication required", 401)
    # Reject cross-site form posts: any page on the internet could otherwise
    # submit to this LAN address from the user's browser.
    if request.method == "POST":
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        # Through Ingress the page is on Home Assistant's address, which it sends as X-Forwarded-Host.
        host = request.headers.get("X-Forwarded-Host", request.host) if ingress else request.host
        if origin and urlparse(origin).netloc != host:
            if json_api:
                return api_error(403, "cross_origin", "Cross-origin request rejected")
            return Response("Cross-origin request rejected", 403)
    return None


# Any change made through the UI or the API that's news to a frame's agent pokes it.
# Agents' own calls don't: they're checking in already.
@app.before_request
def _note_agent_states() -> None:
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.path.startswith(("/agent/", "/show/")):
        g.agent_states = agent.states(config.load())


@app.after_request
def _poke_agents(reply: Response) -> Response:
    if "agent_states" in g:
        agent.poke_changed(config.load(), g.pop("agent_states"))
    return reply


def api_error(status: int, code: str, message: str) -> Response:
    """The JSON API's error reply (api.py)."""
    reply = jsonify(error={"code": code, "message": message})
    reply.status_code = status
    return reply


def _next_page() -> Response:
    target = request.args.get("next", "")
    return redirect(request.script_root + target if target.startswith("/") and not target.startswith(("//", "/\\")) else url_for("index"))


def _log_in() -> None:
    session.permanent = True
    session["auth"] = _session_token(_password())


def _new_password() -> Optional[str]:
    """The new password typed twice in the form, or None after flashing why not."""
    new = request.form.get("new", "")
    if not new or new != request.form.get("again"):
        flash("Type the same password twice" if new else "Choose a password", "error")
        return None
    return new


@app.route("/login", methods=["GET", "POST"])
def login():
    if not _password():
        return redirect(url_for("index"))
    if request.method == "POST":
        if _password_ok(request.form.get("password", "")):
            _log_in()
            return _next_page()
        time.sleep(1)
        flash("Wrong password", "error")
    return render_template("login.html")


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if _password() is not None:
        return redirect(url_for("index"))
    if request.method == "POST":
        if request.form.get("none") == "yes":
            _save_password(None)
            return _next_page()
        if new := _new_password():
            _save_password(new)
            _log_in()
            return _next_page()
    return render_template("setup.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def _qr_svg(data: str) -> Markup:
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return Markup(img.to_string(encoding="unicode"))


app.jinja_env.globals.update(qr_svg=_qr_svg, duration=agent.duration, clock=agent.clock, sparkline=agent.sparkline,
                              adb_states=agent.ADB_STATES, when=backups.when, size=backups.size, backup_kinds=backups.KINDS)
app.jinja_env.filters["hue"] = lambda text: zlib.crc32(text.encode()) % 360


def _guard(view):
    """Turn API/adb exceptions into a flash message instead of a 500 page."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except Exception as e:
            flash(f"{type(e).__name__}: {e}", "error")
            return redirect(request.referrer or url_for("index"))

    return wrapper


def _account_status(cfg: config.Config) -> dict[str, Any]:
    token = read_json(cfg.token_file)
    status: dict[str, Any] = {"signed_in": token is not None, "device": None, "device_error": None}
    if token and "first_obtained_at" in token:
        status["token_age_days"] = (time.time() - token["first_obtained_at"]) / 86400
    saved = read_json(cfg.device_file)
    if token and saved:
        try:
            # devices.get doesn't count toward the 240/day mediaItems.list quota.
            status["device"] = AmbientClient(TokenStore(cfg)).get_device(saved["id"])
        except Exception as e:
            status["device_error"] = str(e)
    return status


def _account(cfg: config.Config) -> Optional[dict[str, Any]]:
    # Sign-in state is specific to the Google Photos Ambient source.
    return _account_status(cfg) if cfg.source == "google_ambient" and cfg.has_client else None


@app.context_processor
def _sidebar() -> dict[str, Any]:
    if request.path.startswith(("/show/", "/agent/", "/login", "/setup")):
        return {}
    return {"nav": _views(config.load()), "logout": bool(_password()) and not request.environ.get(addon.INGRESS)}


@app.get("/")
def index():
    cfg = config.load()
    return render_template(
        "index.html",
        cfg=cfg,
        account=_account(cfg),
        sync_running=_sync_lock.locked(),
        sync_choices=config.SYNC_CHOICES,
        link_services=LINK_SERVICES,
        updates=updates.status(cfg),
        now=time.time(),
    )


@app.post("/updates/agent")
def update_agent():
    ver = updates.approve(config.load())
    if ver:
        flash(f"Kiosk frames will update to agent {ver} within a few minutes.")
    return redirect(url_for("index"))


@app.route("/settings", methods=["GET", "POST"])
def settings():
    cfg = config.load()
    if request.method == "POST":
        changes = {k: request.form.getlist(k)[-1].strip() for k in ("source", "client_id", "device_name", "public_url", "sync_minutes",
                                                                      "check_updates", "auto_update_agent", "backup_keep", "backup_local_photos")
                   if k in request.form}
        try:
            changes.update(_settings_from_form())
        except frames.FrameError as e:
            flash(str(e), "error")
            return redirect(request.referrer or url_for("settings"))
        # The secret is write-only: blank means keep the current one.
        if request.form.get("client_secret", "").strip():
            changes["client_secret"] = request.form["client_secret"].strip()
        config.save_settings(changes)
        if changes.get("auto_update_agent") == "yes":
            updates.approve(config.load())
        return redirect(request.referrer or url_for("settings"))
    if _backup_job.get("done") and not _backup_job.get("shown"):
        _backup_job["shown"] = True
        flash(_backup_job.get("error") or _backup_job.get("result", ""), "error" if _backup_job.get("error") else "ok")
    return _settings_page(cfg)


@app.post("/settings/password")
def password_change():
    if os.environ.get("WEB_PASSWORD"):
        flash("The password is set by WEB_PASSWORD", "error")
    elif _password() and not _password_ok(request.form.get("current", "")):
        time.sleep(1)
        flash("Wrong password", "error")
    elif request.form.get("require") == "no":
        _save_password(None)
    elif new := _new_password():
        _save_password(new)
        _log_in()
    return redirect(url_for("settings", _anchor="password"))


@app.post("/settings/tokens")
def token_create():
    cfg = config.load()
    try:
        token = tokens.create(cfg, request.form.get("name", ""))
    except tokens.TokenError as e:
        flash(str(e), "error")
        return redirect(url_for("settings", _anchor="api-tokens"))
    # Shown in this reply only: not in a redirect's flash, which is kept in the cookie.
    page = _settings_page(cfg, new_token={"name": " ".join(request.form["name"].split()), "token": token})
    return page, {"Cache-Control": "no-store"}


@app.get("/settings/tokens")
def token_page():
    return redirect(url_for("settings", _anchor="api-tokens"))


@app.post("/settings/tokens/revoke")
def token_revoke():
    name = request.form.get("name", "")
    if tokens.revoke(config.load(), name):
        flash(f"Revoked the token {name}.")
    return redirect(url_for("settings", _anchor="api-tokens"))


def _settings_page(cfg: config.Config, new_token: Optional[dict[str, str]] = None) -> str:
    return render_template(
        "settings.html",
        api_tokens=tokens.list_tokens(cfg),
        password="env" if os.environ.get("WEB_PASSWORD") else "on" if _password() else "off",
        new_token=new_token,
        cfg=cfg,
        source_kinds=sources.KINDS,
        settings=config.FRAME_SETTINGS,
        account=_account(cfg),
        login=_login,
        listing=_last_listing,
        latest_diff=snapshots.diff_latest(cfg),
        checked=updates.status(cfg),
        agent_version=kiosk.agent_release(cfg)["version"],
        agent_local=bool(os.environ.get("AGENT_APK")),
        backups=backups.status(cfg),
        backup_key=backups.key(cfg),
        backup_choices=config.BACKUP_KEEP_CHOICES,
        backup_job=_backup_job if _backup_job and not _backup_job.get("done") else None,
        now=time.time(),
    )


@app.post("/albums/add")
def album_add():
    if request.form.get("service", "share_link") != "share_link":
        flash("That service isn't available yet.", "error")
        return redirect(url_for("index"))
    try:
        a = share_link.add(config.load(), request.form.get("url", ""), request.form.get("name", ""))
    except (share_link.ShareLinkError, requests.RequestException) as e:
        flash(f"Couldn't link the album: {e}", "error")
        return redirect(url_for("index"))
    _schedule(a["id"])
    flash(f"Linked {a['name']}. Frames that show every album get it {_soon()}.", "ok")
    return redirect(url_for("album_page", album_id=a["id"]))


@app.post("/albums/new")
def album_new():
    a = local.add(config.load(), request.form.get("name", ""))
    flash(f"Added {a['name']}. Upload its photos here.", "ok")
    return redirect(url_for("album_page", album_id=a["id"]))


def _albums_module(album_id: str):
    return local if album_id.startswith(local.PREFIX) else share_link


@app.post("/albums/<album_id>/rename")
def album_rename(album_id: str):
    try:
        _albums_module(album_id).rename(config.load(), album_id, request.form.get("name", ""))
        flash("Renamed.", "ok")
    except (share_link.ShareLinkError, local.LocalAlbumError) as e:
        flash(str(e), "error")
    return redirect(url_for("album_page", album_id=album_id))


@app.post("/albums/<album_id>/remove")
def album_remove(album_id: str):
    try:
        a = _albums_module(album_id).remove(config.load(), album_id)
        flash(f"Removed {a['name']}. The next sync takes its photos off the frames.", "ok")
    except (share_link.ShareLinkError, local.LocalAlbumError) as e:
        flash(str(e), "error")
    return redirect(url_for("index"))


def _local_album(album_id: str) -> tuple[config.Config, dict[str, str]]:
    cfg = config.load()
    try:
        return cfg, local.find(cfg, album_id)
    except local.LocalAlbumError:
        abort(404)


@app.get("/albums/<album_id>")
def album_page(album_id: str):
    cfg = config.load()
    album = next((a for a in _views(cfg)["albums"] if a["id"] == album_id), None) or abort(404)
    if album["kind"] == "local":
        items = [{"name": p.name, "video": mime.startswith("video/"), "thumb": None if mime.startswith("video/") else _thumb_url(cfg, p),
                  "url": url_for("album_file", album_id=album_id, name=p.name)} for p, mime in local.files(cfg, album_id)]
    else:
        items = [{"name": p.name, "thumb": _thumb_url(cfg, p)} for p in album["photos"] if p.suffix.lower() in IMAGE_SUFFIXES]
    return render_template("album.html", album=album, items=items, sync_running=_sync_lock.locked(),
                           run=sync.last_run(cfg, album_id), now=time.time())


@app.post("/albums/<album_id>/upload")
def album_upload(album_id: str):
    cfg, album = _local_album(album_id)
    uploads = [f for f in request.files.getlist("files") if f.filename and local.media_type(f.filename)]
    for f in uploads:
        local.save_upload(cfg, album_id, f)
    _schedule(album_id)
    flash(f"Uploaded {len(uploads)} files. Frames get them {_soon()}.", "ok")
    return redirect(url_for("album_page", album_id=album_id))


@app.get("/albums/<album_id>/files/<name>")
def album_file(album_id: str, name: str):
    cfg, _ = _local_album(album_id)
    return send_from_directory(local.album_dir(cfg, album_id), name)


@app.post("/albums/<album_id>/files/<name>/delete")
def album_file_delete(album_id: str, name: str):
    cfg, _ = _local_album(album_id)
    (local.album_dir(cfg, album_id) / name).unlink(missing_ok=True)
    _schedule(album_id)
    flash(f"Deleted {name}. It comes off the frames {_soon()}.", "ok")
    return redirect(url_for("album_page", album_id=album_id))


# Held while this process syncs; sync.run's file lock also covers the CLI.
_sync_lock = threading.Lock()
_last_sync = 0.0
# Automatic syncs due soon after an album change: album id (None for all) -> due time.
_pending: dict[Optional[str], float] = {}
# New frames to sync once, even with automatic syncs off: frame id -> due time.
_pending_frames: dict[str, float] = {}


def _schedule(album_id: Optional[str]) -> None:
    _pending[album_id] = time.time() + 60


def _soon() -> str:
    return "in a minute or two" if config.load().sync_interval else "at the next sync"


def _run_sync(reason: str, album: Optional[str] = None, frame: Optional[str] = None) -> bool:
    """Run a sync unless one is running; True if it ran."""
    global _last_sync
    if not _sync_lock.acquire(blocking=False):
        return False
    try:
        if not album and not frame:
            _last_sync = time.time()
        summary = sync.run(config.load(), log=print, album=album, frame=frame)
        failed = sum(1 for f in summary["frames"] if f["error"])
        print(f"sync ({reason}): " + (f"failed: {summary['error']}" if summary["error"]
                                       else f"{len(summary['frames'])} frames, {failed} with errors"))
        return True
    except sync.SyncBusy:
        print(f"sync ({reason}) skipped: a sync is already running")
        return False
    finally:
        _sync_lock.release()


def _tick() -> None:
    for frame_id, due in list(_pending_frames.items()):
        if due <= time.time() and _run_sync("new frame", frame=frame_id) and _pending_frames.get(frame_id) == due:
            del _pending_frames[frame_id]
    interval = config.load().sync_interval
    if not interval:
        return
    if time.time() - _last_sync >= interval:
        _run_sync("scheduled")
    # Kept until it runs, so a busy sync only delays it.
    for album, due in list(_pending.items()):
        if due <= time.time() and _run_sync("album changed", album) and _pending.get(album) == due:
            del _pending[album]


def _sync_loop() -> None:
    time.sleep(30)
    while True:
        try:
            # It may approve an agent update by itself.
            with agent.poking_changes():
                updates.tick(config.load())
        except Exception as e:
            print(f"update check: {type(e).__name__}: {e}")
        try:
            if backups.due(config.load()):
                _start_backup_job("auto")
        except Exception as e:
            print(f"backup: {type(e).__name__}: {e}")
        try:
            _tick()
        except Exception as e:
            print(f"sync loop: {type(e).__name__}: {e}")
        time.sleep(60)


# The backup or restore running in the background, or the last one (with done=True).
_backup_lock = threading.Lock()
_backup_job: dict[str, Any] = {}


def _start_backup_job(action: str, **kwargs: Any) -> bool:
    """Runs a backup (auto, manual) or a restore in a thread; False if one is running."""
    with _backup_lock:
        if _backup_job and not _backup_job.get("done"):
            return False
        _backup_job.clear()
        _backup_job.update(action=action, step="Starting", pct=0, done=False)
    threading.Thread(target=_run_backup_job, args=(action,), kwargs=kwargs, daemon=True).start()
    return True


def _run_backup_job(action: str, source: str = "", key_text: str = "", upload: Optional[Path] = None) -> None:
    global _last_listing
    job = _backup_job

    def progress(step: str, pct: int) -> None:
        job.update(step=step, pct=pct)

    try:
        cfg = config.load()
        if action == "restore":
            with agent.poking_changes():
                r = backups.restore(cfg, source, key_text, progress, sync_lock=_sync_lock)
            _frame_checks.clear()
            _last_listing = None
            cfg = config.load()
            if cfg.sync_interval:
                _pending[None] = time.time()
            job["result"] = (f"Restored the backup from {backups.when(r['created'])}. "
                             + ("Frames get their photos again in a minute or two." if cfg.sync_interval
                                else "Press Sync now on General to give frames their photos again.")
                             + (" This server keeps its own backup key." if r["own_key_kept"] else "")
                             + " If this server's address changed, see the README on kiosk frames.")
        else:
            header = backups.run(cfg, action, progress)
            job["result"] = (f"Backed up, with {header['photo_count']} photos ({backups.size(header['photo_bytes'])})."
                             if header["photos_included"] else "Backed up, without photos.")
        print(f"backup ({action}): {job['result']}")
    except (backups.BackupError, sealed.WrongKey, sealed.Damaged) as e:
        job["error"] = str(e)
    except Exception as e:
        job["error"] = f"{type(e).__name__}: {e}"
    finally:
        if job.get("error"):
            print(f"backup ({action}) failed: {job['error']}")
        if upload:
            upload.unlink(missing_ok=True)
        job.update(pct=100, done=True)


def _backups_page() -> Response:
    return redirect(url_for("settings") + "#backups")


@app.post("/backups/create")
def backup_create():
    if _start_backup_job("manual"):
        flash("Backing up. This page shows when it's done.", "ok")
    else:
        flash("A backup or restore is already running.", "error")
    return _backups_page()


@app.get("/backups/status")
def backup_status():
    return jsonify(dict(_backup_job))


@app.get("/backups/<backup_id>/download")
@_guard
def backup_download(backup_id: str):
    length, chunks, name = backups.bundle(config.load(), backup_id)
    return Response(chunks, mimetype="application/x-tar",
                    headers={"Content-Length": str(length), "Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/backups/<backup_id>/restore")
@_guard
def backup_restore(backup_id: str):
    # Only saved backups by id: a path here would restore any file on the server.
    if not backups.ID.fullmatch(backup_id):
        abort(404)
    backups.check(config.load(), backup_id)
    if not _start_backup_job("restore", source=backup_id):
        flash("A backup or restore is already running.", "error")
    return _backups_page()


@app.post("/backups/<backup_id>/delete")
@_guard
def backup_delete(backup_id: str):
    backups.delete(config.load(), backup_id)
    flash("Deleted the backup.", "ok")
    return _backups_page()


@app.post("/backups/upload")
def backup_upload():
    """A downloaded backup sent as the raw request body, so it streams to the data folder."""
    cfg = config.load()
    backups.folder(cfg).mkdir(parents=True, exist_ok=True)
    path = backups.folder(cfg) / f".upload-{secrets.token_hex(6)}.tar"
    try:
        with open(path, "wb") as out:
            for chunk in iter(lambda: request.stream.read(1 << 20), b""):
                out.write(chunk)
        key_text = request.headers.get("X-Backup-Key", "")
        backups.check(cfg, str(path), key_text)
    except (backups.BackupError, sealed.WrongKey, sealed.Damaged) as e:
        path.unlink(missing_ok=True)
        return jsonify(error=str(e)), 400
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if not _start_backup_job("restore", source=str(path), key_text=key_text, upload=path):
        path.unlink(missing_ok=True)
        return jsonify(error="A backup or restore is already running."), 409
    return jsonify(ok=True)


@app.get("/backups/key.txt")
def backup_key_file():
    cfg = config.load()
    backups.mark_key_saved(cfg)
    text = (f"reframe backup key\n\n{backups.key(cfg)}\n\n"
            "You need it to restore a reframe backup on another machine. Keep it somewhere safe.\n")
    return Response(text, mimetype="text/plain", headers={"Content-Disposition": 'attachment; filename="reframe-backup-key.txt"'})


@app.post("/backups/key/saved")
def backup_key_saved():
    backups.mark_key_saved(config.load())
    return jsonify(ok=True)


def _start_sync(album: Optional[str] = None) -> bool:
    """Syncs every album, or just one, in the background; False if a sync is running."""
    if _sync_lock.locked():
        return False
    threading.Thread(target=_run_sync, args=("album", album) if album else ("now",), daemon=True).start()
    return True


@app.post("/sync")
def sync_now():
    if _start_sync():
        flash("Sync started.", "ok")
    return redirect(url_for("index"))


@app.post("/albums/<album_id>/sync")
def album_sync(album_id: str):
    if _start_sync(album_id):
        flash("Sync started.", "ok")
    return redirect(url_for("album_page", album_id=album_id))


@app.post("/login/start")
@_guard
def login_start():
    global _login
    cfg = config.load()
    if not cfg.has_client:
        flash("Add the Google OAuth client ID and secret first.", "error")
        return redirect(url_for("settings"))
    with _login_lock:
        if _login is None or not _login.active:
            _login = LoginFlow(cfg, new_device=request.form.get("new_device") == "1")
            _login.start_in_background()
    return redirect(url_for("settings"))


@app.get("/login/status")
def login_status():
    # Polled by the dashboard while a sign-in is in progress.
    return {"step": _login.step if _login else None}


@app.post("/login/dismiss")
def login_dismiss():
    global _login
    with _login_lock:
        if _login is not None and not _login.active:
            _login = None
    return redirect(url_for("settings"))


@app.post("/signout")
@_guard
def signout():
    cfg = config.load()
    if request.form.get("forget_device") == "1":
        saved = read_json(cfg.device_file)
        if saved:
            AmbientClient(TokenStore(cfg)).delete_device(saved["id"])
            cfg.device_file.unlink()
    cfg.token_file.unlink(missing_ok=True)
    flash("Signed out.", "ok")
    return redirect(url_for("settings"))


@app.post("/test/list")
@_guard
def test_list():
    global _last_listing
    cfg = config.load()
    source = sources.get_source(cfg)
    _, snapshot, listings = snapshots.take(cfg, source, source.albums())

    n_download = int(request.form.get("download") or 0)
    max_px = frames.largest_max_px(cfg) if n_download else 0
    _last_listing = {
        "taken_at": snapshot["taken_at"],
        "albums": [
            {
                "name": listing.album.name,
                "count": len(listing.items),
                "complete": listing.complete,
                "mimes": collections.Counter(i.mime_type for i in listing.items).most_common(),
                "samples": snapshots.download_samples(
                    source, listing.items[:n_download], cfg.data_dir / "samples", max_px
                )
                if n_download
                else [],
            }
            for listing in listings
        ],
    }
    return redirect(url_for("settings") + "#test")


FRAME_KINDS = {"cozyla_adb": "Cozyla frame", "folder": "Folder", "web": "Browser slideshow", "ha": "Home Assistant"}
# The Add frame choices: "kiosk" adds a cozyla_adb frame and sets it up as a kiosk.
ADD_KINDS = {"kiosk": "Cozyla frame", "web": "Browser slideshow", "ha": "Home Assistant", "folder": "Folder or mounted share"}
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")
THUMB_DIRS = ("albums", "frames", "agents")


def _thumb_url(cfg: config.Config, path: Optional[Path]) -> Optional[str]:
    if not path:
        return None
    return url_for("thumb", rel=path.relative_to(cfg.data_dir).as_posix(), t=int(path.stat().st_mtime))


def _first_image(paths) -> Optional[Path]:
    return next((p for p in paths if p.suffix.lower() in IMAGE_SUFFIXES), None)


@app.get("/thumb/<path:rel>")
def thumb(rel: str):
    cfg = config.load()
    src = (cfg.data_dir / rel).resolve()
    if not src.is_file() or not any(src.is_relative_to((cfg.data_dir / d).resolve()) for d in THUMB_DIRS):
        abort(404)
    out = cfg.data_dir / "thumbs" / f"{hashlib.sha1(rel.encode()).hexdigest()}.jpg"
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        out.parent.mkdir(exist_ok=True)
        with Image.open(src) as img:
            small = ImageOps.exif_transpose(img)
            small.thumbnail((240, 240))
            small.convert("RGB").save(out, "JPEG", quality=80)
    return send_file(out, max_age=86400)


SHOWING_PX = 1280


def showing_image(cfg: config.Config, frame: registry.FrameConfig) -> Optional[Path]:
    """A JPEG of what the frame shows, made from this server's copy (a still for a video); None if unknown."""
    item = agent.slideshow(cfg, frame)["showing"]
    media = registry.web_media_dir(cfg.data_dir, frame.id)
    kinds = {m["name"]: m["type"] for m in web_frame.list_media(media)}
    if not item or item["id"] not in kinds:
        return None
    src = media / item["id"]
    out = cfg.data_dir / "thumbs" / f"showing-{hashlib.sha1(f'{frame.id}/{src.name}'.encode()).hexdigest()}.jpg"
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    try:
        if kinds[src.name] == "video":
            video.still(src, tmp, SHOWING_PX)
        else:
            with Image.open(src) as img:
                small = ImageOps.exif_transpose(img)
                small.thumbnail((SHOWING_PX, SHOWING_PX))
                small.convert("RGB").save(tmp, "JPEG", quality=85)
    except (OSError, RuntimeError) as e:
        app.logger.warning("showing image of %s: %s", src, e)
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(out)
    return out


def _views(cfg: config.Config) -> dict[str, Any]:
    """Every frame and album as the pages and the sidebar show them, built once per request."""
    if "views" not in g:
        all_frames = frames.load_all(cfg)
        albums, error = _all_albums(cfg)
        run = sync.last_run(cfg)
        album_views = _album_views(cfg, albums, all_frames)
        counts = sync.counts(cfg)
        g.views = {"frames": [_frame_view(cfg, f, run, counts, album_views) for f in all_frames],
                   "albums": album_views, "albums_error": error, "run": run}
    return g.views


def _frame_run(run: Optional[dict[str, Any]], frame: registry.FrameConfig) -> Optional[dict[str, Any]]:
    """The frame's part of a sync run's summary."""
    return next((r for r in run["frames"] if r["frame"] == frame.name), None) if run else None


def _frame_status(frame: registry.FrameConfig, health: Optional[dict[str, Any]], synced: Optional[dict[str, Any]],
                  ago: bool = True) -> tuple[str, str]:
    if frame.needs_kiosk:
        return "warn", "Needs kiosk setup"
    if synced and synced["error"]:
        return "error", "Sync failed"
    failed = sum(a["failed"] for a in synced["albums"]) if synced else 0
    if failed:
        return "warn", f"{failed} photo{'s' * (failed != 1)} failed to sync"
    if frame.agent_key:
        if not health:
            return "off", "No report yet"
        if health["online"]:
            return "ok", "Online"
        return "off", f"Offline, seen {agent.duration(health['age'])} ago" if ago else "Offline"
    if frame.kind == "ha":
        # A card only plays while a dashboard shows it: not being shown is normal.
        n = viewers.view(frame.id)["count"]
        return ("ok", f"Showing on {n} screen{'s' * (n != 1)}") if n else ("off", "Not on screen")
    return ("ok", "Synced") if synced else ("off", "Not synced yet")


def _frame_view(cfg: config.Config, frame: registry.FrameConfig, run: Optional[dict[str, Any]], counts: dict[str, int],
                albums: list[dict[str, Any]]) -> dict[str, Any]:
    health = agent.health(cfg, frame) if frame.agent_key else None
    synced = _frame_run(run, frame)
    shot = agent.screenshot_file(cfg, frame.id)
    media = registry.web_media_dir(cfg.data_dir, frame.id)
    own = _first_image(media / m["name"] for m in web_frame.list_media(media))
    cover = next((a["thumb"] for a in albums if a["thumb"] and frame.shows(a["id"])), None)
    kind = FRAME_KINDS.get(frame.kind, frame.kind)
    count, n = counts.get(frame.id, 0), len(frame.albums)
    return {
        "frame": frame,
        "kind_label": kind,
        "subtitle": f"{kind}, {count} photos from " + (f"{n} album{'s' * (n != 1)}" if n else "every album"),
        "status": _frame_status(frame, health, synced),
        "synced": synced,
        "count": count,
        "thumb": _thumb_url(cfg, shot if shot.exists() else own) or cover,
        "slideshow_url": _slideshow_url(cfg, frame.key) if frame.shows_slideshow and frame.key else None,
        "check": _frame_checks.get(frame.id),
        "health": health,
        "screen": agent.screen(cfg, frame, health),
        "slideshow": agent.slideshow(cfg, frame),
        "viewers": viewers.view(frame.id) if frame.kind == "ha" else None,
    }


def _album_choices(cfg: config.Config, frame: Optional[registry.FrameConfig]) -> tuple[list[dict[str, str]], Optional[str]]:
    """Albums a frame can pick from, plus an error if the source couldn't be asked."""
    saved = frame.albums if frame else []
    try:
        offered = [{"id": a.id, "name": a.name} for a in sources.get_source(cfg).albums()]
    except Exception as e:
        return saved, str(e)
    # Keep picks the source no longer offers visible, so they can be unticked.
    known = {a["id"] for a in offered}
    return offered + [a for a in saved if a["id"] not in known], None


def _all_albums(cfg: config.Config) -> tuple[list[dict[str, str]], Optional[str]]:
    """Every album frames can show, plus an error; only the local ones if the source can't be asked."""
    try:
        return [{"id": a.id, "name": a.name, "service": a.service} for a in sources.get_source(cfg).albums()], None
    except Exception as e:
        return [{**a, "service": "local"} for a in local.saved_albums(cfg)], str(e)


ALBUM_KINDS = {"local": "Local album", "share_link": "Google Photos album (link)", "google_ambient": "Google Photos album"}
# Offered by Link external album; the disabled ones are shown as coming later.
LINK_SERVICES = {"share_link": "Google Photos link", "google_signin": "Sign in to Google Photos (coming later)",
                 "immich": "Immich (coming later)"}


def _album_views(cfg: config.Config, albums: list[dict[str, str]], all_frames: list[registry.FrameConfig]) -> list[dict[str, Any]]:
    counts, synced = sync.album_counts(cfg), sync.album_files(cfg)
    views = []
    for a in albums:
        kind = a["service"]
        photos = [p for p, _ in local.files(cfg, a["id"])] if kind == "local" else synced.get(a["id"], [])
        views.append({**a, "kind": kind, "kind_label": ALBUM_KINDS[kind], "photos": photos,
                      "count": len(photos) if kind == "local" else counts.get(a["id"]),
                      "thumb": _thumb_url(cfg, _first_image(photos)),
                      "frames": [f for f in all_frames if f.shows(a["id"])]})
    return views


def _show_album(frame: registry.FrameConfig, album: dict[str, str], show: bool, all_albums: list[dict[str, str]]) -> None:
    """Show or hide one album on a frame; hiding one from an all-albums frame lists the others."""
    if not show:
        frame.albums = [a for a in frame.albums or all_albums if a["id"] != album["id"]]
    elif album["id"] not in frame.album_ids:
        frame.albums.append(album)


def _checked_settings(values: dict[str, str]) -> dict[str, str]:
    """Frame setting values by key, raising FrameError for the first invalid one."""
    for key, value in values.items():
        setting = config.FRAME_SETTING.get(key)
        if setting is None:
            raise frames.FrameError(f"no frame setting {key!r}")
        error = setting.check(value)
        if error:
            raise frames.FrameError(error)
    return values


def _settings_from_form() -> dict[str, str]:
    """The frame settings a form carries, validated; settings it doesn't carry are left out."""
    return _checked_settings({s.key: v for s in config.FRAME_SETTINGS if (v := s.from_form(request.form)) is not None})


def _change_frame(cfg: config.Config, frame: registry.FrameConfig, fields: Mapping[str, str],
                  settings: Callable[[], dict[str, str]]) -> registry.FrameConfig:
    """Sets the name, address and folder `fields` carries, then the validated `settings()`."""
    for field in ("name", "address", "folder"):
        if field in fields:
            setattr(frame, field, fields[field].strip())
    frame.display.update(settings())
    # Only values that differ from the default are the frame's own.
    frame.display = {k: v for k, v in frame.display.items() if v and v != cfg.defaults.get(k)}
    return frame


def _frame_from_form(cfg: config.Config, frame: registry.FrameConfig) -> registry.FrameConfig:
    return _change_frame(cfg, frame, request.form, _settings_from_form)


def _frame_form(cfg: config.Config, frame: registry.FrameConfig):
    job = _kiosk_jobs.get(frame.id)
    if job and job.get("done"):
        _kiosk_jobs.pop(frame.id, None)
        flash(job.get("error") or job.get("result", ""), "error" if job.get("error") else "ok")
        job = None
    views = _views(cfg)
    by_id = {a["id"]: a for a in views["albums"]}
    choices, albums_error = _album_choices(cfg, frame)
    return render_template(
        "frame.html",
        frame=frame,
        view=next(v for v in views["frames"] if v["frame"].id == frame.id),
        kiosk_job=job,
        albums=[{**by_id.get(a["id"], {}), **a} for a in choices],
        albums_error=albums_error,
        settings=config.settings_for(frame),
        values=registry.settings(cfg, frame),
        screenshot=agent.screenshot(cfg, frame) if frame.agent_key else None,
        reboot_requested=bool(frame.agent_key) and agent.requested(cfg, frame, "reboot"),
        kiosk_home=agent.home_url(cfg, frame) if frame.is_kiosk else None,
        profile=_profile(frame),
    )


def _profile(frame: registry.FrameConfig) -> profiles.Profile:
    """The frame's profile for wording on its page; the default one if this server doesn't know it."""
    return profiles.PROFILES.get(frame.kiosk.get("profile"), profiles.DEFAULT)


def _new_frame(choice: str) -> registry.FrameConfig:
    """An unsaved frame of one of the ADD_KINDS."""
    return registry.FrameConfig(id="", name="", kind="cozyla_adb" if choice == "kiosk" else choice)


def _albums_by_id(cfg: config.Config, frame: Optional[registry.FrameConfig], ids: list[str]) -> list[dict[str, str]]:
    """The albums `ids` name, as a frame keeps them. 404 for one the frame can't pick;
    FrameError if the source can't be asked."""
    offered, error = _album_choices(cfg, frame)
    choices = {a["id"]: a for a in offered}
    unknown = [i for i in ids if i not in choices]
    if unknown and error:
        raise frames.FrameError(f"Couldn't load albums from the source: {error}")
    if unknown:
        abort(404, f"no album {unknown[0]!r}")
    return [choices[i] for i in dict.fromkeys(ids)]


def _add_frame(cfg: config.Config, frame: registry.FrameConfig, choice: str) -> registry.FrameConfig:
    """Saves a new frame; a Cozyla frame then starts its kiosk setup. Raises FrameError."""
    if choice == "kiosk":
        _public_base(cfg)
    added = registry.add(cfg, frame.name, frame.kind, address=frame.address, folder=frame.folder, albums=frame.albums)
    if choice == "kiosk":
        _start_kiosk_job(cfg, added, deprovisioning=False)
    else:
        _pending_frames[added.id] = time.time()
    return added


@app.route("/frames/new", methods=["GET", "POST"])
def frame_new():
    cfg = config.load()
    choice = request.values.get("kind", "kiosk")
    choice = choice if choice in ADD_KINDS else "kiosk"
    frame = _new_frame(choice)
    if request.method == "POST":
        try:
            album = request.form.get("album", "") if choice == "ha" else ""
            frame.albums = _albums_by_id(cfg, None, [album]) if album else []
            added = _add_frame(cfg, _frame_from_form(cfg, frame), choice)
        except frames.FrameError as e:
            flash(str(e), "error")
        else:
            if choice == "kiosk":
                flash(f"Added {added.name}. Setting it up as a kiosk…", "ok")
            elif choice == "ha":
                flash(f"Added {added.name}. Add a reframe frame card to a Home Assistant dashboard to show it.", "ok")
            else:
                flash(f"Added {added.name}. It shows every album; pick some below to show only those.", "ok")
            return redirect(url_for("frame_edit", frame_id=added.id))
    albums = _album_choices(cfg, None)[0] if choice == "ha" else []
    return render_template("frame_new.html", frame=frame, choice=choice, kinds=ADD_KINDS,
                           albums={"": "Every album", **{a["id"]: a["name"] for a in albums}},
                           album=request.form.get("album", ""))


def _find_frame(cfg: config.Config, frame_id: str) -> registry.FrameConfig:
    try:
        return registry.find(frames.load_all(cfg), frame_id)
    except frames.FrameError:
        abort(404)


@app.route("/frames/<frame_id>", methods=["GET", "POST"])
def frame_edit(frame_id: str):
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    if request.method == "POST":
        try:
            _frame_from_form(cfg, frame)
            registry.update(cfg, frame)
        except frames.FrameError as e:
            flash(str(e), "error")
        return redirect(request.referrer or url_for("frame_edit", frame_id=frame_id))
    return _frame_form(cfg, frame)


def _switched(name: str) -> bool:
    # A switch posts a hidden "no" before its checkbox's "yes".
    return request.form.getlist(name)[-1:] == ["yes"]


def _set_albums(cfg: config.Config, frame: registry.FrameConfig, album_id: Optional[str], on: bool) -> None:
    """Show every album (album_id None), or show or hide one. 404 for an album the
    frame can't pick; FrameError when it can't be done now."""
    albums, error = _album_choices(cfg, frame)
    every = album_id is None
    album = None if every else next((a for a in albums if a["id"] == album_id), None) or abort(404, f"no album {album_id!r}")
    if error and not on and (every or not frame.albums):
        # A list made now would leave out the albums the source didn't return.
        raise frames.FrameError(f"Couldn't load albums from the source: {error}")
    if album and not on and frame.album_ids == {album["id"]}:
        raise frames.FrameError(f"{frame.name} shows only this album; turn on another album or Every album first.")
    if every:
        frame.albums = [] if on else albums
    else:
        _show_album(frame, album, on, albums)
    registry.update(cfg, frame)
    if on:
        _schedule(album and album["id"])


@app.post("/frames/<frame_id>/albums")
def frame_albums(frame_id: str):
    """Show every album, or show or hide one; the frame and album pages both post here."""
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    every = "every" in request.form
    try:
        _set_albums(cfg, frame, None if every else request.form.get("album", ""), _switched("every" if every else "show"))
    except frames.FrameError as e:
        flash(str(e), "error")
    return redirect(request.referrer or url_for("frame_edit", frame_id=frame_id))


def _remove_frame(cfg: config.Config, frame_id: str) -> None:
    registry.remove(cfg, frame_id)
    _frame_checks.pop(frame_id, None)
    viewers.forget(frame_id)


@app.post("/frames/<frame_id>/delete")
def frame_delete(frame_id: str):
    cfg = config.load()
    try:
        _remove_frame(cfg, frame_id)
    except frames.FrameError as e:
        flash(str(e), "error")
        return redirect(url_for("frame_edit", frame_id=frame_id))
    flash("Frame removed.", "ok")
    return redirect(url_for("index"))


@app.post("/frames/<frame_id>/screenshot")
def frame_screenshot(frame_id: str):
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    agent.request(cfg, frame, "screenshot")
    flash("Asked the frame for a screenshot. It arrives within a minute; reload this page.", "ok")
    return redirect(url_for("frame_edit", frame_id=frame_id))


@app.post("/frames/<frame_id>/reboot")
def frame_reboot(frame_id: str):
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    agent.request(cfg, frame, "reboot")
    flash("Asked the frame to reboot.", "ok")
    return redirect(url_for("frame_edit", frame_id=frame_id))


@app.post("/frames/<frame_id>/screen")
def frame_screen(frame_id: str):
    """Turn the screen on or off until the schedule switches, or go back to the schedule."""
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    to = request.form.get("to")
    try:
        if to in ("on", "off"):
            agent.set_hold(cfg, frame, to == "on")
        elif to == "schedule":
            agent.clear_hold(cfg, frame)
        else:
            abort(400)
    except frames.FrameError as e:
        flash(str(e), "error")
    return redirect(url_for("frame_edit", frame_id=frame_id))


@app.post("/frames/<frame_id>/screen/schedule")
def frame_screen_follow(frame_id: str):
    """The Follow schedule switch: as PUT /api/v1/frames/<id>/screen/schedule."""
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    follow = request.form.getlist("follow")
    if not follow or follow[-1] not in ("yes", "no"):
        abort(400)
    try:
        agent.set_follow_schedule(cfg, frame, follow[-1] == "yes")
    except frames.FrameError as e:
        flash(str(e), "error")
    return redirect(url_for("frame_edit", frame_id=frame_id))


@app.post("/frames/<frame_id>/slideshow")
def frame_slideshow(frame_id: str):
    """Pause, play, next or previous on a kiosk's or Home Assistant frame's slideshow."""
    cfg = config.load()
    frame = _find_frame(cfg, frame_id)
    try:
        agent.slideshow_action(cfg, frame, request.form.get("action", ""))
    except ValueError:
        abort(400)
    except frames.FrameError as e:
        flash(str(e), "error")
    return redirect(url_for("frame_edit", frame_id=frame_id))


@app.get("/frames/<frame_id>/showing.jpg")
def frame_showing_jpg(frame_id: str):
    cfg = config.load()
    path = showing_image(cfg, _find_frame(cfg, frame_id))
    if not path:
        abort(404)
    return send_file(path, mimetype="image/jpeg", max_age=0)


@app.get("/frames/<frame_id>/screenshot.png")
def frame_screenshot_png(frame_id: str):
    path = agent.screenshot_file(config.load(), frame_id)
    return send_from_directory(path.parent, path.name, max_age=0)


def _check_frame(cfg: config.Config, frame_id: str) -> dict[str, Any]:
    """Whether this server can reach the frame; kept for its page."""
    try:
        frame = registry.find(frames.load_all(cfg), frame_id)
        _frame_checks[frame_id] = {"ok": True, "info": frames.build(cfg, frame).check()}
    except Exception as e:
        _frame_checks[frame_id] = {"ok": False, "error": str(e)}
    return _frame_checks[frame_id]


@app.post("/frames/<frame_id>/check")
def frame_check(frame_id: str):
    _check_frame(config.load(), frame_id)
    return redirect(url_for("frame_edit", frame_id=frame_id))


def _public_base(cfg: config.Config) -> str:
    """The server's address as frames see it, for links written onto them."""
    if cfg.public_url:
        return cfg.public_url.rstrip("/")
    if request.environ.get(addon.INGRESS):
        raise frames.FrameError("set \"Address frames use to reach this server\" in Settings: frames can't use Home Assistant's address")
    host = urlparse(request.host_url).hostname or ""
    if host in ("localhost", "127.0.0.1", "::1"):
        raise frames.FrameError(
            "this page was opened as localhost, which a frame can't reach: set "
            "\"Address frames use to reach this server\" in Settings, or open this page by its network address"
        )
    return request.host_url.rstrip("/")


def _slideshow_url(cfg: config.Config, key: str) -> str:
    """A frame's slideshow link, at the address frames use (without the UI's path prefix)."""
    return (cfg.public_url.rstrip("/") or request.host_url.rstrip("/")) + url_for("slideshow", key=key)[len(request.script_root):]


# Kiosk setups and restores in progress or just finished, by frame id. They take
# about a minute, so they run in the background and the frame's page polls them.
_kiosk_jobs: dict[str, dict[str, Any]] = {}
_kiosk_lock = threading.Lock()


@agent.poking_changes()
def _run_kiosk_job(cfg: config.Config, frame: registry.FrameConfig, deprovisioning: bool, server: str) -> None:
    job = _kiosk_jobs[frame.id]

    def progress(step: str, pct: int) -> None:
        job.update(step=step, pct=pct)

    def save(state: dict[str, Any]) -> None:
        frame.kiosk = state
        registry.update(cfg, frame)

    try:
        if deprovisioning:
            back_to = _profile(frame).back_to
            kiosk.deprovision(cfg, frame.id, frame.address, frame.kiosk, progress)
            save({})
            job["result"] = f"{frame.name} is back to {back_to}."
        else:
            agent_key = agent.ensure_key(cfg, frame)
            save(kiosk.provision(cfg, frame.id, frame.address, server, frame.key, agent_key, frame.kiosk, save, progress))
            job["result"] = f"{frame.name} is now a reframe kiosk."
    except Exception as e:
        job["error"] = f"{type(e).__name__}: {e}"
    finally:
        job.update(pct=100, done=True)


def _kiosk_action(frame_id: str, deprovisioning: bool):
    cfg = config.load()
    return _start_kiosk(cfg, _find_frame(cfg, frame_id), deprovisioning)


def _start_kiosk(cfg: config.Config, frame: registry.FrameConfig, deprovisioning: bool):
    try:
        _start_kiosk_job(cfg, frame, deprovisioning)
    except frames.FrameError as e:
        flash(str(e), "error")
    return redirect(url_for("frame_edit", frame_id=frame.id))


def _start_kiosk_job(cfg: config.Config, frame: registry.FrameConfig, deprovisioning: bool) -> dict[str, Any]:
    """Sets a Cozyla frame up as a kiosk, or restores it, in the background unless that's running
    already; the job. Raises FrameError if frames can't be given this server's address."""
    if frame.kind != "cozyla_adb":
        abort(400, "only Cozyla frames can be set up as kiosks")
    server = ""
    if not deprovisioning:
        if not frame.key:
            frame.key = secrets.token_urlsafe(18)
            registry.update(cfg, frame)
        server = _public_base(cfg)
    with _kiosk_lock:
        running = _kiosk_jobs.get(frame.id)
        if not (running and not running.get("done")):
            _kiosk_jobs[frame.id] = {
                "action": "restore" if deprovisioning else "setup",
                "step": "Starting",
                "pct": 0,
                "done": False,
            }
            threading.Thread(target=_run_kiosk_job, args=(cfg, frame, deprovisioning, server), daemon=True).start()
        return _kiosk_jobs[frame.id]


@app.get("/frames/<frame_id>/kiosk/status")
def frame_kiosk_status(frame_id: str):
    return _kiosk_jobs.get(frame_id) or {}


@app.post("/frames/<frame_id>/kiosk/provision")
def frame_kiosk_provision(frame_id: str):
    return _kiosk_action(frame_id, deprovisioning=False)


@app.post("/frames/<frame_id>/kiosk/deprovision")
def frame_kiosk_deprovision(frame_id: str):
    return _kiosk_action(frame_id, deprovisioning=True)


def _web_frame(key: str) -> tuple[config.Config, registry.FrameConfig]:
    cfg = config.load()
    frame = registry.by_key(frames.load_all(cfg), key)
    if frame is None:
        abort(404)
    return cfg, frame


def _slideshow_page(key: str) -> str:
    return render_template("slideshow.html", key=key, page_version=PAGE_VERSION, engine=ENGINE_SCRIPT)


@app.get("/show/<key>")
def slideshow(key: str):
    _web_frame(key)
    return _slideshow_page(key)


@app.get("/show/<key>/playlist")
def slideshow_playlist(key: str):
    # Polled by the slideshow, so new photos and setting changes show up without a reload.
    return _playlist(*_web_frame(key))


def _playlist(cfg: config.Config, frame: registry.FrameConfig) -> dict[str, Any]:
    media_dir = registry.web_media_dir(cfg.data_dir, frame.id)
    media = web_frame.list_media(media_dir)
    taken = sync.taken(cfg, frame.id)
    playlist = {"display": frames.display_for(cfg, frame), "page_version": PAGE_VERSION, "items": [{**m, "taken": taken.get(m["name"])} for m in media]}
    if frame.kind == "ha":
        playlist["timeline"] = {**timeline.state(cfg, frame),
                                "slides": timeline.slides(frame.id, media_dir, media, playlist["display"])}
    if frame.is_kiosk and updates.hint(cfg):
        # The kiosk may play the agent's local copy, so give the server's address as frames see it.
        url = urlparse(frame.kiosk.get("start_url") or cfg.public_url)
        playlist["update"] = f"{url.scheme}://{url.netloc}"
    return playlist


@app.get("/show/<key>/media/<name>")
def slideshow_media(key: str, name: str):
    cfg, frame = _web_frame(key)
    return send_from_directory(registry.web_media_dir(cfg.data_dir, frame.id), name, max_age=86400)


def _agent_frame() -> tuple[config.Config, registry.FrameConfig]:
    cfg = config.load()
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    frame = registry.by_agent_key(frames.load_all(cfg), key) if scheme.lower() == "bearer" and key else None
    if frame is None:
        abort(401)
    return cfg, frame


@app.get("/agent/v1/config")
def agent_config():
    cfg, frame = _agent_frame()
    return agent.agent_config(cfg, frame)


@app.get("/agent/v1/apk")
def agent_apk():
    cfg, _ = _agent_frame()
    return send_file(kiosk.agent_apk(cfg), mimetype="application/vnd.android.package-archive")


@app.post("/agent/v1/report")
def agent_report():
    cfg, frame = _agent_frame()
    if (request.content_length or 0) > agent.MAX_REPORT_BYTES:
        abort(413)
    report = request.get_json(silent=True)
    if not isinstance(report, dict):
        abort(400)
    agent.save_report(cfg, frame, report)
    # The agent fetches its config again when this changes.
    reply = {"ok": True, "config_version": agent.agent_config(cfg, frame)["version"]}
    for what in ("screenshot", "reboot"):
        if agent.wanted(cfg, frame, what):
            reply[what] = True
    actions = agent.take_actions(cfg, frame)
    if actions:
        reply["slideshow_actions"] = actions
    return reply


@app.get("/agent/v1/slideshow")
def agent_slideshow():
    # The agent keeps a copy of this and the files, and serves the slideshow on the frame.
    cfg, frame = _agent_frame()
    return {**_playlist(cfg, frame), "page": _slideshow_page(frame.key)}


@app.get("/agent/v1/media/<name>")
def agent_media(name: str):
    cfg, frame = _agent_frame()
    return send_from_directory(registry.web_media_dir(cfg.data_dir, frame.id), name)


@app.post("/agent/v1/display")
def agent_display():
    # Set on the frame's own settings panel; the server stays the source of truth.
    cfg, frame = _agent_frame()
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict):
        abort(400)
    agent.save_display(cfg, frame, changes)
    return {"ok": True}


@app.post("/agent/v1/screenshot")
def agent_screenshot():
    cfg, frame = _agent_frame()
    if (request.content_length or 0) > agent.MAX_SCREENSHOT_BYTES:
        abort(413)
    agent.save_screenshot(cfg, frame, request.get_data())
    return {"ok": True}


def serve(host: str, port: int) -> None:
    from waitress import serve as waitress_serve

    app.secret_key = _secret_key()
    if addon.active() and (ingress_port := addon.configure(port)):
        addon.serve_ingress(app, ingress_port)
    cfg = config.load()
    backups.recover(cfg)
    threading.Thread(target=_sync_loop, daemon=True).start()
    announcing = discovery.start(cfg, host, port, updates.server_version())
    if threading.current_thread() is threading.main_thread():
        # Docker stops containers with SIGTERM: exit through `finally` to say goodbye on the network.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"reframe web UI on http://{host}:{port}")
    try:
        # Waitress caps request bodies at 1 GiB; a few phone videos in one upload can be more.
        waitress_serve(app, host=host, port=port, threads=4, max_request_body_size=10 << 30)
    finally:
        if announcing:
            announcing.join(timeout=5)
        discovery.stop()


from . import api  # noqa: E402,F401  registers /api/v1 on app
