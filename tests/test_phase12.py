"""Phase 12: the character library (redraw, keep, discard, undo) and story archiving."""

import io
import shutil

import pytest
from PIL import Image
from typer.testing import CliRunner

from reelfoundry import library
from reelfoundry.archive import ArchiveError, archive, archived, restore
from reelfoundry.budget import BudgetExceeded
from reelfoundry.cli import app
from reelfoundry.library import LibraryError
from reelfoundry.models import Stage
from reelfoundry.providers.gemini_image import FakeImageProvider
from reelfoundry.review import Upload, story_rows

from .conftest import ROOT, _button

STORY = "bulldog-vs-cat"


def _png(colour=(200, 50, 50)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 18), colour).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def lib(studio):
    """Brutus and Pickles in the library, each with an approved sheet."""
    src, dst = ROOT / "studio" / "characters", studio.root / "characters"
    for name in ("brutus", "pickles"):
        (dst / name).mkdir(parents=True)
        shutil.copy(src / name / "description.md", dst / name / "description.md")
        (dst / name / "sheet.png").write_bytes(_png())
    shutil.copy(src / "style_guide.md", dst / "style_guide.md")
    return dst


# ---------- cards ----------


def test_cards_show_sheet_look_and_the_stories_using_them(studio, lib, orch):
    orch.run(STORY, dry_run=True)
    brutus = library.card(studio, "Brutus")
    assert brutus.name == "Brutus" and brutus.sheet == lib / "brutus" / "sheet.png"
    assert brutus.look and brutus.new is None and brutus.previous is None
    assert brutus.stories == [(STORY, Stage.STORYBOARD_READY)]
    assert [c.slug for c in library.cards(studio)] == ["brutus", "pickles"]


def test_unknown_character(studio, lib):
    with pytest.raises(LibraryError, match="No character called Rex"):
        library.card(studio, "Rex")


# ---------- redraw ----------


def test_redraw_uses_the_sheet_photos_notes_and_logs_the_cost(studio, lib, config):
    (lib / "brutus" / "refs").mkdir()
    (lib / "brutus" / "refs" / "ref_01.png").write_bytes(_png((1, 2, 3)))
    fake = FakeImageProvider()
    out = library.redraw(studio, config, "Brutus", "red collar", provider=fake)
    assert out == lib / "brutus" / "sheet_new.png" and out.exists()
    call = fake.calls[0]
    assert call["refs"] == [lib / "brutus" / "sheet.png", lib / "brutus" / "refs" / "ref_01.png"]
    assert "red collar" in call["prompt"] and "previous version" in call["prompt"]
    assert (lib / "brutus" / "sheet.png").read_bytes() == _png()  # unchanged until kept
    ledger = library.ledger(studio)
    assert ledger.cost_usd == pytest.approx(library.redraw_cost(config))
    assert ledger.cost_log[0].item.startswith("redraw Brutus")


def test_the_same_redraw_is_never_paid_twice(studio, lib, config):
    library.redraw(studio, config, "Brutus", "red collar", provider=FakeImageProvider())
    library.discard(studio, "Brutus")
    fake = FakeImageProvider()
    library.redraw(studio, config, "Brutus", "red collar", provider=fake)
    assert fake.calls == [] and library.ledger(studio).cost_usd == pytest.approx(0.0504)


def test_budget_guard_runs_before_the_call(studio, lib, config):
    state = library.ledger(studio)
    state.cost_usd = config.budget.budget_usd
    studio.save(state)
    fake = FakeImageProvider()
    with pytest.raises(BudgetExceeded):
        library.redraw(studio, config, "Brutus", "red collar", provider=fake)
    assert fake.calls == []


def test_a_dry_run_redraw_is_free_and_never_cached(studio, lib, config):
    library.redraw(studio, config, "Brutus", "red collar", dry_run=True)
    assert (lib / "brutus" / "sheet_new.png").exists()
    assert library.ledger(studio).cost_usd == 0
    assert not (studio.root / "_cache" / "images").exists()  # a real redraw still pays


@pytest.mark.parametrize(
    ("setup", "notes", "message"),
    [
        (lambda lib: (lib / "brutus" / "sheet.png").unlink(), "x", "no approved sheet yet"),
        (lambda lib: None, "  ", "Say what should change"),
    ],
)
def test_redraw_refusals(studio, lib, config, setup, notes, message):
    setup(lib)
    with pytest.raises(LibraryError, match=message):
        library.redraw(studio, config, "Brutus", notes, provider=FakeImageProvider())


# ---------- keep, discard, undo ----------


def test_keep_then_undo_twice(studio, lib, config):
    library.redraw(studio, config, "Brutus", "red collar", provider=FakeImageProvider())
    new = (lib / "brutus" / "sheet_new.png").read_bytes()
    library.keep(studio, "Brutus")
    d = lib / "brutus"
    assert (d / "sheet.png").read_bytes() == new and (d / "sheet_prev.png").read_bytes() == _png()
    assert not (d / "sheet_new.png").exists()
    library.undo(studio, "Brutus")
    assert (d / "sheet.png").read_bytes() == _png()
    library.undo(studio, "Brutus")  # undo again: the kept redraw is back
    assert (d / "sheet.png").read_bytes() == new


def test_discard_leaves_the_sheet(studio, lib, config):
    library.redraw(studio, config, "Brutus", "red collar", provider=FakeImageProvider())
    library.discard(studio, "Brutus")
    assert (lib / "brutus" / "sheet.png").read_bytes() == _png()
    assert not (lib / "brutus" / "sheet_new.png").exists()
    with pytest.raises(LibraryError, match="No redraw"):
        library.keep(studio, "Brutus")
    with pytest.raises(LibraryError, match="No earlier sheet"):
        library.undo(studio, "Brutus")


