"""Reference photos uploaded in the web app's brief form (characters/<slug>/refs/)."""

import io

import pytest
from PIL import Image

from reelfoundry.agents.art_director import reference_photos
from reelfoundry.review import (
    BriefForm,
    CharacterRow,
    Upload,
    clean_photo,
    gate_view,
    save_brief,
    saved_refs,
)

from .conftest import _button

STORY = "bulldog-vs-cat"
GPS_IFD = 0x8825
ORIENTATION = 0x0112


def _form(*rows: CharacterRow) -> BriefForm:
    return BriefForm(
        title="Dog meets snow",
        characters=list(rows) or [CharacterRow("Biscuit", "lead", "small corgi, blue scarf")],
        length_sec=20,
        genre="comedy",
        goal="make people smile",
        story="Biscuit sees snow for the first time and tries to catch every flake.",
    )


def _photo(size=(40, 20), fmt="JPEG", gps=False, orientation=None, mode="RGB") -> bytes:
    im = Image.new(mode, size, (200, 120, 40, 255)[: len(mode)])
    exif = Image.Exif()
    if gps:
        exif[GPS_IFD] = {1: "N", 2: (51.0, 30.0, 0.0), 3: "W", 4: (0.0, 7.0, 0.0)}
        exif[0x010F] = "PhoneMaker"  # camera make
    if orientation:
        exif[ORIENTATION] = orientation
    buf = io.BytesIO()
    im.save(buf, fmt, **({"exif": exif.tobytes()} if gps or orientation else {}))
    return buf.getvalue()


def _up(name="biscuit.jpg", **kw) -> Upload:
    return Upload(name, _photo(**kw))


def _refs(studio, name="biscuit"):
    return studio.root / "characters" / name / "refs"


# ---------- cleaning ----------


def test_location_and_camera_details_are_removed(studio):
    raw = _photo(gps=True)
    assert GPS_IFD in Image.open(io.BytesIO(raw)).getexif()  # the fixture really has GPS
    assert save_brief(studio, "dog-meets-snow", _form(), True, {0: [Upload("a.jpg", raw)]}) == []
    saved = Image.open(_refs(studio) / "ref_01.png")
    assert saved.format == "PNG" and not saved.getexif() and "exif" not in saved.info


def test_photos_are_turned_upright_and_scaled_down():
    assert clean_photo(_photo(size=(40, 20), orientation=6)).size == (20, 40)  # rotated 90°
    assert clean_photo(_photo(size=(3000, 1000))).size == (2048, 683)
    assert clean_photo(_photo(size=(300, 200))).size == (300, 200)  # never scaled up


def test_transparency_is_kept():
    assert clean_photo(_photo(fmt="PNG", mode="RGBA")).mode == "RGBA"
    assert clean_photo(_photo(fmt="PNG")).mode == "RGB"


# ---------- saving ----------


def test_photos_land_where_the_art_director_reads_them(studio):
    ups = [_up("one.jpg"), _up("two.webp", fmt="WEBP"), _up("three.PNG", fmt="PNG")]
    assert save_brief(studio, "dog-meets-snow", _form(), True, {0: ups}) == []
    names = ["ref_01.png", "ref_02.png", "ref_03.png"]
    assert [p.name for p in saved_refs(studio, "Biscuit")] == names
    library = studio.root / "characters"
    assert [p.name for p in reference_photos(library, "biscuit", 4)] == names
    assert (library / "biscuit" / "description.md").exists()


def test_existing_photos_are_never_overwritten_and_count_toward_the_limit(studio):
    d = _refs(studio)
    d.mkdir(parents=True)
    (d / "ref_01.png").write_bytes(_photo(fmt="PNG"))
    before = (d / "ref_01.png").read_bytes()
    assert save_brief(studio, "dog-meets-snow", _form(), True, {0: [_up()]}) == []
    assert (d / "ref_01.png").read_bytes() == before
    assert [p.name for p in saved_refs(studio, "Biscuit")] == ["ref_01.png", "ref_02.png"]
    problems = save_brief(studio, "dog-meets-snow-2", _form(), True, {0: [_up()] * 3})
    assert problems == ["Biscuit: at most 4 reference photos (2 already saved)"]


