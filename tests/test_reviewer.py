"""Phase 7: gate-3 notes → smallest redo per shot, routing, confirm step, final summary."""

import json
import shutil
from datetime import timedelta

from typer.testing import CliRunner

from reelfoundry.agents import fake_agents
from reelfoundry.agents.animator import Animator
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.fake import FakeStoryDirector
from reelfoundry.agents.reviewer import Reviewer, estimate_cost, normalize, regex_plan
from reelfoundry.agents.story_director import LLMResult, StoryDirectorError
from reelfoundry.cli import app
from reelfoundry.models import CostEntry, ReviewPlan, Revision, ShotRedo, Stage, Storyboard
from reelfoundry.orchestrator import Orchestrator, summary_md
from reelfoundry.providers.video import FakeVideoProvider

from .conftest import ROOT
from .test_animator import _png

STORY = "bulldog-vs-cat"
IDS = [f"shot_{i:02d}" for i in range(1, 7)]


def _plan(*redos, edit_note="", summary="") -> ReviewPlan:
    return ReviewPlan(
        shots=[ShotRedo(shot_id=s, level=lv, note=n) for s, lv, n in redos],
        edit_note=edit_note,
        summary=summary,
    )


class StubReviewer:
    def __init__(self, plan: ReviewPlan):
        self.plan_out, self.calls = plan, 0

    def plan(self, ctx, notes):
        self.calls += 1
        return self.plan_out, "claude", []


class RecordingAgents:
    """Fake agents that remember which shots got a new keyframe / clip."""

    def __init__(self, reviewer=None):
        self.set = fake_agents()
        self.set.reviewer = reviewer
        self.keyframes: list[str] = []
        self.clips: list[str] = []
        shot_run, anim_run = self.set.shot_artist.run, self.set.animator.run

        def shots(ctx, ids):
            self.keyframes += ids
            shot_run(ctx, ids)

        def anim(ctx, ids):
            self.clips += ids
            anim_run(ctx, ids)

        self.set.shot_artist.run = shots
        self.set.animator.run = anim


def _at_gate_3(studio, config, reviewer=None):
    rec = RecordingAgents(reviewer)
    orch = Orchestrator(studio, config, rec.set)
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    assert studio.load(STORY).stage == Stage.IN_REVIEW
    rec.keyframes.clear()
    rec.clips.clear()
    return orch, rec


# ---------- plan checking ----------


def test_normalize_drops_merges_and_moves_edit_notes():
    raw = _plan(
        ("shot_09", "clip", "ghost"),
        ("shot_03", "clip", "line wrong"),
        ("shot_03", "keyframe", "cat off model"),
        ("shot_02", "edit", "trim the tail"),
        ("shot_01", "clip", "no bark"),
        edit_note="music too loud",
    )
    plan, log = normalize(raw, IDS)
    assert [(r.shot_id, r.level) for r in plan.shots] == [
        ("shot_01", "clip"),
        ("shot_03", "keyframe"),
    ]
    assert plan.shots[1].note == "line wrong cat off model"
    assert plan.edit_note == "music too loud shot_02: trim the tail"
    assert any("shot_09" in x for x in log)


def test_regex_fallback_matches_shot_numbers():
    plan = regex_plan("Shot 2 too dark, shot_05 wrong, shot 12 n/a", IDS)
    assert [(r.shot_id, r.level) for r in plan.shots] == [
        ("shot_02", "keyframe"),
        ("shot_05", "keyframe"),
    ]


def test_estimate_cost(studio, config):
    orch, _ = _at_gate_3(studio, config)
    sb = Storyboard.model_validate_json(studio.paths(STORY).shots_json.read_text())
    dur = {s.id: s.duration_sec for s in sb.shots}
    editor = 0.10
    # shot_06 has a line → 2 takes + 2 transcripts; shot_01 has none → 1 take
    clip6 = 0.07 * dur["shot_06"] * 2 + 2 * 0.002
    assert estimate_cost(_plan(("shot_06", "clip", "x")), sb, config) == round(editor + clip6, 2)
    image = 2 * 0.0504 + 0.05
    clip1 = 0.07 * dur["shot_01"]
    got = estimate_cost(_plan(("shot_01", "keyframe", "x")), sb, config)
    assert got == round(editor + image + clip1, 2)
    assert estimate_cost(_plan(), sb, config) == editor


# ---------- Claude reviewer ----------


