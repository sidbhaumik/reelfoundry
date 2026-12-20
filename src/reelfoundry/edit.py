"""Edit Decision List rules: timeline maths, checks and a plain default edit.

Everything here is deterministic: the Editor (Claude) proposes an EdlDraft, `check_edl`
says what is wrong with it, and `default_edl` is the safe edit used when Claude can't
produce a valid one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from reelfoundry.config import Config
from reelfoundry.models import (
    EdlCaption,
    EdlClip,
    EdlDraft,
    EdlMusic,
    Shot,
    SpokenLine,
    Storyboard,
)


@dataclass
class Placed:
    clip: EdlClip
    reel_start: float  # where the clip starts in the reel
    duration: float  # out - in


def placed(edl: EdlDraft) -> list[Placed]:
    """Each clip's start in the reel. A crossfade overlaps the two clips by its length."""
    out, t = [], 0.0
    for c in edl.clips:
        dur = c.out_sec - c.in_sec
        out.append(Placed(c, round(t, 3), round(dur, 3)))
        t += dur - (c.transition_sec if c.transition == "crossfade" else 0.0)
    return out


def total_sec(edl: EdlDraft) -> float:
    p = placed(edl)
    return round(p[-1].reel_start + p[-1].duration, 3) if p else 0.0


def caption_window(edl: EdlDraft, cap: EdlCaption) -> tuple[float, float]:
    """A caption's start/end in reel time."""
    for p in placed(edl):
        if p.clip.shot_id == cap.shot_id:
            off = p.reel_start - p.clip.in_sec
            return round(cap.start_sec + off, 3), round(cap.end_sec + off, 3)
    raise KeyError(cap.shot_id)


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def speech_window(line: SpokenLine, clip_dur: float, cfg: Config) -> tuple[float, float]:
    """Where a line is spoken in its clip (storyboard timing + reading speed + padding)."""
    a = cfg.audio
    speak = _words(line.text) / max(a.words_per_sec_max, 0.1)
    start = max(0.0, line.start_sec - a.edge_padding_sec)
    end = min(clip_dur, line.start_sec + speak + a.edge_padding_sec)
    return round(start, 3), round(end, 3)


def allowed_texts(shot: Shot) -> list[str]:
    texts = [ln.text.strip() for ln in shot.lines]
    if shot.caption:
        texts.append(shot.caption.strip())
    return texts


