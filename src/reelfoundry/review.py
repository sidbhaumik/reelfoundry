"""What the web app shows for a story: plain data, no Streamlit (so it is testable).

The page itself is `review_app.py`; its buttons call the same Orchestrator methods as the
CLI (`run`, `approve`, `plan_rejection` + `reject`, `reopen`), so every gate rule holds:
nothing is approved unless the user clicks Approve.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps
from pydantic import ValidationError

from reelfoundry.agents.render import with_shot_blocks
from reelfoundry.brief import brief_fields, write_brief
from reelfoundry.models import GATES, Brief, CharacterRef, Stage, Storyboard
from reelfoundry.studio import Studio

WAITING = set(GATES) | {Stage.NEEDS_INPUT}

# What the page calls each stage: (short, for the Stage box; plain words, for everything else).
# The CLI and state.json keep the Stage codes.
STAGE_NAMES: dict[Stage, tuple[str, str]] = {
    Stage.DRAFT: ("Draft", "brief saved, not run yet"),
    Stage.NEEDS_INPUT: ("Needs input", "the brief needs more input"),
    Stage.STORYBOARD_READY: ("Gate 1", "storyboard ready for your approval (gate 1)"),
    Stage.STORYBOARD_APPROVED: ("Working", "storyboard approved"),
    Stage.CHARACTERS_READY: ("Gate 2", "character sheets ready for your approval (gate 2)"),
    Stage.CHARACTERS_APPROVED: ("Working", "character sheets approved"),
    Stage.SHOTS_READY: ("Working", "keyframes made"),
    Stage.CLIPS_READY: ("Working", "clips made"),
    Stage.IN_REVIEW: ("Gate 3", "reel ready for your approval (gate 3)"),
    Stage.FINAL: ("Final", "final cut approved"),
}


def stage_short(stage: Stage | None) -> str:
    return STAGE_NAMES[stage][0] if stage else "Not started"


def stage_words(stage: Stage | None) -> str:
    return STAGE_NAMES[stage][1] if stage else "not started"


@dataclass
class StoryRow:
    name: str
    stage: Stage | None  # None: brief written, never run
    version: int = 0
    cost_usd: float = 0.0
    dry_run: bool = False

    @property
    def waiting(self) -> bool:
        return self.stage in WAITING

    @property
    def label(self) -> str:
        if self.stage is None:
            return f"{self.name} · not started"
        if self.stage in GATES:
            where = f"waiting at {stage_short(self.stage).lower()}"
        elif self.stage == Stage.NEEDS_INPUT:
            where = "needs your input"
        else:
            where = stage_words(self.stage)
        dry = " · dry run" if self.dry_run else ""
        return f"{self.name} · {where}{dry}"


@dataclass
class GateView:
    story: str
    stage: Stage | None
    kind: str  # not_started | needs_input | storyboard | characters | reel | final | stopped
    heading: str
    texts: dict[str, str] = field(default_factory=dict)  # section title -> markdown
    images: list[Path] = field(default_factory=list)
    video: Path | None = None
    history: list[str] = field(default_factory=list)
    version: int = 0
    cost_usd: float = 0.0
    dry_run: bool = False
    caption: str | None = None  # final: the Instagram caption, ready to copy
    refs: dict[str, list[Path]] = field(default_factory=dict)  # gate 2: sheet name -> photos


def split_post(post_md: str) -> tuple[str, str]:
    """post.md → (caption to copy, the rest with small headings for the page)."""
    m = re.search(r"```text\n(.*?)\n```", post_md, re.S)
    caption = m.group(1) if m else ""
    rest = post_md[m.end() :] if m else post_md
    rest = re.sub(r"^## (.+)$", r"**\1**", rest, flags=re.M)
    return caption, rest.strip()


def story_rows(studio: Studio) -> list[StoryRow]:
    """Every story: those with a state first (waiting ones on top), then unstarted drafts."""
    states = {st.story: st for st in studio.all_states()}
    rows = [
        StoryRow(n, st.stage, st.reel_version, st.cost_usd, st.dry_run) for n, st in states.items()
    ]
    rows.sort(key=lambda r: (not r.waiting, r.name))
    rows += [StoryRow(n, None) for n in studio.drafts() if n not in states]
    return rows


def _read(path: Path) -> str | None:
    return path.read_text() if path.exists() else None


def gate_view(studio: Studio, story: str) -> GateView:
    p = studio.paths(story)
    has_state = p.state_file.exists()
    st = studio.load(story)
    base = dict(
        story=story,
        history=st.history[-10:],
        version=st.reel_version,
        cost_usd=st.cost_usd,
        dry_run=st.dry_run,
    )
    texts: dict[str, str] = {}

    def add(title: str, path: Path) -> None:
        if (text := _read(path)) is not None:
            texts[title] = text

    if not has_state:
        add("Brief", p.brief)
        return GateView(stage=None, kind="not_started", heading="Not started", texts=texts, **base)
    stage = st.stage
    if stage == Stage.NEEDS_INPUT:
        add("Questions from the Story Director", p.draft / "questions.md")
        add("Brief", p.brief)
        return GateView(
            stage=stage,
            kind="needs_input",
            heading="The brief needs more input: edit brief.md, then Run",
            texts=texts,
            **base,
        )
    if stage == Stage.STORYBOARD_READY:
        add("Storyboard", p.storyboard / "storyboard.md")
        if "Storyboard" in texts and (shots := p.storyboard / "shots.json").exists():
            try:
                sb = Storyboard.model_validate_json(shots.read_text())
                texts["Storyboard"] = with_shot_blocks(texts["Storyboard"], sb)
            except ValidationError:
                pass  # the page shows storyboard.md as written
        return GateView(
            stage=stage, kind="storyboard", heading="Gate 1: storyboard", texts=texts, **base
        )
    if stage == Stage.CHARACTERS_READY:
        images = sorted(p.characters.glob("*.png")) if p.characters.exists() else []
        return GateView(
            stage=stage,
            kind="characters",
            heading="Gate 2: character sheets",
            images=images,
            refs={img.name: saved_refs(studio, img.stem) for img in images},
            **base,
        )
    if stage == Stage.IN_REVIEW:
        v = st.reel_version
        add(f"Review notes v{v}", p.review / f"review_v{v}.md")
        add(f"Revision v{v}", p.review / f"revision_v{v}.md")
        add("Clips and transcripts", p.clips / "clips.md")
        sheet = p.review / f"reel_v{v}_contact_sheet.png"
        reel = p.review / f"reel_v{v}.mp4"
        return GateView(
            stage=stage,
            kind="reel",
            heading=f"Gate 3: reel v{v}",
            texts=texts,
            images=[sheet] if sheet.exists() else [],
            video=reel if reel.exists() else None,
            **base,
        )
    if stage == Stage.FINAL:
        post = _read(p.final / "post.md")
        if post is not None:
            caption, rest = split_post(post)
            texts["Instagram post"] = rest
            base["caption"] = caption
        add("Summary", p.final / "summary.md")
        reel = p.final / f"{story}.mp4"
        cover = p.final / "cover.jpg"
        return GateView(
            stage=stage,
            kind="final",
            heading="Final cut",
            texts=texts,
            images=[cover] if cover.exists() else [],
            video=reel if reel.exists() else None,
            **base,
        )
    return GateView(
        stage=stage,
        kind="stopped",
        heading=f"Stopped after: {stage_words(stage)}. Run continues from here",
        **base,
    )


# ---------- the brief form (new story, or a brief that has not run or needs input) ----------

STORY_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
EDITABLE = {Stage.DRAFT, Stage.NEEDS_INPUT}  # the brief may still change (unstarted = DRAFT)


def _slug(name: str) -> str:
    return name.strip().lower().replace(" ", "-")


@dataclass
class CharacterRow:
    name: str
    role: str = ""
    look: str = ""  # needed for a character that is not in the library yet
    voice: str = ""  # optional, for a new character


@dataclass
class BriefForm:
    """What the form holds: plain values, so the page and the tests share one code path."""

    title: str = ""
    characters: list[CharacterRow] = field(default_factory=list)
    length_sec: int = 30
    genre: str = ""
    goal: str = ""
    story: str = ""
    tone: str = ""
    dialogue: str = ""
    sound: str = ""
    must_have: str = ""  # one per line
    avoid: str = ""  # one per line


def library_characters(studio: Studio) -> list[str]:
    """Names of the characters in the library (from each description.md's first heading)."""
    lib = studio.root / "characters"
    names = []
    for d in sorted(lib.iterdir()) if lib.exists() else []:
        desc = d / "description.md"
        if not desc.exists():
            continue
        first = desc.read_text().splitlines()[:1]
        heading = first[0][2:].strip() if first and first[0].startswith("# ") else ""
        names.append(heading or d.name.replace("-", " ").title())
    return names


def in_library(studio: Studio, name: str) -> bool:
    return (studio.root / "characters" / _slug(name) / "description.md").exists()


def form_from_brief(studio: Studio, story: str) -> BriefForm:
    """Fill the form from an existing brief.md, even an incomplete one."""
    path = studio.paths(story).brief
    data = brief_fields(path.read_text()) if path.exists() else {}
    return BriefForm(
        title=data.get("title", ""),
        characters=[CharacterRow(c.name, c.role, c.look) for c in data.get("characters", [])],
        length_sec=int(data.get("length_sec", 30)),
        genre=data.get("genre", ""),
        goal=data.get("goal", ""),
        story=data.get("story", ""),
        tone=data.get("tone", ""),
        dialogue=data.get("dialogue", ""),
        sound=data.get("sound", ""),
        must_have="\n".join(data.get("must_have", [])),
        avoid="\n".join(data.get("avoid", [])),
    )


def _lines(text: str) -> list[str]:
    return [ln.strip().lstrip("-").strip() for ln in text.splitlines() if ln.strip().strip("-")]


def check_form(studio: Studio, form: BriefForm) -> tuple[Brief | None, list[str]]:
    """(brief, problems in plain words). brief is None when anything is missing."""
    problems = [
        f"{label} is required"
        for label, value in (
            ("Title", form.title),
            ("Genre", form.genre),
            ("Goal", form.goal),
            ("Story idea", form.story),
        )
        if not value.strip()
    ]
    chars = [c for c in form.characters if c.name.strip()]
    if not chars:
        problems.append("Add at least one character")
    for c in chars:
        if not in_library(studio, c.name) and not c.look.strip():
            problems.append(f"{c.name.strip()} is not in the library yet: describe their look")
    if problems:
        return None, problems
    try:
        brief = Brief(
            title=form.title.strip(),
            characters=[
                CharacterRef(name=c.name.strip(), role=c.role.strip(), look=c.look.strip())
                for c in chars
            ],
            length_sec=form.length_sec,
            genre=form.genre.strip(),
            goal=form.goal.strip(),
            story=form.story.strip(),
            tone=form.tone.strip() or None,
            dialogue=form.dialogue.strip() or None,
            sound=form.sound.strip() or None,
            must_have=_lines(form.must_have),
            avoid=_lines(form.avoid),
        )
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]
    return brief, []