def test_what_a_new_sheet_means_for_each_story(studio, lib, orch):
    orch.run(STORY, dry_run=True)
    assert "bulldog-vs-cat" not in library.after_change(library.card(studio, "Brutus"))
    orch.approve(STORY)
    orch.approve(STORY)  # keyframes and clips made
    msg = library.after_change(library.card(studio, "Brutus"))
    assert "bulldog-vs-cat already have pictures of Brutus" in msg and "gate-3 redo" in msg


# ---------- look and photos ----------


def test_set_look_replaces_only_the_look(studio, lib):
    before = (lib / "brutus" / "description.md").read_text()
    library.set_look(studio, "Brutus", "A white bulldog   with a red collar.")
    after = (lib / "brutus" / "description.md").read_text()
    assert library.card(studio, "Brutus").look == "A white bulldog with a red collar."
    assert "## Voice" in after and after.count("## Look") == 1
    assert after.splitlines()[0] == before.splitlines()[0]
    with pytest.raises(LibraryError):
        library.set_look(studio, "Brutus", " ")


def test_photos_for_an_approved_character(studio, lib):
    assert library.add_photos(studio, "Brutus", [Upload("a.png", _png())]) == []
    assert [p.name for p in library.card(studio, "Brutus").refs] == ["ref_01.png"]
    many = [Upload(f"{i}.png", _png()) for i in range(4)]
    assert library.add_photos(studio, "Brutus", many) == [
        "Brutus: at most 4 reference photos (1 already saved)"
    ]
    assert library.add_photos(studio, "Brutus", [Upload("a.gif", b"GIF")]) == [
        "a.gif: use a PNG, JPG or WebP picture"
    ]


def test_the_library_cost_record_is_not_a_story(studio, lib, config, orch):
    orch.run(STORY, dry_run=True)
    library.redraw(studio, config, "Brutus", "red collar", provider=FakeImageProvider())
    assert [st.story for st in studio.all_states()] == [STORY]
    assert [r.name for r in story_rows(studio)] == [STORY]


# ---------- archive ----------


def test_archive_and_restore_round_trip(studio, lib, orch):
    orch.run(STORY, dry_run=True)
    before = sorted(str(p.relative_to(studio.root)) for p in studio.root.rglob("*"))
    moved = archive(studio, STORY)
    assert "_state/bulldog-vs-cat.json" in moved and archived(studio) == [STORY]
    assert story_rows(studio) == [] and (lib / "brutus" / "sheet.png").exists()
    restore(studio, STORY)
    after = sorted(str(p.relative_to(studio.root)) for p in studio.root.rglob("*"))
    assert after == before and archived(studio) == []
    assert studio.load(STORY).stage == Stage.STORYBOARD_READY


def test_archive_refusals(studio, orch):
    orch.run(STORY, dry_run=True)
    with pytest.raises(ArchiveError, match="No story called nope"):
        archive(studio, "nope")
    with pytest.raises(ArchiveError, match="Not a story name"):
        archive(studio, "_library")
    archive(studio, STORY)
    new = studio.paths(STORY).brief  # a new story reuses the name
    new.parent.mkdir(parents=True)
    new.write_text("# brief\n")
    with pytest.raises(ArchiveError, match="exists again"):
        restore(studio, STORY)
    with pytest.raises(ArchiveError, match="already archived"):
        archive(studio, STORY)


# ---------- CLI ----------


def test_cli_redraw_keep_and_archive(studio, lib):
    cli = CliRunner()
    s = ["--studio", str(studio.root)]
    r = cli.invoke(app, ["redraw", "brutus", "--notes", "red collar", "--dry-run", *s])
    assert r.exit_code == 0 and "reel keep brutus" in r.output
    r = cli.invoke(app, ["characters", *s])
    assert "Brutus: sheet ✓" in r.output and "redraw waiting" in r.output
    r = cli.invoke(app, ["keep", "brutus", *s])
    assert r.exit_code == 0 and "the redraw is now the sheet" in r.output
    r = cli.invoke(app, ["redraw", "brutus", "--notes", "x", *s], input="n\n")
    assert "about $0.05" in r.output and "Nothing changed." in r.output
    r = cli.invoke(app, ["archive", STORY, *s])
    assert r.exit_code == 0 and "reel restore bulldog-vs-cat" in r.output
    assert "1 archived" in cli.invoke(app, ["status", *s]).output
    assert cli.invoke(app, ["restore", STORY, *s]).exit_code == 0


# ---------- web app ----------


def test_characters_page(page, studio, lib, config):
    library.redraw(studio, config, "Brutus", "red collar", provider=FakeImageProvider())
    at = page()
    _button(at, "characters").click().run()
    assert not at.exception and at.title[0].value == "Characters"
    assert {h.value for h in at.subheader} == {"Brutus", "Pickles"}
    assert _button(at, "redraw_brutus").disabled  # a redraw is already waiting
    _button(at, "keep_brutus").click().run()
    assert "Brutus: kept the redraw." in at.success[0].value
    assert (lib / "brutus" / "sheet_prev.png").exists()
    _button(at, "char_back").click().run()
    assert at.title[0].value != "Characters"


def test_archive_needs_the_confirm_box(page, orch):
    orch.run(STORY, dry_run=True)
    at = page()
    assert _button(at, "archive").disabled
    at.checkbox(key="archive_sure").check().run()
    _button(at, "archive").click().run()
    assert not at.exception and archived(orch.studio) == [STORY]
    _button(at, f"restore_{STORY}").click().run()
    assert archived(orch.studio) == [] and "restored" in at.success[0].value
