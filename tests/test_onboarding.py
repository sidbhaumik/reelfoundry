"""First-run polish: plain stage names, marked required fields, storyboard as shot blocks,
honest dry-run costs."""

from reelfoundry.agents.render import shot_blocks, storyboard_markdown, with_shot_blocks
from reelfoundry.models import Shot, SpokenLine, Stage, Storyboard
from reelfoundry.review import STAGE_NAMES, StoryRow, gate_view, stage_short, stage_words

from .conftest import _button

STORY = "bulldog-vs-cat"


def _sb() -> Storyboard:
    shot = dict(setting="kitchen", camera="static medium", mood="tense", image_prompt="x",
                motion_prompt="y")  # fmt: skip
    return Storyboard(
        title="T",
        logline="L",
        total_sec=6,
        shots=[
            Shot(
                id="shot_01",
                duration_sec=3,
                characters=["Brutus"],
                action="Brutus | glares",
                lines=[SpokenLine(speaker="Brutus", text="Not on MY counter!", delivery="growl")],
                sfx=["thud"],
                **shot,
            ),  # fmt: skip
            Shot(id="shot_02", duration_sec=3, characters=[], action="Empty room", **shot),
        ],
    )


def test_every_stage_has_plain_words_and_a_short_name():
    assert set(STAGE_NAMES) == set(Stage)
    for s in Stage:
        assert "_" not in stage_words(s) and len(stage_short(s)) <= 11
    assert stage_short(None) == "Not started"
    assert stage_words(Stage.IN_REVIEW) == "reel ready for your approval (gate 3)"


def test_sidebar_labels_read_plainly():
    assert StoryRow("a", Stage.STORYBOARD_READY).label == "a · waiting at gate 1"
    assert StoryRow("a", Stage.NEEDS_INPUT).label == "a · needs your input"
    assert StoryRow("a", Stage.CLIPS_READY, dry_run=True).label == "a · clips made · dry run"
    assert StoryRow("a", Stage.FINAL).label == "a · final cut approved"


def test_stopped_heading_has_no_stage_code(studio, orch):
    orch.run(STORY, dry_run=True)
    st = studio.load(STORY)
    st.stage = Stage.SHOTS_READY
    studio.save(st)
    heading = gate_view(studio, STORY).heading
    assert heading == "Stopped after: keyframes made. Run continues from here"


def test_shot_blocks_replace_only_the_table():
    sb = _sb()
    md = storyboard_markdown(sb, questions=["Is Brutus too angry?"], note="A note.")
    out = with_shot_blocks(md, sb)
    assert "| Shot |" not in out and "|---" not in out
    assert "#### shot_01 · 3s · Brutus" in out and "#### shot_02 · 3s · no one" in out
    assert "Brutus | glares" in out  # cell escaping is gone, the text is whole
    assert "**Brutus**: “Not on MY counter!” _(growl)_" in out
    assert "_Sound:_ thud" in out and out.count("_Sound:_") == 1  # shot_02 has none
    assert "## Open questions" in out and "Is Brutus too angry?" in out and "A note." in out
    assert out.startswith("# T")


def test_markdown_without_shots_section_is_left_alone():
    assert with_shot_blocks("# Only a title", _sb()) == "# Only a title"
    assert "#### shot_01" in shot_blocks(_sb())


def test_gate_1_page_shows_shot_blocks(studio, orch):
    orch.run(STORY, dry_run=True)
    text = gate_view(studio, STORY).texts["Storyboard"]
    assert "#### shot_01" in text and "| Shot |" not in text
    on_disk = (studio.paths(STORY).storyboard / "storyboard.md").read_text()
    assert "| Shot |" in on_disk  # the file itself is unchanged


def test_gate_1_falls_back_to_the_file_if_shots_json_is_broken(studio, orch):
    orch.run(STORY, dry_run=True)
    (studio.paths(STORY).storyboard / "shots.json").write_text("{not json")
    assert "| Shot |" in gate_view(studio, STORY).texts["Storyboard"]


def test_form_marks_required_fields(page, studio):
    at = page()
    _button(at, "new_story").click().run()
    labels = {t.label for t in at.text_input} | {t.label for t in at.text_area}
    assert {"Story name *", "Title *", "Genre *", "Goal *", "Story idea *"} <= labels
    assert any("marked * are required" in c.value for c in at.caption)


def test_dry_run_final_steps_say_free(page, studio, orch):
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    at = page()
    assert any("(free in a dry run)" in c.value for c in at.caption)
    assert not any("about $0.02" in c.value for c in at.caption)
    _button(at, "approve").click().run()
    assert studio.load(STORY).stage == Stage.FINAL
    assert _button(at, "post_btn").label == "Rewrite (free in a dry run)"
