"""The character library outside a story: see each character, change their look, redraw
their sheet, and keep the new one only when the user says so.

Files in `characters/<slug>/`:
  sheet.png       the approved sheet, reused by every story
  sheet_new.png   a redraw waiting for the user's Keep or Discard
  sheet_prev.png  the sheet before the last Keep, so it can be put back

A redraw is not part of a story, so its cost goes to `_state/_library.json`: a StoryState
like any other, so the budget guard and the cost log work unchanged.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from reelfoundry.agents.art_director import (
    SHEET_SECTIONS,
    reference_photos,
    sheet_prompt,
    slugify,
    style_text,
)
from reelfoundry.agents.story_director import load_character
from reelfoundry.brief import brief_fields
from reelfoundry.budget import check_budget
from reelfoundry.config import Config
from reelfoundry.models import Stage, StoryState
from reelfoundry.providers.cache import FileCache, content_hash
from reelfoundry.providers.gemini_image import FakeImageProvider, GeminiImageProvider
from reelfoundry.studio import Studio

LEDGER = "_library"  # _state/_library.json; Studio.all_states skips names starting with _


class LibraryError(RuntimeError):
    pass


@dataclass
class Card:
    slug: str
    name: str
    look: str
    sheet: Path | None
    new: Path | None  # a redraw waiting for Keep / Discard
    previous: Path | None  # what Undo puts back
    refs: list[Path] = field(default_factory=list)
    stories: list[tuple[str, Stage | None]] = field(default_factory=list)  # (story, stage)


def _dir(studio: Studio, name_or_slug: str) -> Path:
    return studio.root / "characters" / slugify(name_or_slug)


def _name(desc: Path, slug: str) -> str:
    first = desc.read_text().splitlines()[:1]
    return first[0][2:].strip() if first and first[0].startswith("# ") else slug.title()


def used_by(studio: Studio, name: str) -> list[tuple[str, Stage | None]]:
    """Stories whose brief names this character, with where each one is."""
    states = {st.story: st.stage for st in studio.all_states()}
    out = []
    for story in sorted(set(studio.drafts()) | set(states)):
        brief = studio.paths(story).brief
        if not brief.exists():
            continue
        names = {slugify(c.name) for c in brief_fields(brief.read_text())["characters"]}
        if slugify(name) in names:
            out.append((story, states.get(story)))
    return out


def card(studio: Studio, name_or_slug: str, max_refs: int = 4) -> Card:
    d = _dir(studio, name_or_slug)
    desc = d / "description.md"
    if not desc.exists():
        raise LibraryError(f"No character called {name_or_slug} in the library")
    name = _name(desc, d.name)
    info = load_character(studio.root / "characters", name)

    def opt(f: str) -> Path | None:
        return d / f if (d / f).exists() else None

    return Card(
        slug=d.name,
        name=name,
        look=info.look,
        sheet=opt("sheet.png"),
        new=opt("sheet_new.png"),
        previous=opt("sheet_prev.png"),
        refs=reference_photos(studio.root / "characters", d.name, max_refs),
        stories=used_by(studio, name),
    )


def cards(studio: Studio, max_refs: int = 4) -> list[Card]:
    lib = studio.root / "characters"
    dirs = (
        sorted(p for p in lib.iterdir() if (p / "description.md").exists()) if lib.exists() else []
    )
    return [card(studio, p.name, max_refs) for p in dirs]


def ledger(studio: Studio) -> StoryState:
    return studio.load(LEDGER)


def redraw_cost(cfg: Config) -> float:
    return float((cfg.raw.get("images", {}) or {}).get("cost_per_image_usd", 0.05))


# ---------- the Look text ----------

_LOOK = re.compile(r"^## Look\b.*$", re.M | re.I)


def set_look(studio: Studio, name: str, look: str) -> None:
    """Replace the Look section's text in description.md (adding the section if missing).
    Only a redraw makes it count: the approved sheet is what stories use."""
    look = " ".join(look.split())
    if not look:
        raise LibraryError("The Look can't be empty: it is what the sheet is drawn from")
    desc = _dir(studio, name) / "description.md"
    text = desc.read_text()
    m = _LOOK.search(text)
    if not m:
        desc.write_text(text.rstrip() + f"\n\n## Look (drives the character sheet)\n- {look}\n")
        return
    rest = text[m.end() :]
    nxt = re.search(r"^(## |<!--)", rest, re.M)
    end = m.end() + (nxt.start() if nxt else len(rest))
    desc.write_text(text[: m.end()] + f"\n- {look}\n\n" + text[end:].lstrip("\n"))


def add_photos(studio: Studio, name: str, uploads: list, max_refs: int = 4) -> list[str]:
    """Reference photos for a library character (for its next redraw). Each is cleaned
    like the brief form's: upright, scaled, no location or camera details. Returns
    problems; writes nothing if there are any."""
    from reelfoundry.review import REF_MAX_BYTES, REF_TYPES, clean_photo, saved_refs, write_refs

    c = card(studio, name)
    have = len(saved_refs(studio, c.slug))
    if len(uploads) > max_refs - have:
        return [f"{c.name}: at most {max_refs} reference photos ({have} already saved)"]
    imgs, problems = [], []
    for up in uploads:
        if Path(up.name).suffix.lower().lstrip(".") not in REF_TYPES:
            problems.append(f"{up.name}: use a PNG, JPG or WebP picture")
        elif len(up.data) > REF_MAX_BYTES:
            problems.append(f"{up.name}: larger than 10 MB")
        else:
            try:
                imgs.append(clean_photo(up.data))
            except Exception:  # noqa: BLE001  any decoder error means the same to the user
                problems.append(f"{up.name}: not a picture that can be read")
    if not problems:
        write_refs(studio, c.slug, imgs)
    return problems


# ---------- redraw, keep, discard, undo ----------


def redraw(
    studio: Studio,
    cfg: Config,
    name: str,
    notes: str,
    dry_run: bool = False,
    provider=None,
) -> Path:
    """Draw a new sheet from the current one, the notes, the Look, the style guide and any
    reference photos. Saved as sheet_new.png; sheet.png is unchanged until keep()."""
    c = card(studio, name)
    if c.sheet is None:
        raise LibraryError(f"{c.name} has no approved sheet yet: it gets one at gate 2 of a story")
    if not c.look:
        raise LibraryError(f"{c.name} has no Look text to draw from: add it first")
    notes = notes.strip()
    if not notes:
        raise LibraryError("Say what should change, so the redraw has something to fix")
    img = cfg.raw.get("images", {}) or {}
    aspect, size = str(img.get("sheet_aspect_ratio", "16:9")), str(img.get("sheet_size", "2K"))
    max_refs = int(img.get("max_character_refs", 4))
    lib = studio.root / "characters"
    refs = [c.sheet] + reference_photos(lib, c.slug, max_refs - 1)
    prompt = sheet_prompt(c.name, c.look, style_text(lib / "style_guide.md", SHEET_SECTIONS),
                          notes, revising=True)  # fmt: skip
    if provider is None:
        provider = (
            FakeImageProvider() if dry_run else GeminiImageProvider(cfg.models.get("image", ""))
        )
    key = content_hash(provider.model, prompt, refs, {"aspect_ratio": aspect, "image_size": size})
    cache = FileCache(studio.root / "_cache" / "images")
    state = ledger(studio)
    out = _dir(studio, c.slug) / "sheet_new.png"
    if dry_run and not cache.get(key):
        out.write_bytes(provider.generate(prompt, refs, aspect, size))  # free placeholder
        state.log(f"redraw {c.name} (dry run, free): {notes}")
    else:
        if cache.get(key):
            state.log(f"redraw {c.name}: cache hit, no cost")
        else:
            cost = redraw_cost(cfg)
            check_budget(state, cost, cfg)
            data = provider.generate(prompt, refs, aspect, size)
            cache.put(key, data)
            state.add_cost("art_director", f"redraw {c.name} ({provider.model} {size})", cost)
            state.log(f"redraw {c.name}: {notes}")
        cache.copy_to(key, out)
    studio.save(state)
    return out


def keep(studio: Studio, name: str) -> None:
    """The user's choice: the redraw becomes the sheet; the old one is kept for undo."""
    d, c = _dir(studio, name), card(studio, name)
    if c.new is None:
        raise LibraryError(f"No redraw of {c.name} is waiting")
    shutil.copy2(d / "sheet.png", d / "sheet_prev.png")
    (d / "sheet_new.png").replace(d / "sheet.png")
    _note(studio, f"kept the redraw of {c.name}")


