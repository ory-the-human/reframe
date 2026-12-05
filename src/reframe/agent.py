"""The server side of the agent app that runs on kiosk frames.

The agent calls the server, never the other way round, so nothing depends on the
frame's adb: it fetches its config and sends health reports, with the frame's agent
key as a bearer token (docs/agent.md). Reports are kept per frame in
/data/agents/<frame id>.json: the latest in full, a short history for charts, and
the watchdog's recent fixes.

The one call the other way is a ping, `poke`, asking an agent to check in now after a
change it would otherwise only see at its next report.
"""

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional
from zoneinfo import ZoneInfo

import requests

from . import timeline, updates, viewers
from .config import Config
from .config import load as load_config
from .frames import FrameError, profiles, registry
from .frames import web as web_frame
from .frames.kiosk import KIOSK_PKG, agent_release, kiosk_settings
from .store import read_json, write_json

API_VERSION = 1
REPORT_SECONDS = 60
STALE_SECONDS = 3 * REPORT_SECONDS
MAX_REPORT_BYTES = 64 * 1024
HISTORY = 720  # samples: 12 hours at one a minute
FIXES = 50
FIX_DETAIL = 2000  # characters, e.g. the crash the slideshow check found
LOCAL_HOST = "127.0.0.1"
MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
SCREEN_PX = (100, 16384)  # sane panel sides, in pixels
HAND_CONTROL = (0, 5, 0)  # the first agent that applies holds, follow_schedule and brightness
POKE_PATH = "/v1/poke"
POKE_MERGE = 0.3  # seconds: pokes to one frame within this go as one
POKE_TIMEOUT = 2
SAMPLE_SECONDS = 50  # at most one history sample this often; reports come more often when things change
SLIDESHOW_ACTIONS = ("pause", "play", "next", "previous")
ACTION_SECONDS = 60  # a next or previous the frame hasn't fetched by then is dropped
MAX_ACTIONS = 10

log = logging.getLogger(__name__)


def _file(cfg: Config, frame_id: str) -> Path:
    return cfg.data_dir / "agents" / f"{frame_id}.json"


def ensure_key(cfg: Config, frame: registry.FrameConfig) -> str:
    if not frame.agent_key:
        frame.agent_key = secrets.token_urlsafe(24)
        registry.update(cfg, frame)
    return frame.agent_key


def update_target(cfg: Config) -> dict[str, str]:
    """The agent APK frames should run: a local build ($AGENT_APK), else the pinned or approved release."""
    local = os.environ.get("AGENT_APK")
    if local:
        return {"version": "local", "sha256": hashlib.sha256(Path(local).read_bytes()).hexdigest(), "url": "/agent/v1/apk"}
    release = agent_release(cfg)
    return {"version": release["version"], "sha256": release["sha256"], "url": "/agent/v1/apk"}


def agent_config(cfg: Config, frame: registry.FrameConfig) -> dict[str, Any]:
    """What the agent on this frame should do. `version` changes whenever the rest does."""
    profile = profiles.for_frame(frame.kiosk)
    body: dict[str, Any] = {
        "api": API_VERSION,
        "frame": {"id": frame.id, "name": frame.name},
        "screen": {**registry.screen_for(cfg, frame), "hold": hold(cfg, frame), "follow_schedule": frame.follow_schedule,
                   "brightness_seq": frame.brightness_seq},
        "slideshow": {"paused": frame.paused},
        "report_seconds": REPORT_SECONDS,
        "kiosk": None,
        "keep_disabled": [],
        # Agents before 0.4.5 don't read these and act as for a Cozyla.
        "keep_alive_setting": profile.keep_alive_setting,
        "close_adb": profiles.closes_adb(frame.kiosk),
        "agent": update_target(cfg),
    }
    if frame.is_kiosk:
        start_url = home_url(cfg, frame)
        settings = kiosk_settings(start_url, "")
        # The agent checks the kiosk's settings file, which it can read anyway; the
        # password isn't needed for that.
        settings.pop("device.custom_auth_password")
        body["kiosk"] = {"package": KIOSK_PKG, "home_url": start_url, "settings": settings}
        vendor, installed, _ = profiles.vendor_state(frame.kiosk.get("original", {}))
        if vendor and installed:
            body["keep_disabled"] = [vendor]
    body["version"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:12]
    return body


