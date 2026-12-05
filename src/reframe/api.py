"""The JSON API at /api/v1, for scripts and the Home Assistant integration (docs/api.md).

It asks for the web UI's password and calls the same functions as its pages. POSTs
must send Content-Type: application/json: a form on another site can't, and a script
on one can't without a CORS preflight, which this server never answers. GET replies
carry an ETag, so a poll that sends If-None-Match gets a bare 304 when nothing changed.
"""

import json
import os
import time
from typing import Any, Optional

from flask import Blueprint, Response, jsonify, request, send_file, send_from_directory, url_for
from werkzeug.exceptions import HTTPException

from . import agent, config, discovery, frames, sync, updates, viewers, web
from .frames import kiosk, registry
from .sources import local

bp = Blueprint("api", __name__, url_prefix="/api/v1")

CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
         409: "conflict", 413: "too_large", 415: "json_required", 500: "server_error"}


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = ""):
        super().__init__(message)
        self.status, self.code = status, code or CODES[status]


@bp.errorhandler(ApiError)
def _api_error(e: ApiError) -> Response:
    return web.api_error(e.status, e.code, str(e))


@bp.errorhandler(frames.FrameError)
def _invalid(e: frames.FrameError) -> Response:
    return web.api_error(400, "invalid", str(e))


@web.app.errorhandler(HTTPException)
def _http_error(e: HTTPException):
    if not request.path.startswith("/api/"):
        return e
    message = e.description or ""
    original = getattr(e, "original_exception", None)
    if original is not None:
        message = f"{type(original).__name__}: {original}"
    return web.api_error(e.code or 500, CODES.get(e.code or 500, "error"), message)


@bp.before_request
def _json_only() -> Optional[Response]:
    # Browsers ask before sending PATCH or DELETE to another site; a POST they send as is.
    if request.method == "POST" and request.mimetype != "application/json":
        return web.api_error(415, "json_required", "Send Content-Type: application/json")
    return None


@bp.after_request
def _etag(reply: Response) -> Response:
    if request.method == "GET" and reply.status_code == 200 and reply.is_json:
        reply.add_etag()
        reply.headers["Cache-Control"] = "no-cache"
        return reply.make_conditional(request)
    return reply


def _body(*allowed: str) -> dict[str, Any]:
    """The request's JSON object; only the `allowed` keys."""
    body = request.get_json(silent=True) if request.get_data() else {}
    if not isinstance(body, dict):
        raise ApiError(400, "The body must be a JSON object")
    unknown = set(body) - set(allowed)
    if unknown:
        raise ApiError(400, f"Unknown fields: {', '.join(sorted(unknown))}")
    return body


def _text(body: dict[str, Any], key: str) -> str:
    value = body.get(key, "")
    if not isinstance(value, str):
        raise ApiError(400, f"{key} must be a string")
    return value


def _find(cfg: config.Config, frame_id: str) -> registry.FrameConfig:
    try:
        return registry.find(frames.load_all(cfg), frame_id)
    except frames.FrameError:
        raise ApiError(404, f"No frame {frame_id!r}") from None


def _slideshow_frame(cfg: config.Config, frame_id: str) -> registry.FrameConfig:
    frame = _find(cfg, frame_id)
    if not frame.shows_slideshow:
        raise ApiError(409, f"{frame.name} doesn't show a slideshow: its photos are copied onto it", "no_slideshow")
    return frame


def _album_ids(body: dict[str, Any]) -> list[str]:
    ids = body.get("albums")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise ApiError(400, "Give {\"albums\": [album id, …]} with at least one album, or {\"every\": true}")
    return ids


def _albums_by_id(cfg: config.Config, frame: Optional[registry.FrameConfig], ids: list[str]) -> list[dict[str, str]]:
    try:
        return web._albums_by_id(cfg, frame, ids)
    except frames.FrameError as e:
        raise ApiError(409, str(e)) from None


def _agent_frame(cfg: config.Config, frame_id: str) -> registry.FrameConfig:
    frame = _find(cfg, frame_id)
    if not frame.agent_key:
        raise ApiError(409, f"{frame.name} has no agent: only kiosk frames have one", "no_agent")
    return frame


