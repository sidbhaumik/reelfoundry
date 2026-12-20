"""Gate-3 reviewer: Claude maps rejection notes to the smallest redo per shot.

Levels, cheapest first:
- edit: trims, captions, music, pacing — only the Editor runs again.
- clip: a new video from the same keyframe (wrong words, voice, motion, lip-sync).
- keyframe: a new picture, then a new video (wrong look, framing, setting, character).
- storyboard: the shot's story, lines or characters must change — back to gate 1.

Claude sees the notes, the storyboard, the clip transcripts and the last edit list, never
the video itself. Its plan is checked in code (shot IDs must exist, one entry per shot);
if the call fails, the old rule is used: any "shot N" in the notes gets a new keyframe.
Plans are cached by content hash, so asking again with the same notes is free.
"""

from __future__ import annotations

import json
import re

from reelfoundry.agents import story_director as sd
from reelfoundry.agents.animator import voiced_lines
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.story_director import LLMCall, LLMResult, StoryDirectorError
from reelfoundry.budget import check_budget
from reelfoundry.config import Config
from reelfoundry.models import REDO_ORDER, ReviewPlan, ShotRedo, Storyboard
from reelfoundry.providers.cache import FileCache, content_hash


def call_claude(system: str, prompt: str, schema: dict, model: str, max_turns: int) -> LLMResult:
    """Module-level hook (tests block or replace it)."""
    return sd.call_claude(system, prompt, schema, model, max_turns)


SYSTEM = """You triage review notes on a short AI-generated vertical reel.
Each shot was made in three steps: a keyframe picture (Gemini image), a video clip animated
from that keyframe with its dialogue and sound effects (Gemini video), then an edit
(trims, cuts, captions, music) of all clips. Regenerating costs money, so for every shot
the notes are about, pick the SMALLEST redo that fixes the problem:
- clip: the picture is fine but the video is not: wrong or missing words, wrong voice or
  delivery, bad motion or lip-sync, a sound effect missing, the action doesn't happen.
- keyframe: the picture itself is wrong: a character off model, wrong setting, framing,
  props, lighting or style (the clip is remade from the new picture too).
- storyboard: the shot's story must change: different lines, action, characters, or
  shots added, removed or reordered.
Notes about trims, pacing, captions, music, loudness or transitions are edit notes: put
them in edit_note and do NOT list the shot. List only shots that need a clip, keyframe or
storyboard redo, each once, with the part of the notes that applies to it (keep the
reviewer's words). If the notes name no shot, use the transcripts, actions and lines to
find which shot they mean. Shot IDs look like "shot_03"."""


# ---------- fallback ----------


def regex_plan(notes: str, shot_ids: list[str]) -> ReviewPlan:
    """The pre-Claude rule: every 'shot N' in the notes gets a new keyframe and clip."""
    ids = {f"shot_{int(n):02d}" for n in re.findall(r"shot[\s_#-]*(\d+)", notes, re.I)}
    shots = [ShotRedo(shot_id=i, level="keyframe", note=notes) for i in shot_ids if i in ids]
    return ReviewPlan(shots=shots, edit_note=notes, summary="matched 'shot N' in the notes")


# ---------- checking ----------


def normalize(plan: ReviewPlan, shot_ids: list[str]) -> tuple[ReviewPlan, list[str]]:
    """Drop unknown shots, merge duplicates (keep the bigger redo), move 'edit' shots into
    the edit note, and sort by storyboard order. Returns the plan and what was changed."""
    log: list[str] = []
    best: dict[str, ShotRedo] = {}
    edit_bits = [plan.edit_note] if plan.edit_note else []
    for r in plan.shots:
        if r.shot_id not in shot_ids:
            log.append(f"dropped unknown shot {r.shot_id!r}")
            continue
        if r.level == "edit":
            edit_bits.append(f"{r.shot_id}: {r.note}")
            continue
        cur = best.get(r.shot_id)
        if cur is None:
            best[r.shot_id] = r
        else:
            keep = r if REDO_ORDER[r.level] > REDO_ORDER[cur.level] else cur
            best[r.shot_id] = keep.model_copy(update={"note": f"{cur.note} {r.note}".strip()})
    shots = [best[i] for i in shot_ids if i in best]
    return ReviewPlan(shots=shots, edit_note=" ".join(edit_bits), summary=plan.summary), log


# ---------- cost estimate ----------


