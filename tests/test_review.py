"""Phase 8: review page data (plain functions) and the Streamlit page itself."""

from pathlib import Path

import pytest

from reelfoundry.models import Stage
from reelfoundry.review import gate_view, story_rows

from .conftest import ROOT

STORY = "bulldog-vs-cat"
PAGE = ROOT / "src" / "reelfoundry" / "review_app.py"


def test_views_follow_the_gates(orch, studio):
    v = gate_view(studio, STORY)
    assert v.kind == "not_started" and "Brief" in v.texts
    assert [r.label for r in story_rows(studio)] == [f"{STORY} · not started"]

    orch.run(STORY, dry_run=True)
    v = gate_view(studio, STORY)
    assert v.kind == "storyboard" and "Storyboard" in v.texts
    assert story_rows(studio)[0].waiting

    orch.approve(STORY)
    v = gate_view(studio, STORY)
    assert v.kind == "characters" and {p.name for p in v.images} == {"brutus.png", "pickles.png"}

    orch.approve(STORY)
    v = gate_view(studio, STORY)
    assert v.kind == "reel" and v.video and v.video.name == "reel_v1.mp4"

    orch.approve(STORY)
    v = gate_view(studio, STORY)
    assert v.kind == "final" and "Summary" in v.texts and v.video.name == f"{STORY}.mp4"


def test_stopped_mid_run_offers_run(studio, orch):
    orch.run(STORY, dry_run=True)
    st = studio.load(STORY)
    st.stage = Stage.SHOTS_READY  # e.g. a 429 stopped the Animator
    studio.save(st)
    assert gate_view(studio, STORY).kind == "stopped"


# ---------- the page (Streamlit AppTest, no browser) ----------


@pytest.fixture
def page(studio, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("REEL_STUDIO", str(studio.root))
    monkeypatch.setenv("REEL_CONFIG", str(ROOT / "config" / "pipeline.yaml"))
    monkeypatch.setattr("sys.argv", ["review_app.py"])

    def load():
        at = AppTest.from_file(str(PAGE), default_timeout=30)
        return at.run()

    return load


def _button(at, key):
    return next(b for b in at.button if b.key == key)


def test_page_runs_approves_and_reopens(page, studio):
    at = page()
    assert not at.exception
    assert at.title[0].value == STORY
    at.checkbox(key="dry").check()
    _button(at, "run").click()
    at.run()
    assert studio.load(STORY).stage == Stage.STORYBOARD_READY
    assert any("STORYBOARD_READY" in s.value for s in at.success)

    _button(at, "approve").click().run()  # gate 1 → gate 2
    _button(at, "approve").click().run()  # gate 2 → gate 3
    assert studio.load(STORY).stage == Stage.IN_REVIEW
    assert at.subheader[0].value == "Gate 3: reel v1"

    _button(at, "approve").click().run()  # the user's click is the approval
    assert studio.load(STORY).stage == Stage.FINAL
    _button(at, "reopen").click().run()
    assert studio.load(STORY).stage == Stage.IN_REVIEW


def test_page_shows_the_plan_before_any_redo(page, studio, orch):
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    at = page()
    at.text_area(key="notes").input("shot 2: too dark").run()  # typing enables the button
    _button(at, "plan_btn").click().run()
    assert any("shot_02: new keyframe" in m.value for m in at.markdown)
    assert any("up to $0.00" in m.value for m in at.markdown)  # dry run: free
    assert studio.load(STORY).reel_version == 1  # nothing redone yet

    _button(at, "confirm").click().run()
    st = studio.load(STORY)
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 2
    assert Path(studio.paths(STORY).review / "revision_v2.md").exists()