def _setting_value(key: str, value: Any) -> str:
    """A setting as the web form sends it: strings, with yes/no for switches and "" for the default."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    raise ApiError(400, f"{key}: give a string, a whole number, true or false, or null")


# Views


def _run_view(run: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not run:
        return None
    return {"started": run["started"], "finished": run["finished"], "error": run["error"] or None,
            "frames": len(run["frames"]), "frames_failed": sum(1 for f in run["frames"] if f["error"])}


def _job(job: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    # A copy: the job's thread adds to it while the reply is written.
    return dict(job) if job else None


def _server(cfg: config.Config, run: Optional[dict[str, Any]]) -> dict[str, Any]:
    status = updates.status(cfg)
    return {
        "id": discovery.server_id(cfg),
        "version": status["running"],
        "agent_version": kiosk.agent_release(cfg)["version"],
        "agent_local": bool(os.environ.get("AGENT_APK")),
        "updates": {
            "check": cfg.check_updates == "yes",
            "auto_update_agent": cfg.auto_update_agent == "yes",
            "checked_at": status["checked_at"],
            "error": status["error"],
            "server": status["server"],
            "agent": status["agent"],
        },
        "sync": {"running": web._sync_lock.locked(), "minutes": cfg.sync_interval // 60, "last": _run_view(run)},
    }


def _frame_view(cfg: config.Config, frame: registry.FrameConfig, run: Optional[dict[str, Any]], counts: dict[str, int]) -> dict[str, Any]:
    health = agent.health(cfg, frame) if frame.agent_key else None
    synced = web._frame_run(run, frame)
    state, text = web._frame_status(frame, health, synced, ago=False)
    values = registry.settings(cfg, frame)
    return {
        "id": frame.id,
        "name": frame.name,
        "kind": frame.kind,
        "kind_label": web.FRAME_KINDS.get(frame.kind, frame.kind),
        "kiosk": frame.is_kiosk,
        "needs_kiosk": frame.needs_kiosk,
        "profile": frame.kiosk.get("profile"),
        "address": frame.address,
        "folder": frame.folder,
        "every_album": not frame.albums,
        "albums": frame.albums,
        "settings": {s.key: values[s.key] for s in config.settings_for(frame)},
        "own_settings": sorted(frame.display),
        "status": {"state": state, "text": text},
        "photos": counts.get(frame.id, 0),
        "last_sync": synced and {"finished": synced.get("finished", run["finished"]), "error": synced["error"] or None, "note": synced["note"],
                                 "albums": synced["albums"]},
        "agent": health and {k: v for k, v in health.items() if k not in ("age", "history")},
        "screen": _screen_view(cfg, frame, health),
        "slideshow": _slideshow_view(cfg, frame),
        "screenshot": agent.screenshot(cfg, frame) if frame.agent_key else None,
        "reboot_requested": bool(frame.agent_key) and agent.requested(cfg, frame, "reboot"),
        "slideshow_url": web.frame_link(cfg, url_for("slideshow", key=frame.key)) if frame.shows_slideshow and frame.key else None,
        "viewers": _viewers_view(frame),
        "check": web._frame_checks.get(frame.id),
        "kiosk_job": _job(web._kiosk_jobs.get(frame.id)),
    }


def _screen_view(cfg: config.Config, frame: registry.FrameConfig, health: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    screen = agent.screen(cfg, frame, health)
    return screen and {k: screen[k] for k in ("on", "why", "text", "hold", "hold_pending", "follow_schedule",
                                           "brightness_auto", "brightness_setting_auto", "brightness", "lux",
                                           "hand_control")}


def _viewers_view(frame: registry.FrameConfig) -> Optional[dict[str, Any]]:
    if frame.kind != "ha":
        return None
    seen = viewers.view(frame.id)
    return {"count": seen["count"], "last_seen": seen["last_seen"]}


def _slideshow_view(cfg: config.Config, frame: registry.FrameConfig) -> dict[str, Any]:
    view = agent.slideshow(cfg, frame)
    if view["showing"]:
        view["showing"]["url"] = url_for("api.showing_jpg", frame_id=frame.id)
    return view


def _frames(cfg: config.Config, all_frames: list[registry.FrameConfig]) -> list[dict[str, Any]]:
    run, counts = sync.last_run(cfg), sync.counts(cfg)
    return [_frame_view(cfg, f, run, counts) for f in all_frames]


def _one_frame(cfg: config.Config, frame_id: str) -> dict[str, Any]:
    return _frames(cfg, [_find(cfg, frame_id)])[0]


# Google Photos Ambient asks Google for its albums, so /state keeps its list a while: HA polls every 30 s.
ALBUMS_TTL = 600
_ambient_albums: dict[str, Any] = {}


def _source_albums(cfg: config.Config, fresh: bool = False) -> tuple[list[dict[str, str]], Optional[str]]:
    if cfg.source != "google_ambient":
        return web._all_albums(cfg)
    if fresh or time.monotonic() - _ambient_albums.get("at", -ALBUMS_TTL) >= ALBUMS_TTL:
        _ambient_albums.update(at=time.monotonic(), listed=web._all_albums(cfg))
    return _ambient_albums["listed"]


def _albums(cfg: config.Config, all_frames: list[registry.FrameConfig], fresh: bool = False) -> dict[str, Any]:
    albums, error = _source_albums(cfg, fresh)
    counts = sync.album_counts(cfg)
    return {
        "albums": [{**a, "kind_label": web.ALBUM_KINDS[a["service"]],
                    "photos": len(local.files(cfg, a["id"])) if a["service"] == "local" else counts.get(a["id"], 0),
                    "frames": [f.id for f in all_frames if f.shows(a["id"])]} for a in albums],
        "albums_error": error,
    }


# Reading


@bp.get("/state")
def state():
    """Everything, for one poll."""
    cfg = config.load()
    all_frames = frames.load_all(cfg)
    return {"server": _server(cfg, sync.last_run(cfg)), "frames": _frames(cfg, all_frames), **_albums(cfg, all_frames)}


@bp.get("/server")
def server():
    cfg = config.load()
    return _server(cfg, sync.last_run(cfg))


@bp.get("/frame-settings")
def frame_settings():
    cfg = config.load()
    return {"settings": [
        {"key": s.key, "name": s.name, "label": s.label, "kind": s.kind, "group": s.group, "applies": s.applies,
         "default": cfg.defaults[s.key], "options": s.choices or None, "min": s.range[0] if s.kind == "number" else None,
         "max": s.range[1] if s.kind == "number" else None, "unit": s.unit, "hint": s.hint}
        for s in config.FRAME_SETTINGS
    ]}


@bp.get("/albums")
def albums():
    cfg = config.load()
    return _albums(cfg, frames.load_all(cfg), fresh=True)


@bp.get("/frames")
def frame_list():
    cfg = config.load()
    return {"frames": _frames(cfg, frames.load_all(cfg))}


@bp.get("/frames/<frame_id>")
def frame_get(frame_id: str):
    return _one_frame(config.load(), frame_id)


@bp.get("/frames/<frame_id>/screenshot.png")
def screenshot_png(frame_id: str):
    cfg = config.load()
    path = agent.screenshot_file(cfg, _find(cfg, frame_id).id)
    if not path.exists():
        raise ApiError(404, "No screenshot yet")
    return send_file(path, mimetype="image/png", max_age=0)


@bp.get("/frames/<frame_id>/showing")
def showing_jpg(frame_id: str):
    cfg = config.load()
    path = web.showing_image(cfg, _find(cfg, frame_id))
    if not path:
        raise ApiError(404, "Nothing known on screen")
    return send_file(path, mimetype="image/jpeg", max_age=0)


@bp.get("/frames/<frame_id>/playlist")
def playlist(frame_id: str):
    """What the slideshow page gets from /show/<key>/playlist, for a slideshow drawn elsewhere.
    A Home Assistant frame's timeline carries the server's clock, left out of the ETag."""
    cfg = config.load()
    data = web._playlist(cfg, _slideshow_frame(cfg, frame_id))
    if "timeline" not in data:
        return data
    reply = jsonify(data)
    reply.add_etag()
    data["timeline"]["now"] = round(time.time(), 3)
    reply.set_data(json.dumps(data))
    return reply


@bp.get("/frames/<frame_id>/media/<name>")
def media(frame_id: str, name: str):
    cfg = config.load()
    frame = _slideshow_frame(cfg, frame_id)
    return send_from_directory(registry.web_media_dir(cfg.data_dir, frame.id), name, max_age=86400)


@bp.get("/frames/<frame_id>/kiosk")
def kiosk_status(frame_id: str):
    cfg = config.load()
    frame = _find(cfg, frame_id)
    return {"kiosk": frame.is_kiosk, "profile": frame.kiosk.get("profile"), "job": _job(web._kiosk_jobs.get(frame.id))}


# Changing


@bp.post("/frames")
def frame_add():
    cfg = config.load()
    body = _body("kind", "name", "address", "folder", "albums")
    choice = _text(body, "kind")
    if choice not in web.ADD_KINDS:
        raise ApiError(400, f"kind: choose one of {', '.join(web.ADD_KINDS)}")
    frame = web._change_frame(cfg, web._new_frame(choice), {k: _text(body, k) for k in ("name", "address", "folder")}, dict)
    if "albums" in body:
        frame.albums = _albums_by_id(cfg, None, _album_ids(body))
    added = web._add_frame(cfg, frame, choice)
    return _one_frame(cfg, added.id), 201, {"Location": url_for("api.frame_get", frame_id=added.id)}


@bp.patch("/frames/<frame_id>")
def frame_update(frame_id: str):
    cfg = config.load()
    frame = _find(cfg, frame_id)
    body = _body("name", "address", "folder", "settings")
    settings = body.get("settings") or {}
    if not isinstance(settings, dict):
        raise ApiError(400, "settings must be an object")
    fields = {k: _text(body, k) for k in ("name", "address", "folder") if k in body}
    values = {k: _setting_value(k, v) for k, v in settings.items()}
    web._change_frame(cfg, frame, fields, lambda: web._checked_settings(values))
    if "screen_brightness" in values:
        # The agent applies it again, even unchanged: the frame's brightness may have been changed on it.
        frame.brightness_seq += 1
    registry.update(cfg, frame)
    return _one_frame(cfg, frame.id)


@bp.delete("/frames/<frame_id>")
def frame_delete(frame_id: str):
    cfg = config.load()
    frame = _find(cfg, frame_id)
    try:
        web._remove_frame(cfg, frame.id)
    except frames.FrameError as e:
        raise ApiError(409, str(e), "kiosk") from None
    return "", 204


@bp.post("/frames/<frame_id>/albums")
def frame_albums(frame_id: str):
    cfg = config.load()
    frame = _find(cfg, frame_id)
    body = _body("every", "album", "show")
    if "every" in body:
        album_id, on = None, body["every"]
    else:
        album_id, on = _text(body, "album"), body.get("show")
    if not isinstance(on, bool):
        raise ApiError(400, "Give {\"every\": true|false} or {\"album\": id, \"show\": true|false}")
    try:
        web._set_albums(cfg, frame, album_id, on)
    except frames.FrameError as e:
        raise ApiError(409, str(e)) from None
    return _one_frame(cfg, frame.id)


@bp.put("/frames/<frame_id>/albums")
def frame_albums_set(frame_id: str):
    """The frame's whole album list in one change: {"albums": [id, …]} or {"every": true}."""
    cfg = config.load()
    frame = _find(cfg, frame_id)
    body = _body("albums", "every")
    if body.get("every") is True and "albums" not in body:
        frame.albums = []
        web._schedule(None)
    else:
        if "every" in body:
            raise ApiError(400, "Give {\"albums\": [album id, …]} with at least one album, or {\"every\": true}")
        albums = _albums_by_id(cfg, frame, _album_ids(body))
        for album in albums:
            if album["id"] not in frame.album_ids:
                web._schedule(album["id"])
        frame.albums = albums
    registry.update(cfg, frame)
    return _one_frame(cfg, frame.id)


