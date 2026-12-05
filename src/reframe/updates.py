"""Once a day, asks GitHub's public releases API for newer server and agent releases.

Nothing is sent but the request itself. A newer agent release is only served to kiosk
frames once it's approved (by the owner, or by the auto-update setting) and its
min_server is at most this server's version. State is in /data/updates.json.
"""

import re
import time
from importlib.metadata import version
from typing import Any, Optional

import requests

from . import addon
from .config import Config
from .store import read_json, write_json

REPO = "ory-the-human/reframe"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
DAY = 86400


def v(text: str) -> tuple[int, ...]:
    """'0.1.5' -> (0, 1, 5); () for anything else."""
    try:
        return tuple(int(p) for p in text.split("."))
    except ValueError:
        return ()


def server_version() -> str:
    return version("reframe")


def _file(cfg: Config):
    return cfg.data_dir / "updates.json"


def load(cfg: Config) -> dict[str, Any]:
    return read_json(_file(cfg)) or {}


def _agent(release: dict[str, Any], ver: str) -> Optional[dict[str, Any]]:
    name = f"reframe-agent-{ver}.apk"
    asset = next((a for a in release.get("assets", []) if a.get("name") == name), None)
    if not asset or not str(asset.get("digest", "")).startswith("sha256:"):
        return None
    if asset.get("browser_download_url") != f"{DOWNLOADS}agent-v{ver}/{name}":
        return None
    min_server = re.search(r"^min_server: (\S+)$", release.get("body") or "", re.M)
    return {"version": ver, "sha256": asset["digest"][7:], "url": asset["browser_download_url"],
            "min_server": min_server and min_server[1]}


def check(cfg: Config) -> None:
    state = load(cfg)
    state.update(checked_at=time.time(), error=None)
    try:
        resp = requests.get(f"https://api.github.com/repos/{REPO}/releases?per_page=100", timeout=20,
                            headers={"User-Agent": "reframe", "Accept": "application/vnd.github+json"})
        resp.raise_for_status()
        server = agent = None
        for r in resp.json():
            tag = r.get("tag_name", "")
            if r.get("draft") or r.get("prerelease"):
                continue
            if tag.startswith("agent-v") and v(tag[7:]) > v(agent["version"] if agent else ""):
                agent = _agent(r, tag[7:]) or agent
            elif tag.startswith("v") and v(tag[1:]) > v(server["version"] if server else ""):
                server = {"version": tag[1:], "url": r.get("html_url")}
        state.update(server=server, agent=agent)
    except (requests.RequestException, ValueError, AttributeError, TypeError) as e:
        state["error"] = f"{type(e).__name__}: {e}"
        print(f"update check failed: {state['error']}")
    write_json(_file(cfg), state)


def status(cfg: Config) -> dict[str, Any]:
    """What the UI shows: newer releases only."""
    from .frames.kiosk import agent_release

    state = load(cfg)
    running = server_version()
    server, agent = state.get("server"), state.get("agent")
    if agent:
        agent = {**agent, "compatible": bool(agent.get("min_server")) and v(agent["min_server"]) <= v(running)}
    return {
        "running": running,
        # As an add-on, Home Assistant offers server updates itself.
        "server": server if server and v(server["version"]) > v(running) and not addon.active() else None,
        "agent": agent if agent and v(agent["version"]) > v(agent_release(cfg)["version"]) else None,
        "checked_at": state.get("checked_at"),
        "error": state.get("error"),
    }


def approve(cfg: Config) -> Optional[str]:
    """Serves the newer agent release to kiosk frames if it's compatible; its version, or None."""
    agent = status(cfg)["agent"]
    if not agent or not agent["compatible"]:
        return None
    state = load(cfg)
    state["approved"] = {k: agent[k] for k in ("version", "sha256", "url")}
    write_json(_file(cfg), state)
    return agent["version"]


def hint(cfg: Config) -> bool:
    """Something the owner should do at the server."""
    s = status(cfg)
    return bool(s["server"] or (s["agent"] and s["agent"]["compatible"]))


def tick(cfg: Config) -> None:
    if cfg.check_updates != "yes":
        return
    if time.time() - (load(cfg).get("checked_at") or 0) >= DAY:
        check(cfg)
    if cfg.auto_update_agent == "yes" and (ver := approve(cfg)):
        print(f"update check: approved agent {ver} for kiosk frames")
