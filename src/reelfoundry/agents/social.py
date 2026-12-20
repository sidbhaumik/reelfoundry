"""Instagram-ready output, written when the final cut is approved (or by `reel post`).

Claude drafts the caption, hashtags, alt text and which shot makes the best cover; code
checks every limit (Instagram: 2,200 caption characters including hashtags, at most 5
hashtags since Dec 2025) and FFmpeg grabs the cover frame from the approved reel.
Writes 04_final_cut/<story>/post.md and cover.jpg. Never fails the approval: if Claude
can't be used (dry run, error, budget) a plain caption from the storyboard is written.
Posting stays manual.
"""

from __future__ import annotations

import json
import re

from PIL import Image
from pydantic import BaseModel, Field

from reelfoundry.agents import story_director as sd
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.story_director import LLMCall, LLMResult, StoryDirectorError
from reelfoundry.brief import parse_brief
from reelfoundry.budget import BudgetExceeded, check_budget
from reelfoundry.edit import placed
from reelfoundry.models import Edl, Storyboard
from reelfoundry.providers import ffmpeg
from reelfoundry.providers.cache import FileCache, content_hash

CAPTION_MAX = 2200  # Instagram, hashtags included
HASHTAGS_MAX = 5  # Instagram's cap since Dec 2025


def call_claude(system: str, prompt: str, schema: dict, model: str, max_turns: int) -> LLMResult:
    """Module-level hook (tests block or replace it)."""
    return sd.call_claude(system, prompt, schema, model, max_turns)


class PostDraft(BaseModel):
    """What Claude writes; code checks it."""

    caption: str = Field(
        description="The caption, WITHOUT hashtags. First line is the hook (under 100 "
        "characters). 1-3 short paragraphs, then one call to action that fits the goal."
    )
    hashtags: list[str] = Field(description="Specific, relevant hashtags, most relevant first")
    alt_text: str = Field(description="What a viewer sees, for screen readers, under 300 chars")
    cover_shot_id: str = Field(description='The shot whose frame makes the best cover, "shot_03"')
    cover_reason: str = Field("", description="One sentence: why that shot")


SYSTEM = f"""You write the Instagram post for a short vertical AI-animated reel that the
creator has just approved. Write like a person, not a brand: warm, specific, no clichés,
no "Check out", no "Don't forget to". The first line is a hook that makes people tap
"more": under 100 characters, about this story, without giving away its punchline.
Emoji only where they add something (at most 3). Hashtags go in the hashtags list, never in
the caption: at most {HASHTAGS_MAX} (Instagram's limit), specific to this story's subject,
genre and audience, no generic ones like #reels or #viral. Alt text says plainly who is on
screen and what happens. Pick the cover shot whose single frame would make a stranger stop
scrolling: a clear face and expression, the main characters, the setup rather than the
ending. Never claim the reel was filmed or drawn by hand."""


def build_prompt(sb: Storyboard, brief_bits: dict, reel_sec: float, notes: str) -> str:
    rows = [
        {
            "shot_id": s.id,
            "seconds": s.duration_sec,
            "characters": s.characters,
            "action": s.action,
            "lines": [f"{ln.speaker}: {ln.text}" for ln in s.lines],
            "caption": s.caption,
        }
        for s in sb.shots
    ]
    parts = [
        f"Title: {sb.title}\nLogline: {sb.logline}\nLength: {reel_sec:.0f} seconds",
        "From the brief:\n" + json.dumps(brief_bits, indent=1),
        "Shots:\n" + json.dumps(rows, indent=1),
    ]
    if notes:
        parts.append(f"The creator's notes on the last draft (must be followed):\n{notes}")
    return "\n\n".join(parts)


def _tag(raw: str) -> str:
    word = re.sub(r"[^\w]", "", raw.strip().lstrip("#"), flags=re.UNICODE)
    return f"#{word}" if word else ""


def normalize(d: PostDraft, shot_ids: list[str], max_tags: int) -> tuple[PostDraft, list[str]]:
    """Enforce Instagram's limits and a real cover shot. Returns the draft and what changed."""
    log: list[str] = []
    tags: list[str] = []
    for t in d.hashtags:
        tag = _tag(t)
        if tag and tag.lower() not in {x.lower() for x in tags}:
            tags.append(tag)
    if len(tags) > max_tags:
        log.append(f"kept the first {max_tags} of {len(tags)} hashtags")
        tags = tags[:max_tags]
    caption = re.sub(r"(?<!\w)#\w+", "", d.caption).strip()  # hashtags belong in the list
    caption = re.sub(r"[ \t]+\n", "\n", caption)
    room = CAPTION_MAX - len(" ".join(tags)) - 2
    if len(caption) > room:
        caption = caption[: room - 1].rstrip() + "…"
        log.append(f"caption cut to fit Instagram's {CAPTION_MAX} characters")
    cover = d.cover_shot_id if d.cover_shot_id in shot_ids else shot_ids[0]
    if cover != d.cover_shot_id:
        log.append(f"unknown cover shot {d.cover_shot_id!r}: used {cover}")
    out = d.model_copy(
        update={
            "caption": caption,
            "hashtags": tags,
            "alt_text": " ".join(d.alt_text.split())[:300],
            "cover_shot_id": cover,
        }
    )
    return out, log


def template_post(sb: Storyboard, genre: str, max_tags: int) -> PostDraft:
    """No Claude: a plain caption from the storyboard (dry runs and failures)."""
    words = [w for w in re.findall(r"[A-Za-z]+", genre) if len(w) > 2][:max_tags]
    return PostDraft(
        caption=f"{sb.title}\n\n{sb.logline}",
        hashtags=[f"#{w.lower()}" for w in words],
        alt_text=sb.logline,
        cover_shot_id=sb.shots[0].id,
        cover_reason="the opening shot; no Claude pick",
    )


