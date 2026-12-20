"""Adding music to the library from the web app. Music only ever comes from the user: a
file they upload and confirm they may use. Nothing is downloaded."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from reelfoundry.config import Config
from reelfoundry.providers import ffmpeg
from reelfoundry.setup import MUSIC_EXTS, music_dir

MAX_MB = 25
MIN_SEC = 5.0  # shorter than this is a sound effect, not a music bed


def safe_name(name: str) -> str:
    """lowercase-words-and-dashes.ext, from whatever the upload was called."""
    p = Path(name)
    stem = re.sub(r"[^a-z0-9]+", "-", p.stem.lower()).strip("-")[:60] or "track"
    return f"{stem}{p.suffix.lower()}"


def save_track(
    cfg: Config, name: str, data: bytes, licensed: bool
) -> tuple[Path | None, list[str]]:
    """(saved path, problems). Checks the licence box, type, size and that FFprobe finds
    real audio of at least MIN_SEC; never overwrites a track already in the library."""
    ext = Path(name).suffix.lower()
    problems = []
    if not licensed:
        problems.append("Tick the box to confirm you own this track or may use it")
    if ext not in MUSIC_EXTS:
        problems.append(f"{name}: use an MP3, WAV, M4A, AAC, FLAC or OGG file")
    elif len(data) > MAX_MB * 1024 * 1024:
        problems.append(f"{name}: larger than {MAX_MB} MB")
    if problems:
        return None, problems
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / f"upload{ext}"
        probe.write_bytes(data)
        seconds = ffmpeg.audio_duration(probe)
    if seconds is None:
        return None, [f"{name}: no audio found in this file"]
    if seconds < MIN_SEC:
        return None, [f"{name}: only {seconds:.1f}s long; a music bed needs {MIN_SEC:g}s or more"]
    d = music_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    base = safe_name(name)
    out, n = d / base, 2
    while out.exists():
        out = d / f"{Path(base).stem}-{n}{ext}"
        n += 1
    out.write_bytes(data)
    return out, []


def redo_note(track: Path) -> str:
    return f"Re-edit only, no new pictures or clips: use the music track {track.name}."