def character_md(c: CharacterRow) -> str:
    """description.md for a new library character, in the same layout as the sample's."""
    lines = [f"# {c.name.strip()}", ""]
    if c.role.strip():
        lines += [f"Role: {c.role.strip()}.", ""]
    lines += ["## Look (drives the character sheet)", f"- {' '.join(c.look.split())}", ""]
    if c.voice.strip():
        lines += [
            "## Voice (copied into every video prompt — keep it identical every time)",
            f"- {' '.join(c.voice.split())}",
            "",
        ]
    lines.append(
        "<!-- Written by the web app. Once the sheet is approved, sheet.png is saved "
        "here and reused in every story. -->"
    )
    return "\n".join(lines) + "\n"


# ---------- reference photos (characters/<slug>/refs/, read by the Art Director) ----------

REF_TYPES = ["png", "jpg", "jpeg", "webp"]
REF_MAX_BYTES = 10 * 1024 * 1024
REF_MAX_SIDE = 2048


@dataclass
class Upload:
    """One uploaded file: plain bytes, so the page and the tests share one code path."""

    name: str
    data: bytes


def ref_dir(studio: Studio, name: str) -> Path:
    return studio.root / "characters" / _slug(name) / "refs"


def saved_refs(studio: Studio, name: str) -> list[Path]:
    d = ref_dir(studio, name)
    exts = {f".{t}" for t in REF_TYPES}
    return sorted(p for p in d.iterdir() if p.suffix.lower() in exts) if d.is_dir() else []


