"""Phase 8: saving a brief starts its story (debounced, never past a gate)."""

from reelfoundry.models import Stage
from reelfoundry.watch import BriefWatcher

STORY = "bulldog-vs-cat"


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _watcher(studio, ran, clock):
    return BriefWatcher(studio, ran.append, debounce=3.0, clock=clock)


def test_only_draft_briefs_count(studio):
    w = _watcher(studio, [], Clock())
    drafts = studio.root / "00_draft_storyboard"
    assert w.story_for(drafts / STORY / "brief.md") == STORY
    assert w.story_for(drafts / STORY / "notes.md") is None
    assert w.story_for(drafts / STORY / ".brief.md.swp") is None
    assert w.story_for(studio.root / "01_polished_storyboard" / STORY / "brief.md") is None


def test_waits_for_the_brief_to_be_quiet(studio):
    ran, clock = [], Clock()
    w = _watcher(studio, ran, clock)
    brief = studio.paths(STORY).brief
    w.on_path(brief)
    clock.t = 2.0
    w.on_path(brief)  # saved again: the quiet period restarts
    clock.t = 4.0
    assert w.tick() == [] and ran == []
    clock.t = 5.1
    assert w.tick() == [STORY] and ran == [STORY]
    clock.t = 20.0
    assert w.tick() == []  # one save, one run


def test_never_restarts_a_story_past_the_draft(studio, orch):
    orch.run(STORY, dry_run=True)  # → STORYBOARD_READY (gate 1)
    ran, clock = [], Clock()
    w = _watcher(studio, ran, clock)
    w.on_path(studio.paths(STORY).brief)
    clock.t = 10.0
    assert w.tick() == [] and ran == []
    assert studio.load(STORY).stage == Stage.STORYBOARD_READY


def test_needs_input_runs_again_after_the_fix(studio):
    st = studio.load(STORY)
    st.stage = Stage.NEEDS_INPUT
    studio.save(st)
    ran, clock = [], Clock()
    w = _watcher(studio, ran, clock)
    w.on_path(studio.paths(STORY).brief)
    clock.t = 3.0
    assert w.tick() == [STORY]


def test_lists_waiting_briefs_without_running_them(studio):
    ran = []
    w = _watcher(studio, ran, Clock())
    assert w.not_started() == [STORY] and ran == []


def test_cli_watch_runs_a_saved_brief(studio, monkeypatch):
    """`reel watch --dry-run` wires the watcher to the orchestrator (loop replaced)."""
    from typer.testing import CliRunner

    from reelfoundry.cli import app
    from tests.conftest import ROOT

    def one_pass(w, echo):
        clock = Clock()
        w.clock = clock
        w.on_path(studio.paths(STORY).brief)
        clock.t = 10.0
        w.tick()

    monkeypatch.setattr("reelfoundry.watch.watch", one_pass)
    cfg = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    r = CliRunner().invoke(app, ["watch", "--dry-run", *cfg])
    assert r.exit_code == 0, r.output
    assert "Not started yet: bulldog-vs-cat" in r.output
    assert "STORYBOARD_READY" in r.output
    assert studio.load(STORY).stage == Stage.STORYBOARD_READY