def home_url(cfg: Config, frame: registry.FrameConfig) -> str:
    """The kiosk's home: the agent's own copy once it reports it can serve one, else this server."""
    port = _port(((load(cfg, frame.id) or {}).get("latest") or {}).get("local_port"))
    if port:
        return f"http://{LOCAL_HOST}:{port}/show/{frame.key}"
    return frame.kiosk["start_url"]


def screenshot_file(cfg: Config, frame_id: str) -> Path:
    return _file(cfg, frame_id).with_name(f"{frame_id}-screenshot.png")


def _request_file(cfg: Config, frame_id: str, what: str) -> Path:
    return _file(cfg, frame_id).with_name(f"{frame_id}-{what}-request")


def request(cfg: Config, frame: registry.FrameConfig, what: str) -> None:
    path = _request_file(cfg, frame.id, what)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    poke(cfg, frame)


def requested(cfg: Config, frame: registry.FrameConfig, what: str) -> bool:
    return _request_file(cfg, frame.id, what).exists()


def wanted(cfg: Config, frame: registry.FrameConfig, what: str) -> bool:
    """True once per request: the report reply asks the agent for it."""
    try:
        _request_file(cfg, frame.id, what).unlink()
        return True
    except FileNotFoundError:
        return False


def save_display(cfg: Config, frame: registry.FrameConfig, changes: dict[str, Any]) -> None:
    """Settings changed on the frame itself; the setting's typed value clamps them."""
    for key in ("interval", "volume"):
        if key in changes:
            frame.display[f"display_{key}"] = str(changes[key])
    if "sound" in changes:
        frame.display["display_sound"] = "yes" if changes["sound"] else "no"
    if "brightness" in changes:
        # The frame applied it already, so brightness_seq stays: nothing to apply again.
        value = changes["brightness"]
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            frame.display["screen_brightness"] = str(min(100, value))
        elif value is None:
            frame.display.pop("screen_brightness", None)
    registry.update(cfg, frame)