@bp.post("/frames/<frame_id>/viewers")
def viewer_check_in(frame_id: str):
    """A Home Assistant card showing the frame checks in, with what it shows."""
    cfg = config.load()
    frame = _find(cfg, frame_id)
    if frame.kind != "ha":
        raise ApiError(409, f"{frame.name} isn't a Home Assistant frame", "not_ha")
    body = _body("viewer", "showing")
    viewer = body.get("viewer")
    if not isinstance(viewer, str) or not viewers.VIEWER_ID.fullmatch(viewer):
        raise ApiError(400, "viewer: 1 to 64 letters, digits, - or _")
    try:
        showing = viewers.check_showing(body.get("showing"))
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    viewers.check_in(frame.id, viewer, showing)
    return "", 204


@bp.post("/frames/<frame_id>/screenshot")
def screenshot(frame_id: str):
    cfg = config.load()
    agent.request(cfg, _agent_frame(cfg, frame_id), "screenshot")
    return {"requested": True}, 202


@bp.post("/frames/<frame_id>/reboot")
def reboot(frame_id: str):
    cfg = config.load()
    agent.request(cfg, _agent_frame(cfg, frame_id), "reboot")
    return {"requested": True}, 202


@bp.post("/frames/<frame_id>/slideshow")
def slideshow(frame_id: str):
    cfg = config.load()
    frame = _find(cfg, frame_id)
    action = _body("action").get("action")
    if action not in agent.SLIDESHOW_ACTIONS:
        raise ApiError(400, f"action: choose one of {', '.join(agent.SLIDESHOW_ACTIONS)}")
    try:
        agent.slideshow_action(cfg, frame, action)
    except frames.FrameError as e:
        raise ApiError(409, str(e), "no_control") from None
    return {"requested": True}, 202


