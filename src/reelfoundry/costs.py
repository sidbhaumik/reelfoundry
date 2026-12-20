"""Cost estimates from the prices in config/pipeline.yaml.

Used twice, so the numbers always agree: the forecast shown at gates 1 and 2 (what
approving will start), and the gate-3 redo estimate. Every figure is an upper bound:
work already made with the same inputs comes from the cache for free.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from reelfoundry.agents.animator import voiced_lines
from reelfoundry.agents.art_director import slugify
from reelfoundry.config import Config
from reelfoundry.models import Shot, Stage, Storyboard, StoryState


def _section(cfg: Config, name: str) -> dict:
    return cfg.raw.get(name, {}) or {}


def image_cost(cfg: Config) -> float:
    return float(_section(cfg, "images").get("cost_per_image_usd", 0.0))


def keyframe_cost(cfg: Config) -> float:
    """One shot's keyframe: every version, plus Claude's pick when there is more than one."""
    ic = _section(cfg, "images")
    variants = max(1, int(ic.get("variants_per_shot", 1)))
    cost = variants * image_cost(cfg)
    if ic.get("judge", True) and variants > 1:
        cost += float(ic.get("judge_est_cost_usd", 0.05))
    return cost


def clip_takes(shot: Shot, cfg: Config) -> int:
    spoken = voiced_lines(shot, cfg.audio.mode)
    return max(1, int(_section(cfg, "video").get("dialogue_variants", 1))) if spoken else 1


def clip_cost(shot: Shot, cfg: Config) -> float:
    """One shot's clip: every take (dialogue shots get several), plus their transcripts."""
    vc = _section(cfg, "video")
    rate = float((vc.get("cost_per_sec_usd", {}) or {}).get(str(vc.get("resolution")), 0.0))
    takes = clip_takes(shot, cfg)
    cost = rate * shot.duration_sec * takes
    if takes > 1:
        cost += takes * float(vc.get("transcribe_est_cost_usd", 0.002))
    return cost


def agent_est(cfg: Config, agent: str, default: float) -> float:
    return float(_section(cfg, agent).get("est_cost_usd", default))


def editor_cost(cfg: Config) -> float:
    return agent_est(cfg, "editor", 0.10)


def story_director_cost(cfg: Config) -> float:
    return agent_est(cfg, "story_director", 0.25)


def social_cost(cfg: Config) -> float:
    return agent_est(cfg, "social", 0.02)


# ---------- forecast at gates 1 and 2 ----------


@dataclass
class CostLine:
    label: str  # e.g. "6 keyframes"
    usd: float
    note: str = ""  # e.g. "you approve them at gate 2 first"


@dataclass
class Forecast:
    """What approving the current gate will start, before anything is spent."""

    lines: list[CostLine] = field(default_factory=list)
    spent: float = 0.0
    budget: float = 0.0
    dry_run: bool = False

    @property
    def total(self) -> float:
        return round(sum(c.usd for c in self.lines), 2)

    @property
    def left(self) -> float:
        return round(self.budget - self.spent, 2)

    @property
    def over_budget(self) -> bool:
        return not self.dry_run and self.total > self.left

    def summary(self) -> str:
        """One line: 'Approving starts: 6 keyframes $0.90 · 6 clips $2.10 ≈ $3.00'."""
        if self.dry_run:
            return "Approving continues the dry run: placeholders only, $0.00."
        parts = [f"{c.label} ${c.usd:.2f}" for c in self.lines]
        return f"Approving starts: {' · '.join(parts)} ≈ ${self.total:.2f} at most."

    def details(self) -> list[str]:
        out = [self.summary()]
        out += [f"{c.label}: {c.note}" for c in self.lines if c.note and not self.dry_run]
        if not self.dry_run:
            out.append(
                f"Spent so far ${self.spent:.2f}, budget left ${self.left:.2f}. "
                "Work already made with the same inputs is reused for free."
            )
        if self.over_budget:
            out.append(
                f"Over budget: this needs up to ${self.total:.2f} but only ${self.left:.2f} is "
                "left. Raise budget.budget_usd in config/pipeline.yaml, or the run will stop "
                "when the money runs out."
            )
        return out


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def new_characters(sb: Storyboard, library: Path) -> list[str]:
    """Characters with no approved sheet in the library: each needs a new sheet."""
    names = sorted({c for s in sb.shots for c in s.characters})
    return [n for n in names if not (library / slugify(n) / "sheet.png").exists()]


def forecast(state: StoryState, sb: Storyboard, cfg: Config, library: Path) -> Forecast:
    """Everything still to be made up to the reel at gate 3, given where the story is."""
    fc = Forecast(spent=state.cost_usd, budget=cfg.budget.budget_usd, dry_run=state.dry_run)
    shots = {s.id: s for s in sb.shots}
    status = {sid: state.shots.get(sid, "PENDING") for sid in shots}
    if state.stage in (Stage.STORYBOARD_READY, Stage.STORYBOARD_APPROVED):
        chars = new_characters(sb, library)
        if chars:
            fc.lines.append(
                CostLine(
                    _plural(len(chars), "character sheet"),
                    len(chars) * image_cost(cfg),
                    f"{', '.join(chars)}; you approve them at gate 2 before anything else",
                )
            )
    keyframes = [sid for sid, st in status.items() if st == "PENDING"]
    clips = [sid for sid, st in status.items() if st in ("PENDING", "IMAGE_DONE")]
    if keyframes:
        fc.lines.append(
            CostLine(_plural(len(keyframes), "keyframe"), len(keyframes) * keyframe_cost(cfg))
        )
    if clips:
        dialogue = sum(1 for sid in clips if clip_takes(shots[sid], cfg) > 1)
        secs = sum(shots[sid].duration_sec for sid in clips)
        takes = "gets" if dialogue == 1 else "get"
        note = f"{secs}s of video" + (
            f"; {_plural(dialogue, 'dialogue shot')} {takes} several takes" if dialogue else ""
        )
        fc.lines.append(
            CostLine(
                _plural(len(clips), "clip"), sum(clip_cost(shots[sid], cfg) for sid in clips), note
            )
        )
    fc.lines.append(CostLine("edit", editor_cost(cfg)))
    if fc.dry_run:
        for c in fc.lines:
            c.usd = 0.0
    for c in fc.lines:
        c.usd = round(c.usd, 2)
    return fc
