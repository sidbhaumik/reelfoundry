"""Folder layout of the studio and state.json persistence."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from reelfoundry.models import StoryState, now

STAGE_DIRS = {
    "draft": "00_draft_storyboard",
    "storyboard": "01_polished_storyboard",
    "shots": "02_shots",
    "review": "03_review",
    "final": "04_final_cut",
}


@dataclass(frozen=True)
class StoryPaths:
    root: Path  # studio root
    story: str

    def _d(self, key: str) -> Path:
        return self.root / STAGE_DIRS[key] / self.story

    @property
    def draft(self) -> Path:
        return self._d("draft")

    @property
    def brief(self) -> Path:
        return self.draft / "brief.md"

    @property
    def storyboard(self) -> Path:
        return self._d("storyboard")

    @property
    def shots_json(self) -> Path:
        return self.storyboard / "shots.json"

    @property
    def shots(self) -> Path:
        return self._d("shots")

    @property
    def characters(self) -> Path:
        return self.shots / "characters"

    @property
    def clips(self) -> Path:
        return self.shots / "clips"

    @property
    def review(self) -> Path:
        return self._d("review")

    @property
    def final(self) -> Path:
        return self._d("final")

    @property
    def library(self) -> Path:
        return self.root / "characters"

    @property
    def state_file(self) -> Path:
        return self.root / "_state" / f"{self.story}.json"


class Studio:
    def __init__(self, root: Path):
        self.root = root

    def paths(self, story: str) -> StoryPaths:
        return StoryPaths(self.root, story)

    def resolve_story(self, ref: str) -> str:
        """Accept a story name or a path to its folder/brief."""
        p = Path(ref)
        if p.name == "brief.md":
            p = p.parent
        return p.name

    def load(self, story: str) -> StoryState:
        f = self.paths(story).state_file
        if f.exists():
            return StoryState.model_validate_json(f.read_text())
        return StoryState(story=story)

    def save(self, state: StoryState) -> None:
        f = self.paths(state.story).state_file
        f.parent.mkdir(parents=True, exist_ok=True)
        state.updated_at = now()
        f.write_text(state.model_dump_json(indent=2))

    def all_states(self) -> list[StoryState]:
        d = self.root / "_state"
        if not d.exists():
            return []
        return [
            StoryState.model_validate_json(f.read_text())
            for f in sorted(d.glob("*.json"))
            if not f.stem.startswith("_")  # _library.json: library redraw costs, not a story
        ]

    def drafts(self) -> list[str]:
        d = self.root / STAGE_DIRS["draft"]
        return (
            sorted(p.name for p in d.iterdir() if (p / "brief.md").exists()) if d.exists() else []
        )


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, default=str))