def _ctx(studio, config):
    return StepContext(studio.paths(STORY), studio.load(STORY), config)


def test_reviewer_uses_claude_and_caches_the_plan(studio, config):
    _at_gate_3(studio, config)
    seen = []

    def llm(system, prompt, schema, model, max_turns):
        seen.append(prompt)
        data = _plan(("shot_06", "clip", "the line is cut off"), edit_note="tighter").model_dump()
        return LLMResult(data, 0.012)

    ctx = _ctx(studio, config)
    plan, source, _ = Reviewer(llm).plan(ctx, "the last line is cut off; tighter")
    assert source == "claude" and plan.shots[0].shot_id == "shot_06"
    assert "Reviewer notes on reel v1" in seen[0] and "shot_06" in seen[0]
    assert ctx.state.cost_log[-1].agent == "reviewer"

    ctx2 = _ctx(studio, config)
    plan2, _, log = Reviewer(llm).plan(ctx2, "the last line is cut off; tighter")
    assert len(seen) == 1 and plan2 == plan and "no cost" in log[0]


def test_reviewer_falls_back_to_shot_numbers(studio, config):
    _at_gate_3(studio, config)

    def fails(*a):
        raise StoryDirectorError("network")

    plan, source, log = Reviewer(fails).plan(_ctx(studio, config), "shot 4: too dark")
    assert source == "regex" and [r.shot_id for r in plan.shots] == ["shot_04"]
    assert "failed" in log[0]

    plan, source, _ = Reviewer(lambda *a: LLMResult({"shots": "x"}, 0.01)).plan(
        _ctx(studio, config), "shot 3 please"
    )
    assert source == "regex" and [r.shot_id for r in plan.shots] == ["shot_03"]


# ---------- routing ----------


def test_clip_redo_keeps_the_keyframe(studio, config):
    orch, rec = _at_gate_3(studio, config, StubReviewer(_plan(("shot_03", "clip", "no bark"))))
    st = orch.reject(STORY, "shot 3: the bark is missing")
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 2
    assert rec.keyframes == [] and rec.clips == ["shot_03"]
    rev = st.revisions[-1]
    assert rev.levels == {"shot_03": "clip"} and rev.shot_notes["shot_03"] == "no bark"
    assert rev.source == "claude"
    assert "shot_03: new clip" in (studio.paths(STORY).review / "revision_v2.md").read_text()


def test_keyframe_redo_makes_picture_and_clip(studio, config):
    plan = _plan(("shot_02", "keyframe", "cat off model"), ("shot_05", "clip", "line wrong"))
    orch, rec = _at_gate_3(studio, config, StubReviewer(plan))
    st = orch.reject(STORY, "cat off model in 2; line wrong in 5")
    assert rec.keyframes == ["shot_02"]
    assert sorted(rec.clips) == ["shot_02", "shot_05"]
    assert st.reel_version == 2 and all(v == "CLIP_DONE" for v in st.shots.values())


def test_edit_only_notes_just_re_edit(studio, config):
    orch, rec = _at_gate_3(studio, config, StubReviewer(_plan(edit_note="music too loud")))
    st = orch.reject(STORY, "music too loud")
    assert rec.keyframes == [] and rec.clips == []
    assert st.reel_version == 2 and st.revisions[-1].shots == []
    assert (studio.paths(STORY).review / "reel_v2.mp4").exists()


def test_storyboard_change_goes_back_to_gate_1(studio, config):
    plan = _plan(("shot_04", "storyboard", "Pickles should say something here"))
    orch, _ = _at_gate_3(studio, config, StubReviewer(plan))
    st = orch.reject(STORY, "give Pickles a line in shot 4")
    assert st.stage == Stage.STORYBOARD_READY
    fb = (studio.paths(STORY).storyboard / "feedback.md").read_text()
    assert "shot_04: Pickles should say something here" in fb
    st = orch.approve(STORY)  # gate 1 again → gate 2 (dry run sheets) → …
    st = orch.approve(STORY)
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 2


# ---------- the clip redo really is a new clip ----------


