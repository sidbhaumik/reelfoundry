"""Deterministic storyboard rules, applied in code after any LLM output."""

from __future__ import annotations

import math

from reelforge.config import Config
from reelforge.models import Storyboard


def plan_durations(length_sec: int, cfg: Config) -> list[int]:
    """Split a reel into whole-second shots near the default clip length, within min/max."""
    r = cfg.reel
    n = max(1, math.ceil(length_sec / r.default_clip_sec))
    while length_sec / n > r.max_clip_sec:
        n += 1
    base, extra = divmod(length_sec, n)
    durations = [base + (1 if i < extra else 0) for i in range(n)]
    if min(durations) < r.min_clip_sec:
        raise ValueError(f"reel of {length_sec}s cannot be split into shots ≥ {r.min_clip_sec}s")
    return durations


def check_storyboard(sb: Storyboard, cfg: Config) -> list[str]:
    """Return rule violations (empty list = valid)."""
    errs: list[str] = []
    a, r = cfg.audio, cfg.reel
    total = sum(s.duration_sec for s in sb.shots)
    if total != sb.total_sec:
        errs.append(f"shot durations sum to {total}s, expected {sb.total_sec}s")
    for i, s in enumerate(sb.shots, start=1):
        if s.id != f"shot_{i:02d}":
            errs.append(f"{s.id}: expected id shot_{i:02d}")
        if not r.min_clip_sec <= s.duration_sec <= r.max_clip_sec:
            errs.append(
                f"{s.id}: duration {s.duration_sec}s outside {r.min_clip_sec}-{r.max_clip_sec}s"
            )
        usable = s.duration_sec - 2 * a.edge_padding_sec
        words = sum(len(ln.text.split()) for ln in s.lines)
        if words and words / usable > a.words_per_sec_max:
            errs.append(f"{s.id}: {words} words in {usable:.1f}s is too fast to speak")
        for ln in s.lines:
            if ln.start_sec < a.edge_padding_sec:
                errs.append(
                    f"{s.id}: line by {ln.speaker} starts before {a.edge_padding_sec}s padding"
                )
    return errs