@bp.put("/frames/<frame_id>/screen")
def screen_hold(frame_id: str):
    cfg = config.load()
    frame = _agent_frame(cfg, frame_id)
    body = _body("on", "until")
    on, until = body.get("on"), body.get("until")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false")
    if until is not None and (isinstance(until, bool) or not isinstance(until, (int, float))):
        raise ApiError(400, "until must be a Unix time or null")
    if not agent.hand_control(cfg, frame):
        raise ApiError(409, agent.too_old(frame), "agent_too_old")
    agent.set_hold(cfg, frame, on, until)
    return _one_frame(cfg, frame.id)


@bp.delete("/frames/<frame_id>/screen")
def screen_schedule(frame_id: str):
    cfg = config.load()
    agent.clear_hold(cfg, _agent_frame(cfg, frame_id))
    return _one_frame(cfg, frame_id)


@bp.put("/frames/<frame_id>/screen/schedule")
def screen_follow(frame_id: str):
    cfg = config.load()
    frame = _agent_frame(cfg, frame_id)
    follow = _body("follow").get("follow")
    if not isinstance(follow, bool):
        raise ApiError(400, "follow must be true or false")
    if not agent.hand_control(cfg, frame):
        raise ApiError(409, agent.too_old(frame), "agent_too_old")
    agent.set_follow_schedule(cfg, frame, follow)
    return _one_frame(cfg, frame.id)