def save_screenshot(cfg: Config, frame: registry.FrameConfig, data: bytes) -> None:
    path = screenshot_file(cfg, frame.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def screenshot(cfg: Config, frame: registry.FrameConfig) -> dict[str, Any]:
    path = screenshot_file(cfg, frame.id)
    return {
        "at": path.stat().st_mtime if path.exists() else None,
        "requested": requested(cfg, frame, "screenshot"),
    }


def load(cfg: Config, frame_id: str) -> Optional[dict[str, Any]]:
    return read_json(_file(cfg, frame_id))


def screen_size(cfg: Config, frame_id: str) -> Optional[tuple[int, int]]:
    """The panel's width and height in pixels, as the agent last reported them; None from agents that don't send it."""
    screen = ((load(cfg, frame_id) or {}).get("latest") or {}).get("screen")
    if not isinstance(screen, dict):
        return None
    size = screen.get("width"), screen.get("height")
    low, high = SCREEN_PX
    if all(isinstance(v, int) and not isinstance(v, bool) and low <= v <= high for v in size):
        return size
    return None


def _num(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sample(report: dict[str, Any], at: float) -> dict[str, Any]:
    """The few numbers kept per report for the history charts."""
    temps = [t for t in map(_num, (report.get("temperatures") or {}).values()) if t is not None]
    load = report.get("load")
    memory = report.get("memory") or {}
    total, available = _num(memory.get("total_kb")), _num(memory.get("available_kb"))
    return {
        "t": int(at),
        "temp": max(temps) if temps else None,
        "load": _num(load[0]) if isinstance(load, list) and load else None,
        "mem": round(100 * (1 - available / total), 1) if total and available is not None else None,
        "on": (report.get("screen") or {}).get("on"),
        "lux": _num((report.get("screen") or {}).get("lux")),
    }


def _follow_ip(cfg: Config, frame_id: str, ip: Any) -> None:
    """Keeps the frame's adb address on the IP the agent reports, so DHCP changes need no edit."""
    try:
        ip = str(ipaddress.IPv4Address(str(ip)))
    except ValueError:
        return
    # Reload so a stale copy doesn't overwrite UI edits made since the request began.
    frame = registry.find(registry.load_all(cfg), frame_id)
    host, _, port = frame.address.partition(":")
    if frame.kind == "cozyla_adb" and host != ip:
        frame.address = f"{ip}:{port or 5555}"
        registry.update(cfg, frame)


def save_report(cfg: Config, frame: registry.FrameConfig, report: dict[str, Any]) -> None:
    """Keeps the report. Never pokes: the frame is checking in already."""
    now = time.time()
    if "ip" in report:
        _follow_ip(cfg, frame.id, report["ip"])
    ended = report["screen"].get("hold_ended") if isinstance(report.get("screen"), dict) else None
    current = hold(cfg, frame)
    if current and ended == current["id"]:
        registry.set_hold(cfg, frame, None)
    state = load(cfg, frame.id) or {}
    fixes = state.get("fixes", [])
    for fix in report.get("fixes") or []:
        if isinstance(fix, dict):
            at = _num(fix.get("at"))
            entry = {"at": int(at) if at else int(now), "what": str(fix.get("what", ""))[:200]}
            if isinstance(fix.get("detail"), str) and fix["detail"]:
                entry["detail"] = fix["detail"][:FIX_DETAIL]
            fixes.append(entry)
    history = state.get("history", [])
    if not history or now - history[-1]["t"] >= SAMPLE_SECONDS:
        history = (history + [_sample(report, now)])[-HISTORY:]
    _file(cfg, frame.id).parent.mkdir(parents=True, exist_ok=True)
    write_json(
        _file(cfg, frame.id),
        {
            "received_at": int(now),
            "latest": report,
            "history": history,
            "fixes": fixes[-FIXES:],
        },
    )


def _port(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 65536 else None


def agent_version(cfg: Config, frame: registry.FrameConfig) -> tuple[int, ...]:
    """The version in the agent's latest report, like (0, 5, 0); () if unknown."""
    text = ((load(cfg, frame.id) or {}).get("latest") or {}).get("agent_version")
    match = re.match(r"\d+(\.\d+)*", text) if isinstance(text, str) else None
    return updates.v(match[0]) if match else ()


def hand_control(cfg: Config, frame: registry.FrameConfig) -> bool:
    """Whether the frame's agent takes screen control: kiosks whose latest report is from 0.5.0 or later."""
    return frame.is_kiosk and bool(frame.agent_key) and agent_version(cfg, frame) >= HAND_CONTROL


def too_old(frame: registry.FrameConfig) -> str:
    return (f"{frame.name}'s agent can't turn the screen on or off or stop following the schedule: "
            f"that needs agent {'.'.join(map(str, HAND_CONTROL))} or later")


def hold(cfg: Config, frame: registry.FrameConfig) -> Optional[dict[str, Any]]:
    """The frame's hold, or None; one whose `until` has passed is removed."""
    current = frame.hold
    if current and current.get("until") is not None and current["until"] <= time.time():
        registry.set_hold(cfg, frame, None)
        return None
    return current


def set_hold(cfg: Config, frame: registry.FrameConfig, on: bool, until: Optional[float] = None) -> dict[str, Any]:
    """Turns the screen on or off until `until` (a Unix time), or with None until the schedule next
    switches (while not following it, until it's released); replaces any hold.
    Raises FrameError if the agent is too old or `until` has passed."""
    if not hand_control(cfg, frame):
        raise FrameError(too_old(frame))
    if until is not None and until <= time.time():
        raise FrameError("until: give a time in the future, or null for until the schedule changes")
    new = {"id": "h-" + secrets.token_hex(3), "on": on, "until": None if until is None else int(until)}
    registry.set_hold(cfg, frame, new)
    return new


def clear_hold(cfg: Config, frame: registry.FrameConfig) -> None:
    """Back to the schedule; while not following it, the screen stays as it is."""
    if frame.hold:
        registry.set_hold(cfg, frame, None)


def set_follow_schedule(cfg: Config, frame: registry.FrameConfig, follow: bool) -> None:
    """Following, the night schedule and the dark room decide, at once. Not following, the
    screen stays exactly as it is now until someone turns it on or off. Either way any hold
    goes: an earlier "off" mustn't switch a screen someone has since woken.
    Raises FrameError if the agent is too old."""
    if not hand_control(cfg, frame):
        raise FrameError(too_old(frame))
    clear_hold(cfg, frame)
    if frame.follow_schedule != follow:
        registry.set_follow_schedule(cfg, frame, follow)


def slideshow_control(cfg: Config, frame: registry.FrameConfig) -> bool:
    """Whether the slideshow can be paused and moved from here: agents from 0.5.0, like screen control,
    and Home Assistant frames, through their timeline."""
    return frame.kind == "ha" or hand_control(cfg, frame)


def no_control(frame: registry.FrameConfig) -> str:
    if not frame.agent_key:
        return f"{frame.name} isn't a kiosk frame: only a kiosk's slideshow can be paused or moved"
    return (f"{frame.name}'s agent can't pause or move the slideshow: "
            f"that needs agent {'.'.join(map(str, HAND_CONTROL))} or later")


def _actions_file(cfg: Config, frame_id: str) -> Path:
    return _file(cfg, frame_id).with_name(f"{frame_id}-slideshow-actions.json")


_actions_lock = threading.Lock()


def slideshow_action(cfg: Config, frame: registry.FrameConfig, action: str) -> None:
    """Pause or play (kept, in the config), or a one-off next or previous (in the next report's reply).
    Raises ValueError for an unknown action, FrameError if the frame can't."""
    if action not in SLIDESHOW_ACTIONS:
        raise ValueError(f"action: choose one of {', '.join(SLIDESHOW_ACTIONS)}")
    if not slideshow_control(cfg, frame):
        raise FrameError(no_control(frame))
    if frame.kind == "ha":
        media_dir = registry.web_media_dir(cfg.data_dir, frame.id)
        media = web_frame.list_media(media_dir)
        slides = timeline.slides(frame.id, media_dir, media, registry.display_for(cfg, frame)) if action in ("next", "previous") else []
        timeline.act(cfg, frame, action, slides)
        return
    if action in ("pause", "play"):
        # A new config version pokes the frame by itself (the web hooks, poking_changes).
        if frame.paused != (action == "pause"):
            registry.set_paused(cfg, frame, action == "pause")
        return
    path = _actions_file(cfg, frame.id)
    with _actions_lock:
        now = time.time()
        actions = [a for a in read_json(path) or [] if a["at"] > now - ACTION_SECONDS]
        actions.append({"id": "a-" + secrets.token_hex(3), "action": action, "at": int(now)})
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, actions[-MAX_ACTIONS:])
    poke(cfg, frame)


def take_actions(cfg: Config, frame: registry.FrameConfig) -> list[dict[str, str]]:
    """The nexts and previouses asked for since the last report, oldest first; each is given out once."""
    path = _actions_file(cfg, frame.id)
    with _actions_lock:
        actions = read_json(path) or []
        path.unlink(missing_ok=True)
    now = time.time()
    return [{"id": a["id"], "action": a["action"]} for a in actions if a["at"] > now - ACTION_SECONDS]


def showing(cfg: Config, frame: registry.FrameConfig) -> Optional[dict[str, Any]]:
    """What the frame last reported on screen: {"id", "kind", "since"}, or None."""
    reported = ((load(cfg, frame.id) or {}).get("latest") or {}).get("slideshow")
    item = reported.get("showing") if isinstance(reported, dict) else None
    if not isinstance(item, dict):
        return None
    name, kind, since = item.get("id"), item.get("kind"), _num(item.get("since"))
    if not isinstance(name, str) or not name or "/" in name or kind not in ("photo", "video"):
        return None
    return {"id": name, "kind": kind, "since": int(since) if since else None}


def slideshow(cfg: Config, frame: registry.FrameConfig) -> dict[str, Any]:
    """The slideshow's state for the pages and the API; only kiosks whose agent takes control and
    Home Assistant frames have one. A Home Assistant frame shows what its most recent dashboard card
    reported, and its timeline, which changes with every pause, play, next and previous."""
    if frame.kind == "ha":
        state = timeline.state(cfg, frame)
        return {"control": True, "paused": state.get("paused_at") is not None, "showing": viewers.view(frame.id)["showing"],
                "timeline": state}
    control = slideshow_control(cfg, frame)
    return {"control": control, "paused": control and frame.paused, "showing": showing(cfg, frame) if control else None}


def _screen_text(on: Optional[bool], why: Optional[str], current: Optional[dict[str, Any]], pending: bool,
                 follow: bool, schedule: Optional[dict[str, str]], zone: Optional[str]) -> str:
    """The screen's state in a sentence, on the frame's clock."""
    if pending:
        return f"Turning {'on' if current['on'] else 'off'}…"
    if on is None:
        return "Not reported yet"
    state = "On" if on else "Off"
    if why == "hold":
        if current and current["until"] is not None:
            return f"{state}: set by you until {_when(current['until'], zone)}"
        if follow and schedule:
            return f"{state}: set by you until {next_switch(schedule, zone)}"
        return f"{state}: set by you"
    if why == "manual":
        return f"{state}: not following the schedule"
    if why == "touch" and on:
        return "On for a few minutes: woken by a touch"
    if why == "dark" and not on:
        return "Off: the room is dark"
    if why == "schedule" and not on:
        return f"Off for the night until {schedule['on']}" if schedule else "Off for the night"
    if why in ("on", "schedule") and on:
        return f"On until {schedule['off']}" if schedule else "On"
    return state


def screen(cfg: Config, frame: registry.FrameConfig, health: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The screen as the frame last reported it, its hold and whether it takes one; None without an agent."""
    if not frame.agent_key:
        return None
    reported = (health or {}).get("screen") or {}
    on = reported.get("on") if isinstance(reported.get("on"), bool) else None
    why = reported.get("why") if isinstance(reported.get("why"), str) else None
    current = hold(cfg, frame)
    pending = bool(current and reported.get("hold") != current["id"])
    settings = registry.screen_for(cfg, frame)
    text = _screen_text(on, why, current, pending, frame.follow_schedule, settings["schedule"],
                        (health or {}).get("timezone"))
    raw = reported.get("brightness")
    # Agents set percent * 255 / 100, so this gives back the percent that was set.
    brightness = round(raw * 100 / 255) if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 255 else None
    lux = reported.get("lux") if isinstance(reported.get("lux"), (int, float)) and not isinstance(reported.get("lux"), bool) else None
    setting_auto = settings["brightness"] is None
    mode = reported.get("brightness_mode")
    level = reported.get("brightness_level")
    if mode == "auto" and isinstance(level, int) and not isinstance(level, bool) and 0 <= level <= 100:
        # In automatic the setting keeps an old value; the backlight has the real one.
        brightness = level
    return {"on": on, "why": why, "hold": current, "hold_pending": pending,
            "follow_schedule": frame.follow_schedule,
            "brightness_auto": mode == "auto" if mode in ("auto", "fixed") else setting_auto,
            "brightness_setting_auto": setting_auto,
            "brightness": brightness, "lux": lux, "hand_control": hand_control(cfg, frame),
            "state": None if on is None else ("On" if on else "Off"), "text": text}


def _poke_url(cfg: Config, frame_id: str) -> Optional[str]:
    report = (load(cfg, frame_id) or {}).get("latest") or {}
    port = _port(report.get("events_port"))
    try:
        ip = ipaddress.IPv4Address(str(report.get("ip")))
    except ValueError:
        return None
    return f"http://{ip}:{port}{POKE_PATH}" if port else None


_pokes: dict[str, threading.Timer] = {}
_pokes_lock = threading.Lock()


def poke(cfg: Config, frame: registry.FrameConfig) -> None:
    """Asks the frame's agent to check in now, from a background thread (docs/agent.md)."""
    url = _poke_url(cfg, frame.id)
    if not url:
        return
    with _pokes_lock:
        if frame.id in _pokes:
            return
        # Not a daemon, so the CLI sends its pokes before it exits.
        _pokes[frame.id] = timer = threading.Timer(POKE_MERGE, _send_poke, (frame.id, url))
    timer.start()


def _send_poke(frame_id: str, url: str) -> None:
    with _pokes_lock:
        _pokes.pop(frame_id, None)
    try:
        requests.post(url, timeout=POKE_TIMEOUT)
    except requests.RequestException as e:
        log.debug("poke %s: %s", url, e)


def states(cfg: Config) -> dict[str, str]:
    """A fingerprint of what each agent fetches (its config and slideshow settings), by frame id."""
    found = {}
    for f in registry.load_all(cfg):
        if not f.agent_key:
            continue
        try:
            fetched = [agent_config(cfg, f)["version"], registry.display_for(cfg, f)]
        except Exception as e:
            # A frame half set up: never worth failing the change that's being made.
            log.debug("agent state of %s: %s: %s", f.id, type(e).__name__, e)
            continue
        found[f.id] = hashlib.sha256(json.dumps(fetched, sort_keys=True).encode()).hexdigest()
    return found


def poke_changed(cfg: Config, before: dict[str, str]) -> None:
    """Pokes each frame whose fingerprint differs from `before`."""
    after = states(cfg)
    for f in registry.load_all(cfg):
        if f.id in after and after[f.id] != before.get(f.id):
            poke(cfg, f)


@contextmanager
def poking_changes() -> Iterator[None]:
    """Pokes the frames that have something new for their agent after the block."""
    before = states(load_config())
    yield
    poke_changed(load_config(), before)


def health(cfg: Config, frame: registry.FrameConfig) -> Optional[dict[str, Any]]:
    """The frame's last report, flattened for the admin pages. None if it never reported."""
    state = load(cfg, frame.id)
    if not state:
        return None
    report = state["latest"]
    age = time.time() - state["received_at"]
    memory = report.get("memory") or {}
    storage = report.get("storage") or {}
    temps = {str(k): v for k, v in (report.get("temperatures") or {}).items() if _num(v) is not None}
    sample = state["history"][-1] if state.get("history") else {}
    return {
        "online": age < STALE_SECONDS,
        "age": age,
        "reported_at": state["received_at"],
        "agent_version": report.get("agent_version"),
        "update_error": report.get("update_error"),
        "config_current": report.get("config_version") == agent_config(cfg, frame)["version"],
        "temperatures": temps,
        "temp": sample.get("temp"),
        "load": report.get("load") if isinstance(report.get("load"), list) else None,
        "cpus": report.get("cpus"),
        "mem_pct": sample.get("mem"),
        "mem_total_mb": (_num(memory.get("total_kb")) or 0) / 1024,
        "storage_free_mb": (_num(storage.get("free_kb")) or 0) / 1024,
        "storage_total_mb": (_num(storage.get("total_kb")) or 0) / 1024,
        "uptime": _num(report.get("uptime_seconds")),
        "time": report.get("time"),
        "timezone": report.get("timezone"),
        "screen": report.get("screen") if isinstance(report.get("screen"), dict) else {},
        "foreground": report.get("foreground"),
        "adb": report.get("adb") if report.get("adb") in ADB_STATES else None,
        "fixes": list(reversed(state.get("fixes", [])))[:10],
        "history": state.get("history", []),
    }


ADB_STATES = {
    "on": "on (the agent closes it 2 minutes after power-on)",
    "connected": "on, in use",
    "off": "off until the frame is power-cycled",
}


def _zone(name: Optional[str]) -> Optional[ZoneInfo]:
    """The frame's time zone, or None for the server's."""
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else None
    except (ValueError, KeyError, OSError):
        return None


def _when(at: float, zone_name: Optional[str], now: Optional[float] = None) -> str:
    """'20:30' today in the frame's time zone, 'Dec 05 20:30' on another day."""
    zone = _zone(zone_name)
    then, today = datetime.fromtimestamp(at, zone), datetime.fromtimestamp(now or time.time(), zone)
    return then.strftime("%H:%M" if then.date() == today.date() else "%b %d %H:%M")


def next_switch(schedule: dict[str, str], zone_name: Optional[str], now: Optional[float] = None) -> str:
    """Which of the schedule's times ('off' or 'on', as HH:MM) comes next on the frame's clock."""
    local = datetime.fromtimestamp(now or time.time(), _zone(zone_name))
    minute = local.hour * 60 + local.minute

    def wait(hhmm: str) -> int:
        h, m = map(int, hhmm.split(":"))
        return (h * 60 + m - minute - 1) % 1440

    return min((schedule["off"], schedule["on"]), key=wait)


def clock(at: float) -> str:
    return time.strftime("%b %d %H:%M", time.localtime(at))


def duration(seconds: Optional[float]) -> str:
    """3700 -> '1 h 1 min'."""
    if seconds is None:
        return "?"
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 90:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes} min"
    return f"{hours // 24} days"


def sparkline(history: list[dict[str, Any]], key: str, width: int = 240, height: int = 36) -> str:
    """SVG polyline points for one history series, scaled to its own range."""
    points = [(s["t"], s[key]) for s in history if _num(s.get(key)) is not None]
    if len(points) < 2:
        return ""
    t0, t1 = points[0][0], points[-1][0]
    low, high = min(v for _, v in points), max(v for _, v in points)
    span_t, span_v = (t1 - t0) or 1, (high - low) or 1
    return " ".join(
        f"{(t - t0) / span_t * width:.1f},{height - 2 - (v - low) / span_v * (height - 4):.1f}" for t, v in points
    )
