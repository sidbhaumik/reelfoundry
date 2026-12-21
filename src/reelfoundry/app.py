"""Shared wiring for every front end (CLI, watcher, web app): agents + orchestrator."""

from __future__ import annotations

from pathlib import Path

from reelfoundry.agents import AgentSet, fake_agents
from reelfoundry.agents.animator import AnimatorError
from reelfoundry.agents.art_director import ArtDirectorError
from reelfoundry.agents.editor import EditorError
from reelfoundry.agents.story_director import StoryDirectorError
from reelfoundry.archive import ArchiveError
from reelfoundry.budget import BudgetExceeded
from reelfoundry.config import load_config
from reelfoundry.library import LibraryError
from reelfoundry.orchestrator import Orchestrator, PipelineError
from reelfoundry.providers.ffmpeg import FFmpegError
from reelfoundry.providers.gemini_image import ImageGenError
from reelfoundry.providers.video import VideoGenError
from reelfoundry.studio import Studio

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
    LibraryError,
    ArchiveError,
)


def real_agents() -> AgentSet:
    """The real (paid) agent for every stage."""
    from reelfoundry.agents.animator import Animator
    from reelfoundry.agents.art_director import ArtDirector, KeyframeArtist
    from reelfoundry.agents.editor import Editor
    from reelfoundry.agents.reviewer import Reviewer
    from reelfoundry.agents.social import SocialWriter
    from reelfoundry.agents.story_director import StoryDirector

    return AgentSet(
        story_director=StoryDirector(),
        character_artist=ArtDirector(),
        shot_artist=KeyframeArtist(),
        animator=Animator(),
        editor=Editor(),
        reviewer=Reviewer(),
        social=SocialWriter(),
    )


def build_orchestrator(studio: Path, config: Path, dry_run: bool) -> Orchestrator:
    agents = fake_agents() if dry_run else real_agents()
    return Orchestrator(Studio(studio), load_config(config), agents)