@bp.post("/frames/<frame_id>/check")
def check(frame_id: str):
    cfg = config.load()
    return web._check_frame(cfg, _find(cfg, frame_id).id)


@bp.post("/frames/<frame_id>/kiosk/provision")
def kiosk_provision(frame_id: str):
    cfg = config.load()
    return {"job": _job(web._start_kiosk_job(cfg, _find(cfg, frame_id), deprovisioning=False))}, 202


@bp.post("/frames/<frame_id>/kiosk/deprovision")
def kiosk_deprovision(frame_id: str):
    cfg = config.load()
    return {"job": _job(web._start_kiosk_job(cfg, _find(cfg, frame_id), deprovisioning=True))}, 202


@bp.post("/sync")
def sync_start():
    cfg = config.load()
    album = _text(_body("album"), "album") or None
    if album is not None and album not in {a["id"] for a in _source_albums(cfg, fresh=True)[0]}:
        raise ApiError(404, f"No album {album!r}")
    if not web._start_sync(album):
        raise ApiError(409, "A sync is already running", "busy")
    return {"started": True}, 202


@bp.post("/updates/agent")
def update_agent():
    ver = updates.approve(config.load())
    if not ver:
        raise ApiError(409, "No compatible agent update to approve", "no_update")
    return {"approved": ver}


web.app.register_blueprint(bp)
