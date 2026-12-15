"""Load config/pipeline.yaml into typed settings."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel


class ReelCfg(BaseModel):
    width: int = 1080
    height: int = 1920
    fps: int = 30
    max_length_sec: int = 90
    default_clip_sec: int = 10
    min_clip_sec: int = 3
    max_clip_sec: int = 15
    quick_cut_min_sec: int = 3  # comedy / "quick cuts" briefs prefer shots in this range
    quick_cut_max_sec: int = 5
    hook_sec: float = 2.0  # the hook must land within this many seconds of shot 1


class BudgetCfg(BaseModel):
    budget_usd: float = 15
    warn_at_pct: int = 70


class AudioCfg(BaseModel):
    mode: str = "native"
    loudness_lufs: float = -14
    words_per_sec_max: float = 2.5
    edge_padding_sec: float = 0.5


class Config(BaseModel):
    reel: ReelCfg = ReelCfg()
    budget: BudgetCfg = BudgetCfg()
    audio: AudioCfg = AudioCfg()
    models: dict[str, str] = {}
    raw: dict = {}


def load_config(path: Path | None = None) -> Config:
    path = path or Path("config/pipeline.yaml")
    if not path.exists():
        return Config()
    data = yaml.safe_load(path.read_text()) or {}
    return Config(
        reel=ReelCfg(**data.get("reel", {})),
        budget=BudgetCfg(**data.get("budget", {})),
        audio=AudioCfg(**data.get("audio", {})),
        models=data.get("models", {}) or {},
        raw=data,
    )
