"""Is this machine ready for a real run? Plain checks, shared by `reel check` and the web app.

Keys are only checked for being set: their values are never read into a message, printed
or logged.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from reelfoundry.config import Config

MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}  # same list as the Editor's


@dataclass
class Check:
    name: str
    level: str  # ok | warn | missing
    detail: str
    needed_for: str = "real"  # real | all (dry runs too) | info

    @property
    def ok(self) -> bool:
        return self.level == "ok"

    @property
    def mark(self) -> str:
        return {"ok": "✓", "warn": "!", "missing": "✗"}[self.level]


def _set(*names: str) -> bool:
    return any(os.environ.get(n, "").strip() for n in names)


def music_dir(cfg: Config) -> Path:
    return Path((cfg.raw.get("music", {}) or {}).get("library_dir", "assets/music"))


def music_tracks(cfg: Config) -> list[Path]:
    d = music_dir(cfg)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.suffix.lower() in MUSIC_EXTS)


def checks(cfg: Config) -> list[Check]:
    out = [
        Check(
            "Gemini key",
            "ok" if _set("GEMINI_API_KEY", "GOOGLE_API_KEY") else "missing",
            "GEMINI_API_KEY is set"
            if _set("GEMINI_API_KEY", "GOOGLE_API_KEY")
            else "add GEMINI_API_KEY to .env: pictures and clips need it",
        ),
        Check(
            "Claude key",
            "ok" if _set("ANTHROPIC_API_KEY") else "warn",
            "ANTHROPIC_API_KEY is set"
            if _set("ANTHROPIC_API_KEY")
            else "not in .env: Claude steps work only if Claude Code is signed in on this "
            "machine. Add ANTHROPIC_API_KEY to be sure",
        ),
    ]
    mode = cfg.audio.mode
    if mode in ("elevenlabs", "hybrid"):
        has = _set("ELEVENLABS_API_KEY")
        out.append(
            Check(
                "ElevenLabs key",
                "ok" if has else "missing",
                "ELEVENLABS_API_KEY is set"
                if has
                else f"audio.mode is {mode}: add ELEVENLABS_API_KEY to .env",
            )
        )
    for tool, name in (("ffmpeg", "FFmpeg"), ("ffprobe", "FFprobe")):
        found = shutil.which(tool)
        out.append(
            Check(
                name,
                "ok" if found else "missing",
                "found" if found else "not found: install FFmpeg (macOS: brew install ffmpeg)",
                needed_for="all",
            )
        )
    n = len(music_tracks(cfg))
    out.append(
        Check(
            "Music",
            "ok",  # optional: clips already carry voices, effects and ambience
            f"{n} track{'s' if n != 1 else ''} in {music_dir(cfg)}"
            if n
            else "optional, none added: reels use Gemini's voices, effects and ambience. "
            f"Add tracks to {music_dir(cfg)} for music under the whole reel",
            needed_for="info",
        )
    )
    out.append(
        Check(
            "Budget",
            "ok",
            f"${cfg.budget.budget_usd:g} per story (budget.budget_usd)",
            needed_for="info",
        )
    )
    return out


def blockers(cfg: Config, dry_run: bool) -> list[Check]:
    """What stops a run: FFmpeg always; missing keys only for a real run. Warnings never."""
    return [
        c
        for c in checks(cfg)
        if c.level == "missing"
        and (c.needed_for == "all" or (c.needed_for == "real" and not dry_run))
    ]


def report(cfg: Config) -> str:
    return "\n".join(f"{c.mark} {c.name}: {c.detail}" for c in checks(cfg))
