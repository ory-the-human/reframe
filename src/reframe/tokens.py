"""API tokens: Bearer tokens for /api/v1, so scripts and Home Assistant don't need the web password.

A token grants the JSON API and nothing else. Only a sha256 of each token is kept, in
/data/api_tokens.json, with its name, when it was made and when it was last used.
"""

import hashlib
import hmac
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .config import Config
from .store import read_json, write_json

PREFIX = "rf_"
NAME_MAX = 60
TOUCH_SECONDS = 60  # "last used" is saved at most this often per token

_lock = threading.Lock()


class TokenError(ValueError):
    pass


def _file(cfg: Config) -> Path:
    return cfg.data_dir / "api_tokens.json"


def _load(cfg: Config) -> list[dict[str, Any]]:
    return (read_json(_file(cfg)) or {}).get("tokens", [])


def _save(cfg: Config, tokens: list[dict[str, Any]]) -> None:
    write_json(_file(cfg), {"tokens": tokens})


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def list_tokens(cfg: Config) -> list[dict[str, Any]]:
    """Name, created and last_used (or None) of each token, oldest first."""
    return [{"name": t["name"], "created": t["created"], "last_used": t.get("last_used")} for t in _load(cfg)]


def create(cfg: Config, name: str) -> str:
    """A new token, returned only here."""
    name = " ".join(name.split())
    if not name:
        raise TokenError("Give the token a name, like Home Assistant.")
    if len(name) > NAME_MAX:
        raise TokenError(f"Names can be up to {NAME_MAX} characters.")
    token = PREFIX + secrets.token_urlsafe(32)
    with _lock:
        tokens = _load(cfg)
        if any(t["name"].casefold() == name.casefold() for t in tokens):
            raise TokenError(f"There's already a token named {name}.")
        tokens.append({"name": name, "sha256": _hash(token), "created": time.time(), "last_used": None})
        _save(cfg, tokens)
    return token


def revoke(cfg: Config, name: str) -> bool:
    """Whether a token by that name was found and revoked."""
    with _lock:
        tokens = _load(cfg)
        kept = [t for t in tokens if t["name"].casefold() != name.strip().casefold()]
        if len(kept) == len(tokens):
            return False
        _save(cfg, kept)
    return True


def check(cfg: Config, token: str) -> Optional[str]:
    """The name of the token, or None if it isn't one. Notes when it was used."""
    if not token.startswith(PREFIX):
        return None
    digest = _hash(token)
    with _lock:
        tokens = _load(cfg)
        found = None
        for t in tokens:  # every one, in constant time
            if hmac.compare_digest(t["sha256"], digest):
                found = t
        if found is None:
            return None
        now = time.time()
        if now - (found.get("last_used") or 0) >= TOUCH_SECONDS:
            found["last_used"] = now
            _save(cfg, tokens)
        return found["name"]