def cover_time(ctx: StepContext, sb: Storyboard, shot_id: str) -> float:
    """Middle of the shot in the approved reel (from the edit list, else shot lengths)."""
    edl_file = ctx.paths.review / f"edl_v{ctx.state.reel_version}.json"
    try:
        edl = Edl.model_validate_json(edl_file.read_text())
        for p in placed(edl):
            if p.clip.shot_id == shot_id:
                return round(p.reel_start + p.duration / 2, 2)
    except (OSError, ValueError):
        pass
    t = 0.0
    for s in sb.shots:
        if s.id == shot_id:
            return round(t + s.duration_sec / 2, 2)
        t += s.duration_sec
    return 1.0


def post_md(d: PostDraft, source: str, cover: str | None, log: list[str]) -> str:
    tags = " ".join(d.hashtags)
    lines = [
        "# Instagram post",
        "",
        "## Caption (copy everything in this block)",
        "",
        "```text",
        d.caption + (f"\n\n{tags}" if tags else ""),
        "```",
        "",
        "## Alt text",
        "",
        d.alt_text,
        "",
        "## Cover",
        "",
        f"- {cover or 'no cover frame: the reel could not be read'}: frame from "
        f"{d.cover_shot_id}" + (f" ({d.cover_reason.rstrip('.')})" if d.cover_reason else ""),
        "- 1080×1920. The profile grid crops it to 4:5, so it keeps to the middle.",
        "",
        "## Before you post",
        "",
        "- Turn on Instagram's AI label: this reel is AI-generated.",
        "- Captions over about 125 characters are cut behind 'more': the first line counts.",
        "",
        f"Written by: {'Claude' if source == 'claude' else 'the storyboard (no Claude)'}"
        f" · {len(d.caption) + (len(tags) + 2 if tags else 0)} of {CAPTION_MAX} characters"
        f" · {len(d.hashtags)} of {HASHTAGS_MAX} hashtags",
    ]
    if log:
        lines += ["", "## Log", ""] + [f"- {x}" for x in log]
    return "\n".join(lines) + "\n"


class SocialWriter:
    """Writes post.md and cover.jpg into the final-cut folder. use_claude False: template."""

    def __init__(self, llm: LLMCall | None = None, use_claude: bool = True):
        self.llm = llm
        self.use_claude = use_claude

    def run(self, ctx: StepContext, notes: str = "") -> list[str]:
        cfg, p = ctx.config, ctx.paths
        sc = cfg.raw.get("social", {}) or {}
        max_tags = max(0, min(HASHTAGS_MAX, int(sc.get("max_hashtags", HASHTAGS_MAX))))
        sb = Storyboard.model_validate_json(p.shots_json.read_text())
        ids = [s.id for s in sb.shots]
        brief, _ = parse_brief(p.brief) if p.brief.exists() else (None, [])
        bits = (
            {k: getattr(brief, k) for k in ("genre", "goal", "tone")}
            if brief
            else {"genre": "", "goal": "", "tone": None}
        )
        reel = p.final / f"{ctx.state.story}.mp4"
        reel_sec = sum(s.duration_sec for s in sb.shots)
        log: list[str] = []
        draft, source = None, "template"
        if self.use_claude:
            draft, log = self._claude(ctx, sb, bits, reel_sec, notes)
            source = "claude" if draft else "template"
        if draft is None:
            draft = template_post(sb, bits.get("genre") or "", max_tags)
        draft, fixes = normalize(draft, ids, max_tags)
        log += fixes
        cover = p.final / "cover.jpg"
        try:
            at = cover_time(ctx, sb, draft.cover_shot_id)
            ffmpeg.run(ffmpeg.frame_cmd(ffmpeg.ffmpeg_bin(), reel, at, cover, 1080))
            with Image.open(cover) as im:  # a placeholder reel gives no real frame
                im.verify()
            cover_name = cover.name
        except (ffmpeg.FFmpegError, OSError) as e:
            log.append(f"cover frame skipped: {e}")
            cover.unlink(missing_ok=True)
            cover_name = None
        (p.final / "post.md").write_text(post_md(draft, source, cover_name, log))
        ctx.state.log(f"instagram post written ({source})")
        return log

    def _claude(self, ctx, sb, bits, reel_sec, notes) -> tuple[PostDraft | None, list[str]]:
        cfg = ctx.config
        sc = cfg.raw.get("social", {}) or {}
        model = cfg.models.get("social") or cfg.models.get("editor", "")
        prompt = build_prompt(sb, bits, reel_sec, notes)
        cache = FileCache(ctx.paths.root / "_cache" / "social", suffix=".json")
        key = content_hash(model, SYSTEM + "\n\n" + prompt, [], {})
        if hit := cache.get(key):
            return PostDraft.model_validate_json(hit.read_text()), ["same inputs: reused, no cost"]
        try:
            check_budget(ctx.state, float(sc.get("est_cost_usd", 0.02)), cfg)
            res = (self.llm or call_claude)(
                SYSTEM, prompt, PostDraft.model_json_schema(), model, int(sc.get("max_turns", 4))
            )
        except (StoryDirectorError, BudgetExceeded) as e:
            return None, [f"Claude not used ({e}): caption from the storyboard instead"]
        ctx.state.add_cost("social", f"instagram post ({model})", res.cost_usd)
        try:
            draft = PostDraft.model_validate(res.data or {})
        except ValueError as e:
            return None, [f"Claude's post was not valid ({e}): caption from the storyboard"]
        cache.put(key, draft.model_dump_json(indent=2).encode())
        return draft, []