def discard(studio: Studio, name: str) -> None:
    c = card(studio, name)
    if c.new is None:
        raise LibraryError(f"No redraw of {c.name} is waiting")
    c.new.unlink()
    _note(studio, f"discarded the redraw of {c.name}")


def undo(studio: Studio, name: str) -> None:
    """Swap sheet.png and sheet_prev.png, so undoing twice gets the newer one back."""
    d, c = _dir(studio, name), card(studio, name)
    if c.previous is None:
        raise LibraryError(f"No earlier sheet of {c.name} to go back to")
    tmp = d / "sheet_swap.png"
    (d / "sheet.png").replace(tmp)
    (d / "sheet_prev.png").replace(d / "sheet.png")
    tmp.replace(d / "sheet_prev.png")
    _note(studio, f"put the earlier sheet of {c.name} back")


def _note(studio: Studio, msg: str) -> None:
    state = ledger(studio)
    state.log(msg)
    studio.save(state)


def after_change(c: Card) -> str:
    """What a new sheet means for the stories that use this character."""
    later = [s for s, st in c.stories if st is not None and st not in _BEFORE_PICTURES]
    msg = "Stories that haven't drawn their keyframes yet will use this sheet."
    if later:
        msg += (
            f" {', '.join(later)} already have pictures of {c.name}: to use the new look "
            "there, name those shots in a gate-3 redo."
        )
    return msg


_BEFORE_PICTURES = {Stage.DRAFT, Stage.NEEDS_INPUT, Stage.STORYBOARD_READY,
                    Stage.STORYBOARD_APPROVED, Stage.CHARACTERS_READY,
                    Stage.CHARACTERS_APPROVED}  # fmt: skip