def has_sheet(studio: Studio, name: str) -> bool:
    return (studio.root / "characters" / _slug(name) / "sheet.png").exists()


def clean_photo(data: bytes) -> Image.Image:
    """Decode an upload into a fresh image: upright, at most REF_MAX_SIDE, and with no
    metadata at all (phone photos carry GPS location and camera details). Raises on
    anything that is not a readable picture."""
    with Image.open(io.BytesIO(data)) as probe:
        probe.verify()
    with Image.open(io.BytesIO(data)) as im:
        alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        mode = "RGBA" if alpha else "RGB"
        im = ImageOps.exif_transpose(im).convert(mode)
        im.thumbnail((REF_MAX_SIDE, REF_MAX_SIDE), Image.LANCZOS)
        clean = Image.new(mode, im.size)
        clean.paste(im)
    return clean


def check_photos(
    studio: Studio, form: BriefForm, photos: dict[int, list[Upload]], max_refs: int
) -> tuple[dict[str, list[Image.Image]], list[str]]:
    """({character name: clean images}, problems). photos is keyed by character row."""
    out: dict[str, list[Image.Image]] = {}
    problems: list[str] = []
    for i, ups in sorted(photos.items()):
        if not ups:
            continue
        row = form.characters[i] if i < len(form.characters) else CharacterRow("")
        name = row.name.strip()
        if not name:
            problems.append(f"Photos in character row {i + 1} need a character name")
            continue
        if has_sheet(studio, name):
            problems.append(
                f"{name} already has an approved character sheet, so photos here would not "
                "change it: remove them, and add them on the Characters page to redraw it"
            )
            continue
        room = max_refs - len(saved_refs(studio, name))
        if len(ups) > room:
            have = len(saved_refs(studio, name))
            problems.append(
                f"{name}: at most {max_refs} reference photos"
                + (f" ({have} already saved)" if have else "")
            )
            continue
        imgs = []
        for up in ups:
            if Path(up.name).suffix.lower().lstrip(".") not in REF_TYPES:
                problems.append(f"{up.name}: use a PNG, JPG or WebP picture")
            elif len(up.data) > REF_MAX_BYTES:
                problems.append(f"{up.name}: larger than 10 MB")
            else:
                try:
                    imgs.append(clean_photo(up.data))
                except Exception:  # noqa: BLE001  any decoder error means the same to the user
                    problems.append(f"{up.name}: not a picture that can be read")
        out[name] = imgs
    return out, problems


