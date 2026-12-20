"""What the review page shows for a story: plain data, no Streamlit (so it is testable).

The page itself is `review_app.py`; its buttons call the same Orchestrator methods as the
CLI (`run`, `approve`, `plan_rejection` + `reject`, `reopen`), so every gate rule holds:
nothing is approved unless the user clicks Approve.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from reelfoundry.models import GATES, Stage
from reelfoundry.studio import Studio

WAITING = set(GATES) | {Stage.NEEDS_INPUT}


@dataclass
class StoryRow:
    name: str
    stage: Stage | None  # None: brief written, never run
    version: int = 0
    cost_usd: float = 0.0
    dry_run: bool = False

    @property
    def waiting(self) -> bool:
        return self.stage in WAITING

    @property
    def label(self) -> str:
        if self.stage is None:
            return f"{self.name} · not started"
        flag = " · waiting for you" if self.waiting else ""
        dry = " · dry run" if self.dry_run else ""
        return f"{self.name} · {self.stage.value}{flag}{dry}"


@dataclass
class GateView:
    story: str
    stage: Stage | None
    kind: str  # not_started | needs_input | storyboard | characters | reel | final | stopped
    heading: str
    texts: dict[str, str] = field(default_factory=dict)  # section title -> markdown
    images: list[Path] = field(default_factory=list)
    video: Path | None = None
    history: list[str] = field(default_factory=list)
    version: int = 0
    cost_usd: float = 0.0
    dry_run: bool = False


def story_rows(studio: Studio) -> list[StoryRow]:
    """Every story: those with a state first (waiting ones on top), then unstarted drafts."""
    states = {st.story: st for st in studio.all_states()}
    rows = [
        StoryRow(n, st.stage, st.reel_version, st.cost_usd, st.dry_run) for n, st in states.items()
    ]
    rows.sort(key=lambda r: (not r.waiting, r.name))
    rows += [StoryRow(n, None) for n in studio.drafts() if n not in states]
    return rows


def _read(path: Path) -> str | None:
    return path.read_text() if path.exists() else None


def gate_view(studio: Studio, story: str) -> GateView:
    p = studio.paths(story)
    has_state = p.state_file.exists()
    st = studio.load(story)
    base = dict(
        story=story,
        history=st.history[-10:],
        version=st.reel_version,
        cost_usd=st.cost_usd,
        dry_run=st.dry_run,
    )
    texts: dict[str, str] = {}

    def add(title: str, path: Path) -> None:
        if (text := _read(path)) is not None:
            texts[title] = text

    if not has_state:
        add("Brief", p.brief)
        return GateView(stage=None, kind="not_started", heading="Not started", texts=texts, **base)
    stage = st.stage
    if stage == Stage.NEEDS_INPUT:
        add("Questions from the Story Director", p.draft / "questions.md")
        add("Brief", p.brief)
        return GateView(
            stage=stage,
            kind="needs_input",
            heading="The brief needs more input: edit brief.md, then Run",
            texts=texts,
            **base,
        )
    if stage == Stage.STORYBOARD_READY:
        add("Storyboard", p.storyboard / "storyboard.md")
        return GateView(
            stage=stage, kind="storyboard", heading="Gate 1: storyboard", texts=texts, **base
        )
    if stage == Stage.CHARACTERS_READY:
        images = sorted(p.characters.glob("*.png")) if p.characters.exists() else []
        return GateView(
            stage=stage,
            kind="characters",
            heading="Gate 2: character sheets",
            images=images,
            **base,
        )
    if stage == Stage.IN_REVIEW:
        v = st.reel_version
        add(f"Review notes v{v}", p.review / f"review_v{v}.md")
        add(f"Revision v{v}", p.review / f"revision_v{v}.md")
        add("Clips and transcripts", p.clips / "clips.md")
        sheet = p.review / f"reel_v{v}_contact_sheet.png"
        reel = p.review / f"reel_v{v}.mp4"
        return GateView(
            stage=stage,
            kind="reel",
            heading=f"Gate 3: reel v{v}",
            texts=texts,
            images=[sheet] if sheet.exists() else [],
            video=reel if reel.exists() else None,
            **base,
        )
    if stage == Stage.FINAL:
        add("Summary", p.final / "summary.md")
        reel = p.final / f"{story}.mp4"
        return GateView(
            stage=stage,
            kind="final",
            heading="Final cut",
            texts=texts,
            video=reel if reel.exists() else None,
            **base,
        )
    return GateView(
        stage=stage,
        kind="stopped",
        heading=f"Stopped at {stage.value}: Run continues from here",
        **base,
    )
