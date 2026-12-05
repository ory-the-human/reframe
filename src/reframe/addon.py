"""Running as a Home Assistant add-on (SUPERVISOR_TOKEN set).

Options come from /data/options.json. The UI also opens in Home Assistant's sidebar through
Ingress: the Supervisor proxies it from 172.30.32.2 to its own port, under the path in
X-Ingress-Path, for a user Home Assistant has already logged in.
"""

import json
import os
import threading
from pathlib import Path
from typing import Any, Optional

import requests

from . import config, discovery

SUPERVISOR = "http://supervisor"
SUPERVISOR_IP = "172.30.32.2"
OPTIONS = Path("/data/options.json")
INGRESS = "reframe.ingress"


def active() -> bool:
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def configure(port: int) -> Optional[int]:
    """Applies the add-on's options to the environment; returns the Ingress port, or None."""
    os.environ["WEB_PASSWORD"] = json.loads(OPTIONS.read_text()).get("web_password") or ""
    if not os.environ.get("PUBLIC_URL") and (found := discovery._addresses(config.load(), "0.0.0.0")):
        os.environ["PUBLIC_URL"] = f"http://{found[0]}:{port}"
    try:
        reply = requests.get(f"{SUPERVISOR}/addons/self/info", timeout=10,
                             headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"})
        reply.raise_for_status()
        return int(reply.json()["data"]["ingress_port"])
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        print(f"Home Assistant's sidebar unavailable: Supervisor API failed ({e})")
        return None


def ingress(app: Any) -> Any:
    """The app as the Ingress port serves it: only to the Supervisor, under its path."""
    def wrapped(environ: dict[str, Any], start_response: Any) -> Any:
        if environ.get("REMOTE_ADDR") != SUPERVISOR_IP:
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b"Only Home Assistant's Ingress can use this port"]
        environ["SCRIPT_NAME"] = environ.get("HTTP_X_INGRESS_PATH", "")
        environ[INGRESS] = True
        return app(environ, start_response)
    return wrapped


def serve_ingress(app: Any, port: int) -> None:
    from waitress import serve

    # Waitress drops X-Forwarded-Host by default; _protect needs it on this port.
    threading.Thread(target=serve, args=(ingress(app),), daemon=True, name="ingress",
                     kwargs={"host": "0.0.0.0", "port": port, "threads": 4, "max_request_body_size": 10 << 30,
                             "clear_untrusted_proxy_headers": False}).start()
    print(f"reframe in Home Assistant's sidebar through Ingress (port {port})")