def write_refs(studio: Studio, name: str, images: list[Image.Image]) -> list[Path]:
    """Save as ref_01.png, ref_02.png, ... after any already there. Never overwrites."""
    d = ref_dir(studio, name)
    d.mkdir(parents=True, exist_ok=True)
    written, n = [], 1
    for im in images:
        while (d / f"ref_{n:02d}.png").exists():
            n += 1
        path = d / f"ref_{n:02d}.png"
        im.save(path, "PNG")
        written.append(path)
    return written


def save_brief(
    studio: Studio,
    story: str,
    form: BriefForm,
    new: bool,
    photos: dict[int, list[Upload]] | None = None,
    max_refs: int = 4,
) -> list[str]:
    """Write brief.md, description.md for characters new to the library, and any reference
    photos (keyed by character row). Returns problems; nothing is written unless there are
    none."""
    story = story.strip()
    if new:
        if not STORY_NAME.match(story):
            return ["Story name: lowercase letters, numbers and dashes, e.g. dog-meets-snow"]
        if studio.paths(story).brief.exists() or studio.paths(story).state_file.exists():
            return [f"A story called {story} already exists"]
    elif studio.load(story).stage not in EDITABLE:
        return [f"{story} is past the brief: change it with notes at its gate instead"]
    brief, problems = check_form(studio, form)
    clean, photo_problems = check_photos(studio, form, photos or {}, max_refs)
    if brief is None or photo_problems:
        return problems + photo_problems
    paths = studio.paths(story)
    paths.draft.mkdir(parents=True, exist_ok=True)
    paths.brief.write_text(write_brief(brief))
    for c in form.characters:
        if c.name.strip() and not in_library(studio, c.name):
            desc = paths.library / _slug(c.name) / "description.md"
            desc.parent.mkdir(parents=True, exist_ok=True)
            desc.write_text(character_md(c))
    for name, images in clean.items():
        write_refs(studio, name, images)
    return []
