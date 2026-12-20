"""Parse a brief.md (filled-in templates/brief_template.md) into a Brief."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import ValidationError

from reelfoundry.models import Brief, CharacterRef

# heading text (lowercased, without '*') -> Brief field
HEADINGS = {
    "title": "title",
    "characters": "characters",
    "reel length (seconds)": "length_sec",
    "genre": "genre",
    "goal": "goal",
    "story idea": "story",
    "tone & style (optional)": "tone",
    "dialogue / voiceover (optional)": "dialogue",
    "sound (optional)": "sound",
    "must have (optional)": "must_have",
    "avoid (optional)": "avoid",
}
REQUIRED = ["title", "characters", "length_sec", "genre", "goal", "story"]

_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SPLIT = re.compile(r"\s+[—–-]\s+")


def _sections(text: str) -> dict[str, str]:
    text = _COMMENT.sub("", text)
    out: dict[str, str] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            key = line[3:].replace("*", "").strip().lower()
            current = HEADINGS.get(key)
            if current:
                out[current] = ""
        elif current:
            out[current] += line + "\n"
    return {k: v.strip() for k, v in out.items()}


def _bullets(block: str) -> list[str]:
    items = [ln.strip()[1:].strip() for ln in block.splitlines() if ln.strip().startswith("-")]
    return [i for i in items if i]


def _characters(block: str) -> list[CharacterRef]:
    chars = []
    for item in _bullets(block):
        parts = _SPLIT.split(item, maxsplit=2)
        if parts[0].lower() == "name":  # untouched template line
            continue
        chars.append(
            CharacterRef(
                name=parts[0],
                role=parts[1] if len(parts) > 1 and parts[1] != "-" else "",
                look=parts[2] if len(parts) > 2 and parts[2] != "-" else "",
            )
        )
    return chars


def brief_fields(text: str) -> dict:
    """Whatever a brief.md holds, even when it is incomplete (to fill in a form)."""
    sec = _sections(text)
    data: dict = {}
    for field in ("title", "genre", "goal", "story", "tone", "dialogue", "sound"):
        if sec.get(field):
            data[field] = sec[field]
    data["characters"] = _characters(sec.get("characters", ""))
    data["must_have"] = _bullets(sec.get("must_have", ""))
    data["avoid"] = _bullets(sec.get("avoid", ""))
    m = re.search(r"\d+", sec.get("length_sec", ""))
    if m:
        data["length_sec"] = int(m.group())
    return data


def parse_brief(path: Path) -> tuple[Brief | None, list[str]]:
    """Return (brief, missing_or_invalid_fields). brief is None when invalid."""
    data = brief_fields(path.read_text())
    problems: list[str] = []
    for field in REQUIRED:
        if not data.get(field):
            problems.append(field)
    if problems:
        return None, problems
    try:
        return Brief(**data), []
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]


# ---------- writing ----------


def _one_line(text: str) -> str:
    """Characters are one line each, split on ' — ': keep both out of the parts."""
    return " ".join(_SPLIT.sub(" ", text).split())


def write_brief(brief: Brief) -> str:
    """brief.md in the template's format (what parse_brief reads back unchanged)."""

    def section(heading: str, body: str) -> list[str]:
        return [f"## {heading}", body.strip(), ""]

    chars = []
    for c in brief.characters:
        parts = [_one_line(c.name), _one_line(c.role), _one_line(c.look)]
        while parts and not parts[-1]:
            parts.pop()
        chars.append("- " + " — ".join(p or "-" for p in parts))
    out = [
        "# Story Brief",
        "",
        "<!-- Same format as templates/brief_template.md: edit here or on the review page. -->",
        "",
    ]
    out += section("Title *", brief.title)
    out += section("Characters *", "\n".join(chars))
    out += section("Reel length (seconds) *", str(brief.length_sec))
    out += section("Genre *", brief.genre)
    out += section("Goal *", brief.goal)
    out += section("Story idea *", brief.story)
    out += section("Tone & style (optional)", brief.tone or "")
    out += section("Dialogue / voiceover (optional)", brief.dialogue or "")
    out += section("Sound (optional)", brief.sound or "")
    out += section("Must have (optional)", "\n".join(f"- {x}" for x in brief.must_have) or "-")
    out += section("Avoid (optional)", "\n".join(f"- {x}" for x in brief.avoid) or "-")
    return "\n".join(out).rstrip() + "\n"
