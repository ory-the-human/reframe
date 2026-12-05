"""Running as a Home Assistant add-on.

The Supervisor starts the image with SUPERVISOR_TOKEN set, the add-on's options in
/data/options.json and its private data in /data. The web UI then also opens in Home
Assistant's sidebar (Ingress): the Supervisor proxies it from 172.30.32.2 to a port of its
own, with the path it's served under in X-Ingress-Path. Home Assistant has already logged the
user in there, so those requests skip reframe's password. Frames, slideshow links and anything
else on the network keep using the usual port.
"""

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import requests

SUPERVISOR = "http://supervisor"
SUPERVISOR_IP = "172.30.32.2"
OPTIONS = Path("/data/options.json")
INGRESS = "reframe.ingress"  # set in the WSGI environ of requests that came through Ingress


def active() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def options(path: Path = OPTIONS) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lan_address() -> Optional[str]:
    """The host's address on the network, from the route out (the add-on shares the host's network)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the route
            address = s.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith(("127.", "0.")) else address


def self_info() -> dict[str, Any]:
    """The Supervisor's view of this add-on (GET /addons/self/info), or {}."""
    try:
        reply = requests.get(f"{SUPERVISOR}/addons/self/info", timeout=10,
                             headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"})
        reply.raise_for_status()
        return reply.json().get("data") or {}
    except (requests.RequestException, ValueError, KeyError):
        return {}


def configure(port: int) -> Optional[int]:
    """Applies the add-on's options to the environment and returns the Ingress port, or None."""
    opts = options()
    if opts.get("web_password"):
        os.environ["WEB_PASSWORD"] = str(opts["web_password"])
    else:
        os.environ.pop("WEB_PASSWORD", None)
    # Frames need the host's address; the address in Settings still wins.
    if not os.environ.get("PUBLIC_URL") and (address := lan_address()):
        os.environ["PUBLIC_URL"] = f"http://{address}:{port}"
    info = self_info()
    ingress = info.get("ingress_port")
    return int(ingress) if info.get("ingress") and ingress else None


class Ingress:
    """WSGI wrapper for the Ingress port: only the Supervisor, under the path it gives."""

    def __init__(self, app: Callable[..., Iterable[bytes]], allowed: str = SUPERVISOR_IP) -> None:
        self.app = app
        self.allowed = allowed

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        if environ.get("REMOTE_ADDR") != self.allowed:
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b"Only Home Assistant's Ingress can use this port"]
        prefix = environ.get("HTTP_X_INGRESS_PATH", "").rstrip("/")
        if prefix.startswith("/"):
            environ["SCRIPT_NAME"] = prefix
        environ[INGRESS] = True
        return self.app(environ, start_response)


def serve_ingress(app: Any, port: int) -> None:
    """Serves the app to Ingress on `port`, in the background."""
    from waitress import serve

    threading.Thread(target=serve, args=(Ingress(app),),
                     kwargs={"host": "0.0.0.0", "port": port, "threads": 4, "max_request_body_size": 10 << 30},
                     daemon=True, name="ingress").start()
    print(f"reframe in Home Assistant's sidebar through Ingress (port {port})")
