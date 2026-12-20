"""Agent interfaces. Real agents (Phases 2–6) implement these same protocols."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from reelfoundry.config import Config
from reelfoundry.models import ReviewPlan, StoryState
from reelfoundry.studio import StoryPaths


def _quiet(_: str) -> None:
    pass


@dataclass
class StepContext:
    paths: StoryPaths
    state: StoryState
    config: Config
    say: Callable[[str], None] = _quiet  # progress for the person watching: "Clip 3 of 6 …"


class StoryDirector(Protocol):
    def run(self, ctx: StepContext) -> bool:
        """Write storyboard.md + shots.json. Return False (and write questions.md) if the
        brief needs more input."""


class CharacterArtist(Protocol):
    def run(self, ctx: StepContext) -> bool:
        """Ensure a sheet for each character. Return True if any NEW sheet needs approval."""


class ShotArtist(Protocol):
    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        """Generate keyframes for the given shots into paths.shots/shot_XX.png."""


class Animator(Protocol):
    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        """Generate clips for the given shots into paths.clips/shot_XX.mp4."""


class Editor(Protocol):
    def run(self, ctx: StepContext, version: int) -> None:
        """Render paths.review/reel_v{version}.mp4 from clips + storyboard."""


class Reviewer(Protocol):
    def plan(self, ctx: StepContext, notes: str) -> tuple[ReviewPlan, str, list[str]]:
        """Map gate-3 notes to the smallest redo per shot: (plan, source, log)."""


class Social(Protocol):
    def run(self, ctx: StepContext, notes: str = "") -> list[str]:
        """Write the final cut's post.md (caption, hashtags, alt text) and cover.jpg."""


@dataclass
class AgentSet:
    story_director: StoryDirector
    character_artist: CharacterArtist
    shot_artist: ShotArtist
    animator: Animator
    editor: Editor
    reviewer: Reviewer | None = None  # None: 'shot N' in the notes (dry runs)
    social: Social | None = None  # None: no Instagram post is written
