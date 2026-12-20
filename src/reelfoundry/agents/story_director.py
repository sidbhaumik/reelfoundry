"""Agent 1 — Story Director: brief.md → shots.json + storyboard.md, via Claude.

The model writes the creative content as structured JSON; code then enforces the hard rules
(verbatim character voices, "no background music", check_storyboard). The model chooses the
shot count and durations; `plan_durations()` is only passed along as a fallback suggestion.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ValidationError

from reelfoundry.agents.base import StepContext
from reelfoundry.agents.render import brief_questions_markdown, storyboard_markdown
from reelfoundry.brief import parse_brief
from reelfoundry.budget import check_budget
from reelfoundry.models import Brief, Storyboard
from reelfoundry.planning import check_storyboard, plan_durations, shot_range, wants_quick_cuts
from reelfoundry.studio import write_json

NO_MUSIC = "no background music"
_COMMENT = re.compile(r"<!--.*?-->", re.S)


class StoryDirectorError(RuntimeError):
    pass


class DirectorOutput(BaseModel):
    """What the model returns."""

    storyboard: Storyboard
    ambiguities: list[str] = []


@dataclass
class LLMResult:
    data: dict | None
    cost_usd: float


# (system, prompt, json_schema, model, max_turns) -> LLMResult. Injected in tests.
LLMCall = Callable[[str, str, dict, str, int], LLMResult]


# ---------- Claude Agent SDK call ----------

# The bundled Claude Code process prints this on every call when ANTHROPIC_API_KEY is set.
# The pipeline never uses claude.ai connectors, so it is noise; anything else passes through.
_QUIET = ("claude.ai connectors are disabled",)


def forward_stderr(line: str) -> None:
    if not any(q in line for q in _QUIET):
        print(line.rstrip("\n"), file=sys.stderr)


async def _acall(system: str, prompt: str, schema: dict, model: str, max_turns: int) -> LLMResult:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    opts = ClaudeAgentOptions(
        model=model,
        system_prompt=system,
        tools=[],  # pure generation: no file/shell access
        setting_sources=[],  # don't load project settings, hooks or CLAUDE.md
        skills=[],
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": schema},
        stderr=forward_stderr,
    )
    result: ResultMessage | None = None
    async for msg in query(prompt=prompt, options=opts):
        if isinstance(msg, ResultMessage):
            result = msg
    if result is None:
        raise StoryDirectorError("Claude returned no result")
    cost = result.total_cost_usd or 0.0
    if result.is_error:
        detail = "; ".join(result.errors or []) or result.subtype
        raise StoryDirectorError(f"Claude call failed: {detail}")
    data = result.structured_output
    if data is None and result.result:
        try:
            data = json.loads(result.result)
        except json.JSONDecodeError:
            data = None
    return LLMResult(data=data, cost_usd=cost)


def call_claude(system: str, prompt: str, schema: dict, model: str, max_turns: int) -> LLMResult:
    return asyncio.run(_acall(system, prompt, schema, model, max_turns))


# ---------- character library ----------


@dataclass
class CharacterInfo:
    name: str
    role: str
    brief_look: str
    look: str  # from description.md
    voice: str  # from description.md, copied verbatim into every SpokenLine
    found: bool


def _md_section(text: str, prefix: str) -> str:
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower().startswith(prefix)
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


def _bullets_text(block: str) -> str:
    """'- Key: value' bullets → 'Key: value; ...', dropping unfilled template items."""
    items = []
    for raw in block.splitlines():
        line = raw.strip()
        if not line.startswith("-"):
            continue
        line = line[1:].strip()
        if ":" in line:
            key, val = (x.strip() for x in line.split(":", 1))
            if not val:
                continue
            items.append(f"{key}: {val}")
        elif line:
            items.append(line)
    return "; ".join(items)


def load_character(library: Path, name: str, role: str = "", brief_look: str = "") -> CharacterInfo:
    path = library / name.strip().lower().replace(" ", "-") / "description.md"
    if not path.exists():
        return CharacterInfo(name, role, brief_look, "", "", found=False)
    text = _COMMENT.sub("", path.read_text())
    return CharacterInfo(
        name=name,
        role=role,
        brief_look=brief_look,
        look=_bullets_text(_md_section(text, "look")),
        voice=_bullets_text(_md_section(text, "voice")),
        found=True,
    )


# ---------- prompts ----------

SYSTEM = f"""You are the Story Director for short vertical (9:16) Instagram reels.
You turn a story brief into a shot-by-shot storyboard that downstream agents use to generate
keyframe images (image_prompt) and short video clips with native audio (motion_prompt).

