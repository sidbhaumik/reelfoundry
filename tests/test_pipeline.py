import pytest

from reelfoundry.models import Stage
from reelfoundry.orchestrator import PipelineError

STORY = "bulldog-vs-cat"


def test_full_dry_run_with_all_gates(orch, studio):
    p = studio.paths(STORY)

    st = orch.run(STORY, dry_run=True)
    assert st.stage == Stage.STORYBOARD_READY
    assert (p.storyboard / "storyboard.md").exists() and p.shots_json.exists()
    assert list(st.shots) == [f"shot_{i:02d}" for i in range(1, 7)]  # slapstick → 6 × 4s

    # gate blocks: running again does nothing
    assert orch.run(STORY).stage == Stage.STORYBOARD_READY
    assert not p.shots.exists()

    st = orch.approve(STORY)  # gate 1 → new character sheets needed
    assert st.stage == Stage.CHARACTERS_READY
    assert {f.name for f in p.characters.glob("*.png")} == {"brutus.png", "pickles.png"}

    st = orch.approve(STORY)  # gate 2 → straight through to review
    assert st.stage == Stage.IN_REVIEW
    assert not (p.library / "brutus" / "sheet.png").exists()  # dry run: no library promotion
    assert all(v == "CLIP_DONE" for v in st.shots.values())
    assert (p.review / "reel_v1.mp4").exists()

    st = orch.approve(STORY)  # gate 3
    assert st.stage == Stage.FINAL
    assert (p.final / f"{STORY}.mp4").exists()
    assert (p.final / "summary.md").exists()
    assert set(st.approvals) == {"gate1_storyboard", "gate2_characters", "gate3_final_cut"}


def test_reject_final_cut_redoes_only_named_shots(orch, studio):
    p = studio.paths(STORY)
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    before = {f.name: f.stat().st_mtime_ns for f in p.shots.glob("shot_*.png")}

    st = orch.reject(STORY, "shot 2: Pickles looks too realistic")
    assert st.stage == Stage.IN_REVIEW
    assert st.reel_version == 2
    assert st.revisions[-1].shots == ["shot_02"]
    after = {f.name: f.stat().st_mtime_ns for f in p.shots.glob("shot_*.png")}
    assert after["shot_02.png"] != before["shot_02.png"]
    assert after["shot_01.png"] == before["shot_01.png"]
    assert (p.review / "reel_v2.mp4").exists()


def test_reject_without_shot_numbers_only_re_edits(orch):
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    st = orch.reject(STORY, "music too loud")
    assert st.reel_version == 2 and st.revisions[-1].shots == []


def test_real_run_promotes_approved_sheets(orch, studio):
    p = studio.paths(STORY)
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    st = studio.load(STORY)
    st.dry_run = False  # simulate a real run reaching gate 2
    studio.save(st)
    orch.approve(STORY)
    assert (p.library / "brutus" / "sheet.png").exists()


def test_library_characters_skip_gate_2(orch, studio):
    p = studio.paths(STORY)
    for name in ("brutus", "pickles"):
        (p.library / name).mkdir(parents=True)
        (p.library / name / "sheet.png").write_bytes(b"png")
    orch.run(STORY, dry_run=True)
    st = orch.approve(STORY)
    assert st.stage == Stage.IN_REVIEW
    assert "gate2_characters" in st.approvals


def test_incomplete_brief_needs_input(orch, studio):
    p = studio.paths(STORY)
    p.brief.write_text("## Title *\nOnly a title\n")
    st = orch.run(STORY, dry_run=True)
    assert st.stage == Stage.NEEDS_INPUT
    assert "genre" in (p.draft / "questions.md").read_text()


def test_approve_when_not_at_gate_fails(orch):
    with pytest.raises(PipelineError):
        orch.approve(STORY)


def test_dry_run_never_hijacks_a_real_run(orch, studio):
    st = studio.load(STORY)
    st.stage, st.dry_run, st.cost_usd = Stage.STORYBOARD_APPROVED, False, 0.12
    studio.save(st)
    with pytest.raises(PipelineError, match="real run"):
        orch.run(STORY, dry_run=True)
    after = studio.load(STORY)
    assert after.dry_run is False and after.stage == Stage.STORYBOARD_APPROVED
    assert not studio.paths(STORY).characters.exists()  # no placeholders written
