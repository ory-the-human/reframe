"""A rooted Android frame (Cozyla) over adb on Wi-Fi.

adb is how kiosk setup and restore reach the frame (kiosk.py). Photos never go
over it: a `cozyla_adb` frame shows them once it's set up as a kiosk, which plays
this server's slideshow. Pushing them into the Cozyla app didn't work, since its
cloud sync deletes them (docs/cozyla-frame.md), so that mode was removed.
"""

import subprocess
from pathlib import Path

from .base import FrameError

NEEDS_KIOSK = "not set up as a kiosk yet, so it gets no photos: set it up from its page or with `reframe kiosk setup`"


def adb(address: str, *args: str, timeout: int = 60) -> str:
    result = subprocess.run(
        ["adb", "-s", address, *args], capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        raise FrameError(f"adb {' '.join(args)} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


def connect(address: str) -> None:
    # `adb connect` exits 0 even when it fails, so check the output instead.
    out = subprocess.run(
        ["adb", "connect", address], capture_output=True, text=True, timeout=30
    ).stdout
    if "connected to" not in out:
        raise FrameError(
            f"could not connect to {address}: {out.strip()} (a reframe kiosk opens adb only for "
            "2 minutes after it powers on: unplug the frame, plug it back in and retry)"
        )


class CozylaAdbFrame:
    kind = "cozyla_adb"
    max_px = 1280  # 800x1280 panel

    def __init__(self, address: str):
        self.address = address
        self._connected = False

    def run(self, *args: str, timeout: int = 60) -> str:
        if not self._connected:
            connect(self.address)
            self._connected = True
        return adb(self.address, *args, timeout=timeout)

    def close(self) -> None:
        """Disconnect: the agent on a kiosk frame closes adb once nothing is connected."""
        if self._connected:
            subprocess.run(["adb", "disconnect", self.address], capture_output=True, timeout=30)
            self._connected = False

    def shell(self, command: str, timeout: int = 60) -> str:
        """Run a shell command and raise if it fails.

        Old adbd (Android 6) doesn't report exit codes, so the command echoes its own.
        """
        out = self.run("shell", f"{command}; echo __rc=$?", timeout=timeout).replace("\r", "")
        body, _, rc = out.rstrip("\n").rpartition("__rc=")
        if rc.strip() != "0":
            raise FrameError(f"`{command}` failed on {self.address}: {body.strip() or 'exit ' + rc.strip()}")
        return body

    def check(self) -> dict[str, str]:
        props = {
            "model": "ro.product.model",
            "android": "ro.build.version.release",
            "build": "ro.build.display.id",
        }
        try:
            info = {k: self.run("shell", "getprop", p).strip() for k, p in props.items()}
            info["whoami"] = self.run("shell", "id", "-un").strip()
            info["screen"] = self.run("shell", "wm", "size").strip()
        finally:
            self.close()
        return info

    # The sync skips these frames until they're kiosks; nothing is copied or deleted over adb.
    def put(self, local: Path, name: str) -> str:
        raise FrameError(NEEDS_KIOSK)

    def remove(self, frame_path: str) -> None:
        raise FrameError(NEEDS_KIOSK)
