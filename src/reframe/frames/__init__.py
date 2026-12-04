"""Frame adapters (where photos go) and the list of frames this worker drives."""

from ..config import FRAME_SETTING, Config
from .base import Frame, FrameError
from .cozyla_adb import CozylaAdbFrame
from .folder import FolderFrame
from .registry import KINDS, FrameConfig, converts_videos, display_for, load_all, screen_for, settings, web_media_dir
from .web import WebFrame

DEFAULT_MAX_PX = 1920
# Cozyla's hardware video decoder needs sides in multiples of 32 (docs/cozyla-frame.md);
# H.264 in yuv420p only needs them even.
COZYLA_VIDEO_MULTIPLE = 32
DEFAULT_VIDEO_MULTIPLE = 2


def default_photo_size(frame: FrameConfig) -> int:
    """The frame type's photo size, for frames whose screen size isn't known."""
    return CozylaAdbFrame.max_px if frame.kind == "cozyla_adb" else DEFAULT_MAX_PX


def photo_size(cfg: Config, frame: FrameConfig) -> int:
    """The longest side photos and videos are fitted to: the frame's setting, else the
    screen its agent reported, else the frame type's default."""
    explicit = FRAME_SETTING["photo_size"].typed(settings(cfg, frame)["photo_size"])
    if explicit:
        return explicit
    if frame.agent_key:
        from .. import agent  # agent imports this package

        size = agent.screen_size(cfg, frame.id)
        if size:
            return max(size)
    return default_photo_size(frame)


def video_multiple(cfg: Config, frame: FrameConfig) -> int:
    """What converted videos' sides are cropped to a multiple of."""
    value = settings(cfg, frame)["video_multiple"]
    if value in FRAME_SETTING["video_multiple"].options and value != "auto":
        return int(value)
    return COZYLA_VIDEO_MULTIPLE if frame.kind == "cozyla_adb" else DEFAULT_VIDEO_MULTIPLE


def build(cfg: Config, frame: FrameConfig) -> Frame:
    """The adapter for a configured frame, sized for its screen. Cheap: nothing connects until it's used."""
    adapter: Frame
    if frame.is_kiosk:
        # The kiosk plays the slideshow this server hosts.
        adapter = WebFrame(web_media_dir(cfg.data_dir, frame.id))
    elif frame.kind == "cozyla_adb":
        adapter = CozylaAdbFrame(frame.address)
    elif frame.kind == "folder":
        adapter = FolderFrame(frame.folder)
    elif frame.kind in ("web", "ha"):
        adapter = WebFrame(web_media_dir(cfg.data_dir, frame.id))
    else:
        raise FrameError(f"unknown frame type {frame.kind!r}; choose one of {', '.join(KINDS)}")
    adapter.max_px = photo_size(cfg, frame)
    return adapter


def largest_max_px(cfg: Config) -> int:
    """Download size that suits every frame, for the listing test's samples."""
    return max((photo_size(cfg, f) for f in load_all(cfg)), default=DEFAULT_MAX_PX)


__all__ = ["Frame", "FrameConfig", "FrameError", "KINDS", "build", "converts_videos", "default_photo_size", "display_for",
           "largest_max_px", "load_all", "photo_size", "screen_for", "video_multiple"]
