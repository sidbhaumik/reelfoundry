"""Phase 9: write_brief and the review page's brief form."""

import pytest

from reelfoundry.brief import parse_brief, write_brief
from reelfoundry.models import Brief, CharacterRef, Stage
from reelfoundry.review import (
    BriefForm,
    CharacterRow,
    character_md,
    check_form,
    form_from_brief,
    library_characters,
    save_brief,
)

from .conftest import SAMPLE_BRIEF, _button

STORY = "bulldog-vs-cat"


def _form(**kw) -> BriefForm:
    base = dict(
        title="Dog meets snow",
        characters=[CharacterRow("Biscuit", "lead", "small corgi, blue scarf", "high, giggly")],
        length_sec=20,
        genre="comedy",
        goal="make people smile",
        story="Biscuit sees snow for the first time and tries to catch every flake.",
    )
    base.update(kw)
    return BriefForm(**base)


# ---------- write_brief ----------


def test_sample_brief_round_trips(tmp_path):
    brief, problems = parse_brief(SAMPLE_BRIEF)
    assert not problems
    out = tmp_path / "brief.md"
    out.write_text(write_brief(brief))
    assert parse_brief(out) == (brief, [])


def test_round_trip_keeps_empty_roles_and_lists(tmp_path):
    brief = Brief(
        title="T",
        characters=[CharacterRef(name="Mo", look="tall — grey coat"), CharacterRef(name="Lu")],
        length_sec=30,
        genre="g",
        goal="x",
        story="s\nsecond line",
        dialogue="narrator, English",
    )
    out = tmp_path / "brief.md"
    out.write_text(write_brief(brief))
    back, problems = parse_brief(out)
    assert not problems
    assert back.characters[0].role == "" and back.characters[0].look == "tall grey coat"
    assert back.characters[1] == CharacterRef(name="Lu")
    assert back.story == "s\nsecond line" and back.must_have == [] and back.avoid == []


# ---------- checking and saving ----------


def test_check_form_lists_what_is_missing(studio):
    brief, problems = check_form(studio, BriefForm())
    assert brief is None
    assert problems == [
        "Title is required",
        "Genre is required",
        "Goal is required",
        "Story idea is required",
        "Add at least one character",
    ]


def test_new_characters_need_a_look_library_ones_do_not(studio):
    _, problems = check_form(studio, _form(characters=[CharacterRow("Biscuit")]))
    assert problems == ["Biscuit is not in the library yet: describe their look"]
    lib = studio.root / "characters" / "brutus"
    lib.mkdir(parents=True)
    (lib / "description.md").write_text("# Brutus\n")
    brief, problems = check_form(studio, _form(characters=[CharacterRow("Brutus", "lead")]))
    assert not problems and brief.characters == [CharacterRef(name="Brutus", role="lead")]


def test_save_writes_brief_and_new_character_description(studio):
    form = _form(must_have="- a snow angel\n\nzoomies", avoid="")
    assert save_brief(studio, "dog-meets-snow", form, new=True) == []
    brief, problems = parse_brief(studio.paths("dog-meets-snow").brief)
    assert not problems and brief.must_have == ["a snow angel", "zoomies"]
    desc = studio.root / "characters" / "biscuit" / "description.md"
    assert "## Look" in desc.read_text() and "small corgi, blue scarf" in desc.read_text()
    assert "high, giggly" in desc.read_text()
    assert library_characters(studio) == ["Biscuit"]


def test_save_never_overwrites_a_library_character(studio):
    lib = studio.root / "characters" / "biscuit"
    lib.mkdir(parents=True)
    (lib / "description.md").write_text("# Biscuit\nhand written\n")
    assert save_brief(studio, "dog-meets-snow", _form(), new=True) == []
    assert (lib / "description.md").read_text() == "# Biscuit\nhand written\n"


def test_story_names_are_checked(studio):
    assert "lowercase" in save_brief(studio, "Dog Meets Snow", _form(), new=True)[0]
    assert save_brief(studio, STORY, _form(), new=True) == [
        f"A story called {STORY} already exists"
    ]


def test_a_brief_past_gate_1_cannot_be_edited(studio, orch):
    orch.run(STORY, dry_run=True)
    assert "past the brief" in save_brief(studio, STORY, _form(), new=False)[0]


def test_form_from_brief_fills_every_field(studio):
    form = form_from_brief(studio, STORY)
    assert form.title == "The Great Kitchen Chase" and form.length_sec == 24
    assert [c.name for c in form.characters] == ["Brutus", "Pickles"]
    assert form.genre and form.goal and form.story


def test_character_md_is_read_back_by_the_story_director(tmp_path):
    from reelfoundry.agents.story_director import load_character

    d = tmp_path / "biscuit"
    d.mkdir()
    (d / "description.md").write_text(character_md(CharacterRow("Biscuit", "lead", "corgi", "")))
    info = load_character(tmp_path, "Biscuit")
    assert info.found and info.look == "corgi" and info.voice == ""


# ---------- the page ----------


def _fill(at, values: dict) -> None:
    for key, value in values.items():
        widget = next(w for w in [*at.text_input, *at.text_area] if w.key == key)
        widget.input(value)


def test_page_new_story_form_saves_and_runs(page, studio):
    at = page()
    _button(at, "new_story").click().run()
    assert at.title[0].value == "New story"
    _fill(
        at,
        {
            "f_name": "dog-meets-snow",
            "f_title": "Dog meets snow",
            "f_c0_name": "Biscuit",
            "f_c0_look": "small corgi, blue scarf",
            "f_genre": "comedy",
            "f_goal": "make people smile",
            "f_story": "Biscuit tries to catch every snowflake.",
        },
    )
    _button(at, "f_run").click().run()  # the dry-run box is ticked by default
    assert not at.exception
    st = studio.load("dog-meets-snow")
    assert st.stage == Stage.STORYBOARD_READY and st.dry_run
    assert (studio.root / "characters" / "biscuit" / "description.md").exists()
    assert at.title[0].value == "dog-meets-snow"  # the new story is selected


def test_page_form_shows_problems_and_writes_nothing(page, studio):
    at = page()
    _button(at, "new_story").click().run()
    _fill(at, {"f_name": "half-done", "f_title": "Only a title"})
    _button(at, "f_save").click().run()
    assert any("Genre is required" in e.value for e in at.error)
    assert not studio.paths("half-done").brief.exists()


def test_page_edits_an_unstarted_brief(page, studio):
    at = page()
    _fill(at, {"e_title": "A new title"})
    _button(at, "e_save").click().run()
    assert not at.exception
    brief, _ = parse_brief(studio.paths(STORY).brief)
    assert brief.title == "A new title"
    assert studio.load(STORY).stage == Stage.DRAFT  # Save never runs anything


@pytest.mark.parametrize("bad", ["", "   "])
def test_blank_characters_are_ignored(studio, bad):
    form = _form(characters=[CharacterRow(bad), CharacterRow("Biscuit", look="corgi")])
    brief, problems = check_form(studio, form)
    assert not problems and [c.name for c in brief.characters] == ["Biscuit"]


def test_picking_a_story_closes_the_new_story_form(page, studio):
    assert save_brief(studio, "dog-meets-snow", _form(), new=True) == []
    at = page()
    _button(at, "new_story").click().run()
    assert at.title[0].value == "New story"
    radio = at.sidebar.radio(key="story")
    other = next(o for o in radio.options if o != radio.value)
    radio.set_value(other).run()
    assert at.title[0].value == other.split(" · ")[0]
