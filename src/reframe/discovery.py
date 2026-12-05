"""Announces the server on the LAN over mDNS (zeroconf), so Home Assistant offers to add it.

Service _reframe._tcp.local. on the web port, with TXT id, version and api. DISCOVERY=0
turns it off. It needs the real LAN interface: in Docker, host networking. It never stops
the server from starting: any error is one warning.
"""

import ipaddress
import logging
import os
import secrets
import socket
import threading
from typing import Any, Optional
from urllib.parse import urlparse

from .config import Config
from .store import read_json, write_json

SERVICE = "_reframe._tcp.local."
API = "/api/v1"
# Virtual interfaces of containers and VMs; their addresses aren't reachable from the LAN.
VIRTUAL = ("docker", "br-", "veth", "virbr", "podman", "cni", "flannel", "vmnet", "vboxnet", "lo", "hassio")

log = logging.getLogger(__name__)
_id_lock = threading.Lock()
_running: dict[str, Any] = {}


def server_id(cfg: Config) -> str:
    """This server's id, s- and 12 hex digits: made once, kept in /data/server.json."""
    path = cfg.data_dir / "server.json"
    with _id_lock:
        saved = read_json(path) or {}
        if not saved.get("id"):
            saved["id"] = "s-" + secrets.token_hex(6)
            write_json(path, saved)
        return saved["id"]


def enabled() -> bool:
    return os.environ.get("DISCOVERY", "1").strip().lower() not in ("0", "no", "false", "off")


def _addresses(cfg: Config, host: str) -> list[str]:
    """The IPv4 addresses to announce, the one in PUBLIC_URL first."""
    if host not in ("", "0.0.0.0", "::"):
        return [host]
    import ifaddr

    found = []
    for adapter in ifaddr.get_adapters():
        if adapter.nice_name.startswith(VIRTUAL) or adapter.name.startswith(VIRTUAL):
            continue
        for ip in adapter.ips:
            if isinstance(ip.ip, str):
                addr = ipaddress.ip_address(ip.ip)
                if not (addr.is_loopback or addr.is_link_local):
                    found.append(ip.ip)
    preferred = urlparse(cfg.public_url).hostname
    if preferred in found:
        found.remove(preferred)
        found.insert(0, preferred)
    return found


def _info(cfg: Config, host: str, port: int, version: str):
    from zeroconf import ServiceInfo

    sid = server_id(cfg)
    addresses = _addresses(cfg, host)
    if not addresses:
        raise RuntimeError("no LAN address found")
    name = f"reframe on {socket.gethostname().split('.')[0] or 'this server'}"
    return ServiceInfo(SERVICE, f"{name}.{SERVICE}", port=port, server=f"reframe-{sid[2:]}.local.",
                       parsed_addresses=addresses, properties={"id": sid, "version": version, "api": API})


def _register(cfg: Config, host: str, port: int, version: str) -> None:
    try:
        from zeroconf import IPVersion, Zeroconf

        info = _info(cfg, host, port, version)
        zc = Zeroconf(ip_version=IPVersion.V4Only)
        try:
            zc.register_service(info, allow_name_change=True)
        except Exception:
            zc.close()
            raise
        _running.update(zc=zc, info=info)
    except Exception as e:
        log.warning("Discovery is off: couldn't announce reframe on the network (%s: %s)", type(e).__name__, e)


def start(cfg: Config, host: str, port: int, version: str) -> Optional[threading.Thread]:
    """Announces the server in the background; None when DISCOVERY is off."""
    if not enabled():
        return None
    thread = threading.Thread(target=_register, args=(cfg, host, port, version), daemon=True)
    thread.start()
    return thread


def stop() -> None:
    zc, info = _running.pop("zc", None), _running.pop("info", None)
    if zc is None:
        return
    try:
        zc.unregister_service(info)
    except Exception as e:
        log.warning("Discovery: couldn't say goodbye on the network (%s: %s)", type(e).__name__, e)
    finally:
        zc.close()