Rules:
- You choose the number of shots and each shot's duration (whole seconds) within the given
  min/max; durations must add up EXACTLY to the reel length. Ids shot_01, shot_02... in order.
- One continuous camera setup per shot. A shot is a single uninterrupted take from one camera:
  one framing, optionally with one camera move (push-in, pan, tracking). Never write "cut to",
  "then cut", "quick cut", "whip pan to", "then back to", or a second framing ("..., then a
  close-up") inside a shot. If the story needs another angle, make it the next shot. The video
  model generates each shot as one clip, so an edit inside a shot cannot be rendered.
- Comedy or "quick cuts" tone: prefer short punchy shots (the given quick-cut range, usually
  3-5s); timing beats come from the cuts between shots.
- The hook lands in the first 2 seconds of shot_01: open on the most arresting image or
  action, with no slow establishing build-up. Fill shot_01's "hook" with one sentence saying
  what the viewer sees/hears in those first seconds; if shot_01 has a spoken line, the first
  one starts within that window. Leave "hook" null on every other shot.
- Every shot: concrete setting, action, camera (framing + movement), mood; image_prompt is a
  standalone still-frame description (characters by name + their look, setting, lighting,
  composition with headroom for captions); motion_prompt describes movement and sound for the
  video model and MUST end with "{NO_MUSIC}".
- Every shot lists sfx (at least one) and an ambience bed. Never add music anywhere.
- Spoken lines: write the words verbatim, a speaker that is one of the characters (or set
  narrator=true for voiceover), a delivery note, and start_sec ≥ the given padding. Keep speech
  under the given words-per-second limit for the usable shot time. Leave "voice" empty — code
  fills it from the character library.
- If the brief says no dialogue, write no spoken lines. Use caption for on-screen text only
  when the brief asks for it.
- Honour every "must have" and "avoid" item. Follow the style guide.
- beats: a short beat sheet (one sentence per beat).
- ambiguities: questions where the brief is unclear and you had to guess. Empty if none.
"""


def build_prompt(
    brief_text: str,
    brief: Brief,
    chars: list[CharacterInfo],
    style_guide: str,
    ctx: StepContext,
    feedback: str | None,
    previous: str | None,
) -> str:
    a, r = ctx.config.audio, ctx.config.reel
    lo, hi = shot_range(ctx.config, brief)
    quick = wants_quick_cuts(brief) and (lo, hi) != (r.min_clip_sec, r.max_clip_sec)
    suggestion = plan_durations(brief.length_sec, ctx.config, brief)
    parts = [
        "# Brief (brief.md)",
        _COMMENT.sub("", brief_text).strip(),
        "# Characters (from the character library)",
    ]
    for c in chars:
        parts.append(
            f"## {c.name} — {c.role or 'character'}\n"
            f"- In this brief: {c.brief_look or '—'}\n"
            f"- Look: {c.look or '(no library description)'}\n"
            f"- Voice: {c.voice or '(none given)'}"
        )
    parts += [
        "# Style guide",
        _COMMENT.sub("", style_guide).strip() or "(none)",
        "# Shot plan",
        f"Title: {brief.title}. Total exactly {brief.length_sec}s. You choose the shot count and "
        f"each duration: whole seconds, every shot {lo}-{hi}s"
        + (" (comedy / quick cuts: keep shots short and punchy)." if quick else "."),
        f"Fallback suggestion only (ignore it if the story wants a different rhythm): "
        f"{suggestion}.",
        f"Hook: lands within the first {r.hook_sec:g}s of shot_01.",
        f"Speech: start_sec ≥ {a.edge_padding_sec}s, end ≥ {a.edge_padding_sec}s before the cut, "
        f"at most {a.words_per_sec_max} words per second.",
    ]
    if feedback:
        parts += [
            "# Feedback on the previous version (rejected at review — address every point)",
            feedback.strip(),
        ]
        if previous:
            parts += ["# Previous storyboard (revise this)", previous]
    return "\n\n".join(parts)


def repair_prompt(base: str, data: dict | None, errors: list[str]) -> str:
    return (
        f"{base}\n\n# Your previous answer\n{json.dumps(data, ensure_ascii=False)}\n\n"
        "# It broke these rules — return a corrected, complete answer\n"
        + "\n".join(f"- {e}" for e in errors)
    )


# ---------- agent ----------


class StoryDirector:
    """Real Agent 1. `llm` is injectable so tests never touch the network."""

    def __init__(self, llm: LLMCall | None = None):
        self.llm = llm or call_claude

    def run(self, ctx: StepContext) -> bool:
        p = ctx.paths
        brief, problems = parse_brief(p.brief)
        if brief is None:
            (p.draft / "questions.md").write_text(brief_questions_markdown(problems))
            return False

        cfg = ctx.config
        sd_cfg = cfg.raw.get("story_director", {}) or {}
        model = cfg.models.get("story_director")
        if not model:
            raise StoryDirectorError("models.story_director missing in config/pipeline.yaml")
        est = float(sd_cfg.get("est_cost_usd", 0.25))
        max_turns = int(sd_cfg.get("max_turns", 4))

        chars = [load_character(p.library, c.name, c.role, c.look) for c in brief.characters]
        style = p.library / "style_guide.md"
        feedback_f = p.storyboard / "feedback.md"
        feedback = feedback_f.read_text() if feedback_f.exists() else None
        previous = p.shots_json.read_text() if feedback and p.shots_json.exists() else None

        base = build_prompt(
            p.brief.read_text(),
            brief,
            chars,
            style.read_text() if style.exists() else "",
            ctx,
            feedback,
            previous,
        )
        schema = DirectorOutput.model_json_schema()

        prompt, label = base, "storyboard"
        for attempt in (1, 2):
            check_budget(ctx.state, est, cfg)
            res = self.llm(SYSTEM, prompt, schema, model, max_turns)
            ctx.state.add_cost("story_director", label, res.cost_usd)
            out, errors = self._validate(res.data, brief, chars, ctx)
            if not errors:
                break
            if attempt == 2:
                raise StoryDirectorError(
                    "storyboard still breaks rules after one repair: " + "; ".join(errors)
                )
            ctx.state.log(f"storyboard repair needed: {'; '.join(errors)}")
            prompt, label = repair_prompt(base, res.data, errors), "storyboard repair"

        assert out is not None
        sb = out.storyboard
        questions = list(out.ambiguities)
        questions += [
            f"No studio/characters/{c.name.lower().replace(' ', '-')}/description.md for "
            f"{c.name} — look and voice taken from the brief only."
            for c in chars
            if not c.found
        ]
        p.storyboard.mkdir(parents=True, exist_ok=True)
        write_json(p.shots_json, sb.model_dump())
        (p.storyboard / "storyboard.md").write_text(storyboard_markdown(sb, questions))
        q = p.storyboard / "questions.md"
        if questions:
            q.write_text(
                "# Questions from the Story Director\n\nAnswer in feedback via "
                "`reel reject --notes`, or approve if the guesses are fine.\n\n"
                + "".join(f"- {x}\n" for x in questions)
            )
        elif q.exists():
            q.unlink()
        return True

    # ----- rule enforcement -----

    @staticmethod
    def _validate(
        data: dict | None,
        brief: Brief,
        chars: list[CharacterInfo],
        ctx: StepContext,
    ) -> tuple[DirectorOutput | None, list[str]]:
        if data is None:
            return None, ["no JSON object returned"]
        try:
            out = DirectorOutput.model_validate(data)
        except ValidationError as e:
            return None, [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]
        sb = out.storyboard
        sb.title = brief.title
        sb.total_sec = brief.length_sec
        voices = {c.name.lower(): c for c in chars}
        errors: list[str] = []

        for s in sb.shots:
            unknown = [n for n in s.characters if n.lower() not in voices]
            if unknown:
                errors.append(f"{s.id}: unknown characters {unknown}")
            if not s.sfx:
                errors.append(f"{s.id}: list at least one sound effect in sfx")
            if not (s.ambience or "").strip():
                errors.append(f"{s.id}: ambience is empty")
            mp = s.motion_prompt.rstrip().rstrip(".")
            if not mp.lower().endswith(NO_MUSIC):
                mp = f"{mp}. {NO_MUSIC.capitalize()}"
            s.motion_prompt = mp if mp.endswith(".") else mp + "."
            for ln in s.lines:
                c = voices.get(ln.speaker.lower())
                if c:
                    ln.speaker = c.name
                    ln.voice = c.voice  # verbatim from the library, never model-written
                elif not ln.narrator:
                    errors.append(f"{s.id}: speaker {ln.speaker!r} is not a character")
        errors += check_storyboard(sb, ctx.config, brief)
        return out, errors