def test_too_many_photos_writes_nothing(studio):
    problems = save_brief(studio, "dog-meets-snow", _form(), True, {0: [_up()] * 5})
    assert problems == ["Biscuit: at most 4 reference photos"]
    assert not studio.paths("dog-meets-snow").brief.exists() and not _refs(studio).exists()


def test_bad_files_are_named_in_plain_words(studio, monkeypatch):
    monkeypatch.setattr("reelfoundry.review.REF_MAX_BYTES", 2000)
    ups = [
        Upload("clip.gif", b"GIF89a"),
        Upload("broken.png", b"\x89PNG not really"),
        Upload("huge.png", b"\x00" * 3000),  # the size check comes before decoding
        _up("fine.jpg"),
    ]
    problems = save_brief(studio, "dog-meets-snow", _form(), True, {0: ups})
    assert problems == [
        "clip.gif: use a PNG, JPG or WebP picture",
        "broken.png: not a picture that can be read",
        "huge.png: larger than 10 MB",
    ]
    assert not _refs(studio).exists()


def test_photos_need_a_name_and_a_character_without_a_sheet(studio):
    lib = studio.root / "characters" / "brutus"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "description.md").write_text("# Brutus\n")
    (lib / "sheet.png").write_bytes(_photo(fmt="PNG"))
    form = _form(CharacterRow("Brutus", "lead"), CharacterRow(""))
    problems = save_brief(studio, "dog-meets-snow", form, True, {0: [_up()], 1: [_up()]})
    assert problems == [
        "Brutus already has an approved character sheet, so photos here would not change it: "
        "remove them, and add them on the Characters page to redraw it",
        "Photos in character row 2 need a character name",
    ]


def test_problems_in_the_brief_and_photos_are_shown_together(studio):
    form = _form()
    form.genre = ""
    problems = save_brief(studio, "dog-meets-snow", form, True, {0: [Upload("x.gif", b"")]})
    assert problems == ["Genre is required", "x.gif: use a PNG, JPG or WebP picture"]


def test_empty_uploads_change_nothing(studio):
    assert save_brief(studio, "dog-meets-snow", _form(), True, {0: [], 1: []}) == []
    assert not _refs(studio).exists()


# ---------- gate 2 and the page ----------


def test_gate_2_pairs_each_sheet_with_its_photos(studio, orch):
    d = _refs(studio, "brutus")
    d.mkdir(parents=True)
    (d / "ref_01.png").write_bytes(_photo(fmt="PNG"))
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    v = gate_view(studio, STORY)
    assert v.kind == "characters"
    assert v.refs == {"brutus.png": [d / "ref_01.png"], "pickles.png": []}


def test_page_shows_the_photo_section_and_saved_photos(page, studio):
    d = _refs(studio, "brutus")
    d.mkdir(parents=True)
    (d / "ref_01.png").write_bytes(_photo(fmt="PNG"))
    at = page()  # the unstarted sample: its brief is open for editing
    assert not at.exception
    labels = [e.label for e in at.expander]
    assert "Optional: reference photos of new characters" in labels
    assert any("Character 1: Brutus: saved photos" in c.value for c in at.caption)


def test_page_new_story_form_has_an_upload_box_per_row(page):
    at = page()
    _button(at, "new_story").click().run()
    assert not at.exception
    assert any("Up to 4 photos" in c.value for c in at.caption)


@pytest.mark.parametrize("with_refs", [True, False])
def test_page_gate_2_shows_photos_beside_the_sheet(page, studio, orch, with_refs):
    if with_refs:
        d = _refs(studio, "brutus")
        d.mkdir(parents=True)
        (d / "ref_01.png").write_bytes(_photo(fmt="PNG"))
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    at = page()
    assert not at.exception
    shown = any("Drawn from your reference photos" in c.value for c in at.caption)
    assert shown is with_refs
