"""Encrypted files for backups: AES-256-GCM in chunks (the STREAM construction, as in age).

A sealed file is MAGIC, a version byte, a u32 header length, the header (plaintext JSON),
a random salt, then chunks of up to CHUNK plaintext bytes, each followed by its 16-byte tag.
Each file gets its own key, derived from the backup key and the salt. A chunk's nonce is its
number plus a flag set on the last chunk, and every chunk authenticates everything before
the first chunk. So an edited header, a changed, dropped or reordered chunk, or a cut-off
file all fail to decrypt.

The backup key is 20 random bytes, shown as base32 in groups of 4.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"RFBK"
VERSION = 1
CHUNK = 1 << 20
TAG = 16
SALT = 16
KEY_BYTES = 20
MAX_HEADER = 1 << 20


class WrongKey(ValueError):
    pass


class Damaged(ValueError):
    pass


def format_key(raw: bytes) -> str:
    text = base64.b32encode(raw).decode()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def new_key() -> str:
    return format_key(secrets.token_bytes(KEY_BYTES))


def parse_key(text: str) -> bytes:
    """Takes the key as shown, in any case, with or without spaces and dashes."""
    cleaned = re.sub(r"[\s-]", "", text).upper()
    try:
        raw = base64.b32decode(cleaned)
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != KEY_BYTES:
        raise WrongKey("That isn't a backup key: it has 8 groups of 4 letters and digits.")
    return raw


def _derive(raw: bytes, info: bytes, salt: bytes = None) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(raw)


class Keys:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.key_id = _derive(raw, b"reframe backup key id v1")[:8].hex()
        self._id_key = _derive(raw, b"reframe backup blob id v1")

    @classmethod
    def from_text(cls, text: str) -> "Keys":
        return cls(parse_key(text))

    def hasher(self) -> "hmac.HMAC":
        """Names store blobs by content without revealing it to anyone without the key."""
        return hmac.new(self._id_key, digestmod=hashlib.sha256)

    def blob_id(self, f: BinaryIO) -> str:
        h = self.hasher()
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
        return h.hexdigest()

    def _aead(self, salt: bytes) -> AESGCM:
        return AESGCM(_derive(self.raw, b"reframe backup file v1", salt))


def _read(f: BinaryIO, n: int) -> bytes:
    """Exactly n bytes, or fewer only at the end of the stream."""
    parts, left = [], n
    while left:
        part = f.read(left)
        if not part:
            break
        parts.append(part)
        left -= len(part)
    return b"".join(parts)


def _nonce(i: int, last: bool) -> bytes:
    return i.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


def seal(src: BinaryIO, dst: BinaryIO, keys: Keys, header: dict[str, Any] = None) -> None:
    head = json.dumps({**(header or {}), "key_id": keys.key_id}, sort_keys=True).encode()
    salt = os.urandom(SALT)
    prefix = MAGIC + bytes([VERSION]) + struct.pack(">I", len(head)) + head + salt
    dst.write(prefix)
    aead = keys._aead(salt)
    i, chunk = 0, _read(src, CHUNK)
    while True:
        following = _read(src, CHUNK) if len(chunk) == CHUNK else b""
        last = not following
        dst.write(aead.encrypt(_nonce(i, last), chunk, prefix))
        if last:
            return
        i, chunk = i + 1, following


def _prefix(src: BinaryIO) -> tuple[dict[str, Any], bytes]:
    start = _read(src, len(MAGIC) + 5)
    if len(start) < len(MAGIC) + 5 or start[:len(MAGIC)] != MAGIC:
        raise Damaged("That isn't a reframe backup file.")
    if start[len(MAGIC)] != VERSION:
        raise Damaged("This backup was made by a newer reframe; update reframe first.")
    (length,) = struct.unpack(">I", start[len(MAGIC) + 1:])
    if length > MAX_HEADER:
        raise Damaged("The backup file is damaged.")
    head = _read(src, length)
    salt = _read(src, SALT)
    if len(head) < length or len(salt) < SALT:
        raise Damaged("The backup file is damaged (cut off).")
    try:
        header = json.loads(head)
    except ValueError:
        raise Damaged("The backup file is damaged.")
    if not isinstance(header, dict):
        raise Damaged("The backup file is damaged.")
    return header, start + head + salt


def read_header(src: BinaryIO) -> dict[str, Any]:
    """The plaintext header, without decrypting anything. Not authenticated until unseal()."""
    return _prefix(src)[0]


def unseal(src: BinaryIO, dst: BinaryIO, keys: Keys) -> dict[str, Any]:
    """Decrypts src into dst and returns the header. On Damaged, dst may hold a part: discard it."""
    header, prefix = _prefix(src)
    if header.get("key_id") != keys.key_id:
        raise WrongKey("That key doesn't fit this backup.")
    aead = keys._aead(prefix[-SALT:])
    i, chunk = 0, _read(src, CHUNK + TAG)
    while True:
        if len(chunk) < TAG:
            raise Damaged("The backup file is damaged (cut off).")
        following = _read(src, CHUNK + TAG) if len(chunk) == CHUNK + TAG else b""
        last = not following
        try:
            dst.write(aead.decrypt(_nonce(i, last), chunk, prefix))
        except InvalidTag:
            raise Damaged("The backup file is damaged or was changed.")
        if last:
            return header
        i, chunk = i + 1, following