def check_edl(
    edl: EdlDraft,
    sb: Storyboard,
    durations: dict[str, float],
    music: dict[str, float],
    cfg: Config,
) -> list[str]:
    """Everything wrong with an edit, as messages Claude can act on. Empty = valid."""
    ec = cfg.raw.get("editor", {}) or {}
    cc = cfg.raw.get("captions", {}) or {}
    max_xf = float(ec.get("max_crossfade_sec", 0.3))
    min_clip = float(ec.get("min_clip_sec", 1.0))
    min_cap = float(cc.get("min_sec", 1.0))
    errs: list[str] = []

    order = [s.id for s in sb.shots]
    got = [c.shot_id for c in edl.clips]
    if got != order:
        errs.append(f"clips must be every shot once, in storyboard order: {order} (got {got})")
    by_id = {s.id: s for s in sb.shots}

    for i, c in enumerate(edl.clips):
        dur = durations.get(c.shot_id)
        if dur is None:
            continue
        if not 0 <= c.in_sec < c.out_sec <= dur + 0.01:
            errs.append(f"{c.shot_id}: need 0 <= in_sec < out_sec <= {dur:g} (clip length)")
            continue
        if c.out_sec - c.in_sec < min_clip:
            errs.append(f"{c.shot_id}: keeps {c.out_sec - c.in_sec:.2f}s, minimum {min_clip:g}s")
        if c.transition == "cut" and c.transition_sec:
            errs.append(f"{c.shot_id}: a cut has transition_sec 0")
        if c.transition == "crossfade":
            if i == len(edl.clips) - 1:
                errs.append(f"{c.shot_id}: the last clip has no next clip: use cut")
            elif not 0 < c.transition_sec <= max_xf:
                errs.append(f"{c.shot_id}: crossfade must be > 0 and <= {max_xf:g}s")
            else:
                nxt = edl.clips[i + 1]
                shortest = min(c.out_sec - c.in_sec, nxt.out_sec - nxt.in_sec)
                if c.transition_sec >= shortest:
                    errs.append(f"{c.shot_id}: crossfade longer than a clip it joins")
        shot = by_id.get(c.shot_id)
        for ln in shot.lines if shot else []:
            a, b = speech_window(ln, dur, cfg)
            if c.in_sec > a + 0.01 or c.out_sec < b - 0.01:
                errs.append(
                    f'{c.shot_id}: the trim cuts into "{ln.text}" (spoken about {a:g}-{b:g}s); '
                    f"keep in_sec <= {a:g} and out_sec >= {b:g}"
                )

    trims = {c.shot_id: c for c in edl.clips}
    for cap in edl.captions:
        shot = by_id.get(cap.shot_id)
        if shot is None or cap.shot_id not in trims:
            errs.append(f"caption for unknown shot {cap.shot_id}")
            continue
        if cap.text.strip() not in allowed_texts(shot):
            errs.append(
                f'{cap.shot_id}: caption "{cap.text}" must be a storyboard line or caption, '
                f"word for word: {allowed_texts(shot)}"
            )
        c = trims[cap.shot_id]
        if not c.in_sec - 0.01 <= cap.start_sec < cap.end_sec <= c.out_sec + 0.01:
            errs.append(
                f"{cap.shot_id}: caption must sit inside the kept part "
                f"({c.in_sec:g}-{c.out_sec:g}s)"
            )
        elif cap.end_sec - cap.start_sec < min_cap:
            errs.append(f"{cap.shot_id}: caption shows {cap.end_sec - cap.start_sec:.2f}s, "
                        f"minimum {min_cap:g}s")  # fmt: skip
    if bool(cc.get("enabled", True)):
        for s in sb.shots:
            for ln in s.lines:
                if not any(c.shot_id == s.id and c.text.strip() == ln.text.strip()
                           for c in edl.captions):  # fmt: skip
                    errs.append(f'{s.id}: no caption for the line "{ln.text}"')

    if edl.clips and not errs:
        total = total_sec(edl)
        if total > cfg.reel.max_length_sec:
            errs.append(f"reel is {total:g}s, maximum {cfg.reel.max_length_sec}s")
    if edl.music:
        if edl.music.track not in music:
            errs.append(f"music track {edl.music.track!r} is not in the library: {sorted(music)}")
        elif not 0 <= edl.music.start_offset_sec < music[edl.music.track]:
            errs.append(f"music start_offset_sec must be inside the track "
                        f"(0-{music[edl.music.track]:g}s)")  # fmt: skip
        if not -30 <= edl.music.gain_db <= -6:
            errs.append("music gain_db must be between -30 and -6")
    return errs


def default_edl(
    sb: Storyboard, durations: dict[str, float], music: dict[str, float], cfg: Config
) -> EdlDraft:
    """Full clips, straight cuts, a caption per spoken line; the first music track if any."""
    cc = cfg.raw.get("captions", {}) or {}
    min_cap = float(cc.get("min_sec", 1.0))
    clips, caps = [], []
    for s in sb.shots:
        dur = durations[s.id]
        clips.append(EdlClip(shot_id=s.id, in_sec=0, out_sec=dur))
        if not bool(cc.get("enabled", True)):
            continue
        for ln in s.lines:
            a = min(max(0.0, ln.start_sec), max(0.0, dur - min_cap))
            b = min(dur, max(a + min_cap, speech_window(ln, dur, cfg)[1]))
            caps.append(EdlCaption(shot_id=s.id, text=ln.text, start_sec=a, end_sec=b))
        if s.caption and not s.lines:
            caps.append(EdlCaption(shot_id=s.id, text=s.caption, start_sec=0, end_sec=dur))
    mc = cfg.raw.get("music", {}) or {}
    track = sorted(music)[0] if music else None
    m = EdlMusic(track=track, gain_db=float(mc.get("gain_db", -18))) if track else None
    return EdlDraft(clips=clips, captions=caps, music=m, notes="default edit")
