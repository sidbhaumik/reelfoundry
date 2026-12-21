"""Human-readable storyboard.md, shared by the real and fake Story Directors."""

from __future__ import annotations

from reelfoundry.models import Shot, Storyboard


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _script(s: Shot) -> str:
    parts = [
        f"**{ln.speaker}**{' (VO)' if ln.narrator else ''}: “{ln.text}”"
        + (f" _({ln.delivery})_" if ln.delivery else "")
        for ln in s.lines
    ]
    if s.caption:
        parts.append(f"Caption: “{s.caption}”")
    return "<br>".join(parts) or "—"


def _sound(s: Shot) -> str:
    bits = list(s.sfx)
    if s.ambience:
        bits.append(f"amb: {s.ambience}")
    return ", ".join(bits) or "—"


def storyboard_markdown(
    sb: Storyboard, questions: list[str] | None = None, note: str | None = None
) -> str:
    out = [
        f"# {sb.title}",
        "",
        f"**Logline:** {sb.logline}",
        "",
        f"**Length:** {sb.total_sec}s · {len(sb.shots)} shots",
        "",
    ]
    if sb.shots and sb.shots[0].hook:
        out += [f"**Hook (first seconds of {sb.shots[0].id}):** {sb.shots[0].hook}", ""]
    if sb.beats:
        out += ["## Beat sheet", ""]
        out += [f"{i}. {b}" for i, b in enumerate(sb.beats, start=1)]
        out.append("")
    out += [
        "## Shots",
        "",
        "| Shot | Dur | Characters | Action | Camera | Script | Sound |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in sb.shots:
        row = [
            s.id,
            f"{s.duration_sec}s",
            ", ".join(s.characters),
            s.action,
            s.camera,
            _script(s),
            _sound(s),
        ]
        out.append("| " + " | ".join(_cell(c) for c in row) + " |")
    out.append("")
    if questions:
        out += ["## Open questions", ""]
        out += [f"- {q}" for q in questions]
        out.append("")
    if note:
        out += [note, ""]
    return "\n".join(out)


def shot_blocks(sb: Storyboard) -> str:
    """The shots one block each: reads well in a narrow page, where the table squeezes."""
    out: list[str] = []
    for s in sb.shots:
        out += [f"#### {s.id} · {s.duration_sec}s · {', '.join(s.characters) or 'no one'}", ""]
        out.append(s.action)
        out.append(f"\n_Camera:_ {s.camera}")
        if s.lines or s.caption:
            out.append("\n" + _script(s).replace("<br>", "  \n"))
        if (sound := _sound(s)) != "—":
            out.append(f"\n_Sound:_ {sound}")
        out.append("")
    return "\n".join(out)


def with_shot_blocks(md: str, sb: Storyboard) -> str:
    """storyboard.md with its shots table swapped for shot_blocks; the rest unchanged."""
    lines = md.split("\n")
    try:
        start = lines.index("## Shots")
    except ValueError:
        return md
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].startswith("|")):
        end += 1
    return "\n".join(lines[: start + 1] + ["", shot_blocks(sb)] + lines[end:])


def brief_questions_markdown(problems: list[str]) -> str:
    return (
        "# Please complete the brief\n\nMissing or invalid:\n"
        + "".join(f"- {x}\n" for x in problems)
        + "\nEdit brief.md, then run `reel run` again.\n"
    )
