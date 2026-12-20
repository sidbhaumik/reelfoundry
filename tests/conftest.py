import shutil
from pathlib import Path

import pytest

from reelforge.agents import fake_agents
from reelforge.config import load_config
from reelforge.orchestrator import Orchestrator
from reelforge.studio import Studio

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_BRIEF = ROOT / "studio" / "00_draft_storyboard" / "bulldog-vs-cat" / "brief.md"


@pytest.fixture(autouse=True)
def no_ffmpeg(monkeypatch):
    """Unit tests never shell out to ffmpeg (fast + deterministic)."""
    monkeypatch.setattr("reelforge.agents.fake._ffmpeg", lambda: None)


@pytest.fixture(autouse=True)
def no_paid_calls(monkeypatch):
    """Tests never call paid APIs: any real Claude call fails the test."""

    def _blocked(*a, **k):
        raise AssertionError("test tried to make a real Claude call — mock the llm")

    monkeypatch.setattr("reelforge.agents.story_director.call_claude", _blocked)
    monkeypatch.setattr("reelforge.agents.story_director._acall", _blocked)
    monkeypatch.setattr("reelforge.agents.keyframe_judge.call_claude_vision", _blocked)
    monkeypatch.setattr("reelforge.agents.keyframe_judge._acall", _blocked)
    monkeypatch.setattr("reelforge.agents.editor.call_claude", _blocked)
    monkeypatch.setattr("reelforge.agents.reviewer.call_claude", _blocked)

    def _blocked_image(*a, **k):
        raise AssertionError("test tried to make a real Gemini image call — use FakeImageProvider")

    monkeypatch.setattr("reelforge.providers.gemini_image._make_client", _blocked_image)
    monkeypatch.setattr("reelforge.providers.ffmpeg.run", _no_ffmpeg)
    monkeypatch.setattr("reelforge.providers.ffmpeg.capture", lambda cmd: "")


def _no_ffmpeg(cmd):
    """Unit tests never render: write a stub file where ffmpeg would have written."""
    from pathlib import Path

    Path(cmd[-1]).write_bytes(b"FAKE KEN BURNS")


@pytest.fixture
def studio(tmp_path) -> Studio:
    root = tmp_path / "studio"
    dest = root / "00_draft_storyboard" / "bulldog-vs-cat"
    dest.mkdir(parents=True)
    shutil.copy(SAMPLE_BRIEF, dest / "brief.md")
    return Studio(root)


@pytest.fixture
def config():
    return load_config(ROOT / "config" / "pipeline.yaml")


@pytest.fixture
def orch(studio, config) -> Orchestrator:
    return Orchestrator(studio, config, fake_agents())
