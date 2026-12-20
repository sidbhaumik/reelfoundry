"""Shared wiring for every front end (CLI, watcher, review page): agents + orchestrator."""

from __future__ import annotations

from pathlib import Path

from reelforge.agents import AgentSet, fake_agents
from reelforge.agents.animator import AnimatorError
from reelforge.agents.art_director import ArtDirectorError
from reelforge.agents.editor import EditorError
from reelforge.agents.story_director import StoryDirectorError
from reelforge.budget import BudgetExceeded
from reelforge.config import load_config
from reelforge.orchestrator import Orchestrator, PipelineError
from reelforge.providers.ffmpeg import FFmpegError
from reelforge.providers.gemini_image import ImageGenError
from reelforge.providers.video import VideoGenError
from reelforge.studio import Studio

# Errors an agent run can end with; front ends show the message instead of a traceback.
AGENT_ERRORS = (
    PipelineError,
    StoryDirectorError,
    BudgetExceeded,
    ArtDirectorError,
    ImageGenError,
    AnimatorError,
    VideoGenError,
    EditorError,
    FFmpegError,
)


def real_agents() -> AgentSet:
    """The real (paid) agent for every stage."""
    from reelforge.agents.animator import Animator
    from reelforge.agents.art_director import ArtDirector, KeyframeArtist
    from reelforge.agents.editor import Editor
    from reelforge.agents.reviewer import Reviewer
    from reelforge.agents.story_director import StoryDirector

    return AgentSet(
        story_director=StoryDirector(),
        character_artist=ArtDirector(),
        shot_artist=KeyframeArtist(),
        animator=Animator(),
        editor=Editor(),
        reviewer=Reviewer(),
    )


def build_orchestrator(studio: Path, config: Path, dry_run: bool) -> Orchestrator:
    agents = fake_agents() if dry_run else real_agents()
    return Orchestrator(Studio(studio), load_config(config), agents)
