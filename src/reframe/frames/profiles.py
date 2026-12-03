"""What reframe knows about each model of frame it can turn into a kiosk.

Everything kiosk setup, restore and the agent assume about a frame's hardware and
firmware lives in a profile here. Setup reads the frame's model and Android version,
picks the matching profile and records its id in the frame's kiosk record, so restore
and the agent's config use the same one later. Kiosks set up before profiles existed
are Cozylas.

To support another frame, add a `Profile` to PROFILES and, if it runs an Android
version not in ANDROID, add that version here and in the agent's AndroidVersion.java
(docs/adding-frames.md).
"""

import re
from dataclasses import dataclass
from typing import Any, Optional

from .base import FrameError


@dataclass(frozen=True)
class Android:
    """Shell details that differ between Android versions, for setup over adb."""

    sdk: int  # ro.build.version.sdk
    name: str
    # The `dumpsys activity activities` line that names the app in front.
    focus_marker: str
    # Where Android saves apps being turned on or off, and how it marks one turned off.
    restrictions: str = "/data/system/users/0/package-restrictions.xml"
    disabled_marker: str = 'enabled="2"'


ANDROID = {
    23: Android(23, "Android 6", focus_marker="mFocusedActivity"),
    # Another version: add it here with what it prints, once tested on a frame.
}


@dataclass(frozen=True)
class Profile:
    id: str
    name: str  # for messages, e.g. "Cozyla CD-3X341F"
    models: tuple[str, ...]  # ro.product.model values it matches
    sdks: tuple[int, ...]  # the Android versions it was tested on (keys of ANDROID)
    # The frame's own slideshow app, turned off while it's a kiosk, and how messages name it.
    vendor_pkg: Optional[str]
    vendor_app: str
    # A system setting the firmware reads as a comma-separated list of apps not to kill
    # in the background; setup adds the agent and the kiosk, the agent keeps them there.
    keep_alive_setting: Optional[str]
    # The init script that turns adb over Wi-Fi back on at every power-on, so the agent
    # may close it after boot. None: nothing does, and the agent leaves adb open.
    adb_boot_rc: Optional[str]

    @property
    def restore_label(self) -> str:
        return f"Restore {self.vendor_app}" if self.vendor_pkg else "Restore the frame"

    @property
    def back_to(self) -> str:
        """What a restored frame shows, for messages."""
        return self.vendor_app if self.vendor_pkg else "how it was"


COZYLA = Profile(
    id="cozyla",
    name="Cozyla CD-3X341F",
    models=("Cozyla CD-3X341F",),
    sdks=(23,),
    vendor_pkg="com.cozyla.frame",
    vendor_app="the Cozyla app",
    # Allwinner's BackgroundManagerService force-stops apps that aren't on this list
    # soon after the screen goes off.
    keep_alive_setting="kill_background_services_list",
    adb_boot_rc="/init.sun8i.rc",
)

PROFILES = {p.id: p for p in (COZYLA,)}
DEFAULT = COZYLA  # frames whose record names no profile: every kiosk set up before profiles
DEFAULT_SDK = 23


def _model_key(model: str) -> str:
    """Compares models without case, spaces, dashes or underscores: getprop says
    "Cozyla CD-3X341F", `adb devices -l` says "Cozyla_CD_3X341F"."""
    return re.sub(r"[^a-z0-9]", "", model.lower())


def detect(model: str, sdk: str, manufacturer: str = "", release: str = "") -> Profile:
    """The profile for a frame's getprop values, or a FrameError saying it isn't supported."""
    for p in PROFILES.values():
        if _model_key(model) in (_model_key(m) for m in p.models) and sdk.strip() in (str(s) for s in p.sdks):
            return p
    what = " ".join(x for x in (manufacturer.strip(), model.strip()) if x) or "unknown model"
    supported = ", ".join(f"{p.name} ({', '.join(ANDROID[s].name for s in p.sdks)})" for p in PROFILES.values())
    raise FrameError(
        f"reframe can't set up this frame as a kiosk yet: it's a {what} on Android {release.strip() or '?'} "
        f"(SDK {sdk.strip() or '?'}), and reframe supports {supported}. "
        "docs/adding-frames.md explains what to check on it and how to add it."
    )


def for_frame(kiosk: dict[str, Any]) -> Profile:
    """The profile a frame's kiosk record names; the Cozyla's for records from before profiles."""
    pid = kiosk.get("profile")
    if pid is None:
        return DEFAULT
    if pid not in PROFILES:
        raise FrameError(f"this frame was set up with the {pid!r} profile, which this version of reframe doesn't know")
    return PROFILES[pid]


def android(kiosk: dict[str, Any]) -> Android:
    return ANDROID[kiosk.get("android_sdk", DEFAULT_SDK)]


def closes_adb(kiosk: dict[str, Any]) -> bool:
    """Whether the agent may close adb after boot. Kiosks from before the check: yes, as before."""
    return bool(kiosk.get("close_adb", True))


def vendor_state(original: dict[str, Any]) -> tuple[Optional[str], bool, bool]:
    """The vendor app's package, and whether it was installed and enabled before setup.

    Kiosks set up before profiles saved `cozyla_installed`/`cozyla_enabled`; those are
    read as they are (and left as they are, so an older server can still restore)."""
    if "cozyla_installed" in original:
        return COZYLA.vendor_pkg, bool(original["cozyla_installed"]), bool(original.get("cozyla_enabled"))
    return original.get("vendor_pkg"), bool(original.get("vendor_installed")), bool(original.get("vendor_enabled"))


_ADB_PORT_LINE = re.compile(r"^setprop\s+(?:service|persist)\.adb\.tcp\.port\s+([0-9]+)\s*$")


def rc_opens_adb(rc: str) -> bool:
    """Whether an init script sets adb's network port at boot (an uncommented setprop with a port)."""
    for line in rc.splitlines():
        m = _ADB_PORT_LINE.match(line.strip())
        if m and int(m.group(1)) > 0:
            return True
    return False