def test_redo_notes_change_the_clip_cache_key(studio, config):
    src = ROOT / "studio" / "characters"
    p = studio.paths(STORY)
    for name in ("brutus", "pickles"):
        (p.library / name).mkdir(parents=True)
        shutil.copy(src / name / "description.md", p.library / name / "description.md")
        (p.library / name / "sheet.png").write_bytes(_png())
    ctx = _ctx(studio, config)
    FakeStoryDirector().run(ctx)
    p.shots.mkdir(parents=True)
    for sid in IDS:
        (p.shots / f"{sid}.png").write_bytes(_png())
    provider = FakeVideoProvider()
    Animator(provider).run(ctx, ["shot_01", "shot_02"])
    assert len(provider.calls) == 2

    ctx.state.revisions.append(
        Revision(notes="x", shots=["shot_02"], version=2, shot_notes={"shot_02": "no bark"})
    )
    Animator(provider).run(ctx, ["shot_01", "shot_02"])
    assert len(provider.calls) == 3  # shot_01 cached, shot_02 new
    assert "must be addressed): no bark" in provider.calls[-1]["prompt"]


# ---------- CLI confirm ----------


def _cli(studio, *args, input=None):
    cfg = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    return CliRunner().invoke(app, [*args, *cfg], input=input)


def test_cli_decline_changes_nothing(studio, config):
    _at_gate_3(studio, config)
    before = studio.paths(STORY).state_file.read_text()
    r = _cli(studio, "reject", STORY, "--notes", "shot 2: too dark", input="n\n")
    assert r.exit_code == 0, r.output
    assert "shot_02: new keyframe" in r.output and "Estimated cost" in r.output
    assert "Nothing changed" in r.output
    assert studio.paths(STORY).state_file.read_text() == before

    r = _cli(studio, "reject", STORY, "--notes", "shot 2: too dark", "--yes")
    assert r.exit_code == 0, r.output
    assert "IN_REVIEW" in r.output and studio.load(STORY).reel_version == 2


# ---------- final summary ----------


def test_approve_writes_a_full_summary(studio, config):
    orch, _ = _at_gate_3(studio, config, StubReviewer(_plan(("shot_03", "clip", "no bark"))))
    orch.reject(STORY, "shot 3: no bark")
    st = orch.approve(STORY)
    final = studio.paths(STORY).final
    assert st.stage == Stage.FINAL
    assert (final / f"{STORY}.mp4").read_bytes().startswith(b"FAKE REEL v2")
    assert json.loads((final / "edl.json").read_text())["version"] == 2
    text = (final / "summary.md").read_text()
    assert "Approved version: v2 (1 revision)" in text
    assert "- v2: shot_03 clip" in text and "Notes: shot 3: no bark" in text
    assert "Time from first run to approval:" in text


def test_summary_splits_cost_by_version_and_agent(studio):
    st = studio.load(STORY)
    t0 = st.updated_at - timedelta(hours=3)
    st.history = [f"{t0.isoformat(timespec='seconds')} started"]
    st.cost_log = [
        CostEntry(at=t0, agent="animator", item="a", usd=2.0),
        CostEntry(at=t0 + timedelta(hours=1), agent="editor", item="e", usd=0.5),
        CostEntry(at=t0 + timedelta(hours=2, minutes=1), agent="animator", item="b", usd=0.56),
    ]
    st.cost_usd = 3.06
    st.reel_version = 2
    st.revisions = [
        Revision(at=t0 + timedelta(hours=2), notes="n", shots=["shot_06"], version=2,
                 levels={"shot_06": "clip"})
    ]  # fmt: skip
    text = summary_md(st)
    assert "- v1: first cut, $2.50" in text
    assert "- v2: shot_06 clip, $0.56" in text
    assert "- animator: $2.56" in text and "- editor: $0.50" in text
    assert "Time from first run to approval: 3h" in text


# ---------- reopen ----------


def test_reopen_sends_a_final_story_back_to_gate_3(studio, config):
    orch, _ = _at_gate_3(studio, config, StubReviewer(_plan(("shot_03", "clip", "no bark"))))
    orch.approve(STORY)
    r = _cli(studio, "reopen", STORY)
    assert r.exit_code == 0, r.output
    st = studio.load(STORY)
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 1
    assert "gate3_final_cut" not in st.approvals

    st = orch.reject(STORY, "shot 3: no bark")
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 2
    st = orch.approve(STORY)
    assert st.stage == Stage.FINAL and "gate3_final_cut" in st.approvals


def test_reopen_refuses_a_story_that_is_not_final(studio, config):
    _at_gate_3(studio, config)
    r = _cli(studio, "reopen", STORY)
    assert r.exit_code != 0 and "not FINAL" in r.output
