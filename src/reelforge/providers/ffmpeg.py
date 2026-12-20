"""FFmpeg helpers. Commands are built as argument lists (testable) and run via subprocess."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise FFmpegError("ffmpeg not found: install it (macOS: brew install ffmpeg)")
    return path


def ken_burns_cmd(
    ff: str, image: Path, out: Path, duration_sec: float, width: int, height: int, fps: int
) -> list[str]:
    """A slow push-in on a still, with a silent stereo track so clips can be joined later."""
    frames = max(1, round(duration_sec * fps))
    step = 0.12 / frames  # zoom from 1.0 to 1.12 across the clip
    vf = (
        f"[0:v]scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='min(zoom+{step:.6f},1.12)':d={frames}:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps},"
        "format=yuv420p[v]"
    )
    return [
        ff, "-y", "-loglevel", "error",
        "-loop", "1", "-i", str(image),
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-filter_complex", vf, "-map", "[v]", "-map", "1:a",
        "-t", f"{duration_sec:g}", "-r", str(fps),
        "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest",
        str(out),
    ]  # fmt: skip


def run(cmd: list[str]) -> None:
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        raise FFmpegError(f"ffmpeg failed: {e.stderr.strip()[-500:]}") from e


def ken_burns(image: Path, out: Path, duration_sec: float, width: int, height: int, fps: int):
    out.parent.mkdir(parents=True, exist_ok=True)
    run(ken_burns_cmd(ffmpeg_bin(), image, out, duration_sec, width, height, fps))
    return out