def estimate_cost(plan: ReviewPlan, sb: Storyboard, cfg: Config) -> float:
    """What the redo will cost at most (cache hits make it cheaper)."""
    raw = cfg.raw
    ic, vc = raw.get("images", {}) or {}, raw.get("video", {}) or {}
    editor = float((raw.get("editor", {}) or {}).get("est_cost_usd", 0.10))
    variants = int(ic.get("variants_per_shot", 1))
    image = variants * float(ic.get("cost_per_image_usd", 0.0))
    if ic.get("judge", True) and variants > 1:
        image += float(ic.get("judge_est_cost_usd", 0.05))
    rate = float((vc.get("cost_per_sec_usd", {}) or {}).get(str(vc.get("resolution")), 0.0))
    by_id = {s.id: s for s in sb.shots}
    total = editor
    for r in plan.shots:
        shot = by_id[r.shot_id]
        spoken = voiced_lines(shot, cfg.audio.mode)
        takes = max(1, int(vc.get("dialogue_variants", 1))) if spoken else 1
        clip = rate * shot.duration_sec * takes
        if takes > 1:
            clip += takes * float(vc.get("transcribe_est_cost_usd", 0.002))
        if r.level == "keyframe":
            total += image + clip
        elif r.level == "clip":
            total += clip
        else:  # storyboard: this shot's new picture and clip (Story Director added below)
            total += image + clip
    if any(r.level == "storyboard" for r in plan.shots):
        total += float((raw.get("story_director", {}) or {}).get("est_cost_usd", 0.25))
    return round(total, 2)


# ---------- Claude ----------


def build_prompt(ctx: StepContext, sb: Storyboard, notes: str) -> str:
    p, st = ctx.paths, ctx.state
    rows = [
        {
            "shot_id": s.id,
            "seconds": s.duration_sec,
            "characters": s.characters,
            "setting": s.setting,
            "action": s.action,
            "camera": s.camera,
            "lines": [f"{ln.speaker}: {ln.text}" for ln in s.lines],
            "sfx": s.sfx,
            "clip": "Ken Burns pan of the still (video failed)"
            if st.shots.get(s.id) == "FAILED"
            else "generated video",
        }
        for s in sb.shots
    ]
    parts = [
        f"Title: {sb.title}\nLogline: {sb.logline}",
        "Storyboard shots:\n" + json.dumps(rows, indent=1),
    ]
    clips_md = p.clips / "clips.md"
    if clips_md.exists():
        parts.append("What each clip actually says (transcripts):\n" + clips_md.read_text())
    edl = p.review / f"edl_v{st.reel_version}.json"
    if edl.exists():
        parts.append(f"Edit of reel v{st.reel_version}:\n" + edl.read_text())
    parts.append(f"Reviewer notes on reel v{st.reel_version}:\n{notes}")
    return "\n\n".join(parts)


class Reviewer:
    """Turns gate-3 notes into a ReviewPlan. Without Claude (dry run) it uses regex_plan."""

    def __init__(self, llm: LLMCall | None = None):
        self.llm = llm

    def plan(self, ctx: StepContext, notes: str) -> tuple[ReviewPlan, str, list[str]]:
        """Returns (plan, source 'claude' | 'regex', log)."""
        cfg = ctx.config
        sb = Storyboard.model_validate_json(ctx.paths.shots_json.read_text())
        ids = [s.id for s in sb.shots]
        rc = cfg.raw.get("reviewer", {}) or {}
        model = cfg.models.get("reviewer") or cfg.models.get("editor", "")
        prompt = build_prompt(ctx, sb, notes)
        cache = FileCache(ctx.paths.root / "_cache" / "review", suffix=".json")
        key = content_hash(model, SYSTEM + "\n\n" + prompt, [], {})
        log: list[str] = []
        if hit := cache.get(key):
            plan = ReviewPlan.model_validate_json(hit.read_text())
            log.append("same notes as before: reused the earlier plan, no cost")
            return plan, "claude", log
        check_budget(ctx.state, float(rc.get("est_cost_usd", 0.05)), cfg)
        try:
            res = (self.llm or call_claude)(
                SYSTEM, prompt, ReviewPlan.model_json_schema(), model, int(rc.get("max_turns", 4))
            )
        except StoryDirectorError as e:
            log.append(f"Claude call failed ({e}); matched 'shot N' in the notes instead")
            return regex_plan(notes, ids), "regex", log
        ctx.state.add_cost(
            "reviewer", f"review notes v{ctx.state.reel_version} ({model})", res.cost_usd
        )
        try:
            raw = ReviewPlan.model_validate(res.data or {})
        except ValueError as e:
            log.append(f"Claude's plan was not valid ({e}); matched 'shot N' in the notes instead")
            return regex_plan(notes, ids), "regex", log
        plan, fixes = normalize(raw, ids)
        log += fixes
        cache.put(key, plan.model_dump_json(indent=2).encode())
        return plan, "claude", log


def plan_md(version: int, notes: str, plan: ReviewPlan, source: str, est: float, log) -> str:
    lines = [
        f"# Revision for reel v{version}",
        "",
        f"Notes: {notes}",
        "",
        f"- Planned by: {'Claude' if source == 'claude' else 'shot numbers in the notes'}"
        + (f" ({plan.summary})" if plan.summary else ""),
        f"- Estimated cost: up to ${est:.2f} (cached work is free)",
        "",
        "## Shots",
        "",
    ]
    lines += [f"- {r.shot_id}: new {r.level} — {r.note}" for r in plan.shots] or [
        "- none: re-edit only"
    ]
    if plan.edit_note:
        lines += ["", f"Editor: {plan.edit_note}"]
    if log:
        lines += ["", "## Log", ""] + [f"- {x}" for x in log]
    return "\n".join(lines) + "\n"
