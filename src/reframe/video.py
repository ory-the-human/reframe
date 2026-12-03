"""Re-encodes videos so frames' decoders play them, e.g. the Cozyla's (docs/cozyla-frame.md)."""

import subprocess
from pathlib import Path


def video_filter(max_px: int, multiple: int) -> str:
    """Fit within max_px (never upscaled), then crop the sides to multiples of `multiple` (even, for yuv420p)."""
    m = max(2, multiple + multiple % 2)
    return (f"scale=w=min(iw\\,iw*{max_px}/max(iw\\,ih)):h=-2,crop=trunc(iw/{m})*{m}:trunc(ih/{m})*{m},"
            "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709")


def convert(src: Path, max_px: int, multiple: int) -> Path:
    """H.264 8-bit fitted within max_px, sides cropped to multiples of `multiple`."""
    dest = src.with_suffix(".conv.mp4")
    vf = video_filter(max_px, multiple)
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", vf, "-c:v", "libx264", "-profile:v", "main",
                        "-crf", "23", "-c:a", "aac", "-movflags", "+faststart", str(dest)],
                       check=True, capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("ffmpeg isn't installed")
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"ffmpeg failed: {' '.join(e.stderr.strip().splitlines()[-1:]) or e}")
    return dest
