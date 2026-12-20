"""Deterministic storyboard rules, applied in code after any LLM output.

The Story Director chooses the shot count and each duration; code only checks the result.
`plan_durations()` is a fallback suggestion (and the dry-run plan), never a requirement.
"""

from __future__ import annotations

import math
import re

from reelfoundry.config import Config
from reelfoundry.models import Brief, Storyboard

_QUICK = re.compile(
    r"comed|slapstick|(quick|fast|rapid|snappy)[- ]?(cut|edit|pac)|fast[- ]paced", re.I
)

# A shot is one continuous camera setup: no edits inside it.
_CUT = re.compile(
    r"\b(?:cut(?:s|ting)?\s+(?:to|back|away)|then\s+cut|(?:quick|smash|jump|hard|match)[- ]cuts?"
    r"|whip[- ]pan(?:s|ning)?\s+to|then\s+back\s+to|intercut\w*|cutaway|montage|split[- ]screen"
    r"|(?:new|another|different)\s+angle|reverse\s+shot)\b",
    re.I,
)
# "..., then a static medium shot" — a second framing. Camera moves within one setup
# ("then pushes in to a close-up") are allowed, so movement verbs break the match.
_MOVE = r"push|pull|dolly|zoom|track|crane|tilt|pan|drift|creep|settl|eas|mov|hold|glid|tighten"
_FRAMING = re.compile(
    r"\b(?:then|followed\s+by)\s+(?:(?!(?:" + _MOVE + r"))[\w'-]+\s+){0,3}?"
    r"(?:(?:extreme\s+)?(?:wide|medium|close)[- ]?(?:shot|up|angle)|insert\s+shot|overhead\s+shot"
    r"|two[- ]shot|pov\s+shot|(?:low|high)[- ]angle\s+shot)\b",
    re.I,
)
_CUT_FIELDS = ("camera", "action", "motion_prompt")


def wants_quick_cuts(brief: Brief) -> bool:
    """Comedy genre or a tone asking for quick cuts → short shots."""
    return bool(_QUICK.search(f"{brief.genre} {brief.tone or ''}"))


def _splittable(total: int, lo: int, hi: int) -> bool:
    return any(n * lo <= total <= n * hi for n in range(1, total // lo + 1))


def shot_range(cfg: Config, brief: Brief | None = None) -> tuple[int, int]:
    """Allowed (min, max) shot length: the quick-cut range for comedy briefs, else config."""
    r = cfg.reel
    lo, hi = r.min_clip_sec, r.max_clip_sec
    if brief is not None and wants_quick_cuts(brief):
        qlo, qhi = max(lo, r.quick_cut_min_sec), min(hi, r.quick_cut_max_sec)
        if qlo <= qhi and _splittable(brief.length_sec, qlo, qhi):
            return qlo, qhi
    return lo, hi


def plan_durations(length_sec: int, cfg: Config, brief: Brief | None = None) -> list[int]:
    """Fallback suggestion: even whole-second shots near a target length, within the range."""
    lo, hi = shot_range(cfg, brief)
    target = (
        cfg.reel.default_clip_sec
        if (lo, hi)
        == (
            cfg.reel.min_clip_sec,
            cfg.reel.max_clip_sec,
        )
        else (lo + hi) // 2
    )
    n = max(1, math.ceil(length_sec / target))
    while length_sec / n > hi:
        n += 1
    base, extra = divmod(length_sec, n)
    durations = [base + (1 if i < extra else 0) for i in range(n)]
    if min(durations) < lo:
        raise ValueError(f"reel of {length_sec}s cannot be split into shots ≥ {lo}s")
    return durations


def find_cuts(text: str) -> list[str]:
    """Phrases that describe an edit or a second framing inside one shot."""
    found = [m.group(0) for m in _CUT.finditer(text)]
    found += [m.group(0) for m in _FRAMING.finditer(text)]
    # drop a match that is part of a longer one ("then back to" in "then back to a wide shot")
    return [f for f in dict.fromkeys(found) if not any(f != g and f in g for g in found)]


def check_storyboard(sb: Storyboard, cfg: Config, brief: Brief | None = None) -> list[str]:
    """Return rule violations (empty list = valid)."""
    errs: list[str] = []
    a, r = cfg.audio, cfg.reel
    total = sum(s.duration_sec for s in sb.shots)
    if total != sb.total_sec:
        errs.append(f"shot durations sum to {total}s, expected {sb.total_sec}s")
    lo, hi = shot_range(cfg, brief)
    quick = (lo, hi) != (r.min_clip_sec, r.max_clip_sec)
    for i, s in enumerate(sb.shots, start=1):
        if s.id != f"shot_{i:02d}":
            errs.append(f"{s.id}: expected id shot_{i:02d}")
        if not lo <= s.duration_sec <= hi:
            why = " (comedy / quick cuts)" if quick else ""
            errs.append(f"{s.id}: duration {s.duration_sec}s outside {lo}-{hi}s{why}")
        for field in _CUT_FIELDS:
            cuts = find_cuts(getattr(s, field))
            if cuts:
                errs.append(
                    f"{s.id}: {field} has a cut or second framing ({', '.join(map(repr, cuts))})"
                    " — one continuous camera setup per shot; split it into separate shots"
                )
        usable = s.duration_sec - 2 * a.edge_padding_sec
        words = sum(len(ln.text.split()) for ln in s.lines)
        if words and words / usable > a.words_per_sec_max:
            errs.append(f"{s.id}: {words} words in {usable:.1f}s is too fast to speak")
        for ln in s.lines:
            if ln.start_sec < a.edge_padding_sec:
                errs.append(
                    f"{s.id}: line by {ln.speaker} starts before {a.edge_padding_sec}s padding"
                )
    if sb.shots:
        first = sb.shots[0]
        if not (first.hook or "").strip():
            errs.append(f"{first.id}: hook is empty — say what lands in the first {r.hook_sec:g}s")
        opening = min(first.lines, key=lambda ln: ln.start_sec, default=None)
        if opening and opening.start_sec > r.hook_sec:
            errs.append(
                f"{first.id}: first line by {opening.speaker} starts at {opening.start_sec:g}s — "
                f"the hook must land in the first {r.hook_sec:g}s"
            )
    return errs
