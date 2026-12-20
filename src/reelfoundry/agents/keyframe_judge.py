"""Claude looks at a shot's keyframe versions and picks the best one (Claude Agent SDK).

Images are sent as base64 content blocks in a streamed user message (Agent SDK docs,
2026-12: `query(prompt=<async iterable of user message dicts>)`). They are shrunk first:
the judge only needs to see likeness and composition, and smaller images cost fewer tokens.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from reelfoundry.agents.story_director import LLMResult, forward_stderr
from reelfoundry.models import Shot

JUDGE_MAX_PX = 1024  # longest side of each image sent to Claude


class JudgeError(RuntimeError):
    def __init__(self, msg: str, cost_usd: float = 0.0):
        super().__init__(msg)
        self.cost_usd = cost_usd  # what the failed call still cost (logged by the caller)


# (system, content_blocks, json_schema, model, max_turns) -> LLMResult. Injected in tests.
VisionCall = Callable[[str, list[dict], dict, str, int], LLMResult]

SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "version": {"type": "integer"},
                    "score": {"type": "integer", "minimum": 1, "maximum": 10},
                    "notes": {"type": "string"},
                },
                "required": ["version", "score", "notes"],
            },
        },
        "pick": {"type": "integer"},
        "reason": {"type": "string"},
    },
    "required": ["scores", "pick", "reason"],
}

SYSTEM = """You are the art director of an animated short, choosing keyframes.
You get the approved character sheet(s), the shot description and several versions of the
same 9:16 keyframe. Score each version 1-10 and pick the best one, judging in this order:
1. Character likeness: every character matches their sheet exactly (markings, colours,
   proportions, accessories). An off-model character is the worst fault.
2. The shot: the right characters (no extras, none missing), setting, action and camera.
3. Style: stylized 3D animation, not photorealistic.
4. Framing: vertical, subject in the middle third, clear space at top and bottom for captions.
5. Defects: text or watermarks, extra or missing limbs, melted details.
Keep notes short and concrete. `pick` is a version number from the list."""


@dataclass
class Verdict:
    pick: int  # 1-based version number
    scores: list[dict]
    reason: str
    cost_usd: float


def _image_block(path: Path) -> dict:
    from PIL import Image

    img = Image.open(path).convert("RGB")
    img.thumbnail((JUDGE_MAX_PX, JUDGE_MAX_PX))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    data = base64.b64encode(buf.getvalue()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}


def _text(t: str) -> dict:
    return {"type": "text", "text": t}


def build_content(shot: Shot, sheets: dict[str, Path], versions: list[Path]) -> list[dict]:
    blocks = [
        _text(
            f"Shot {shot.id}\nCharacters: {', '.join(shot.characters)}\n"
            f"Setting: {shot.setting}\nAction: {shot.action}\nCamera: {shot.camera}\n"
            f"Mood: {shot.mood}"
        )
    ]
    for name, path in sheets.items():
        blocks += [_text(f"Approved character sheet: {name}"), _image_block(path)]
    for i, path in enumerate(versions, 1):
        blocks += [_text(f"Version {i}"), _image_block(path)]
    blocks.append(_text(f"Score versions 1-{len(versions)} and pick the best."))
    return blocks


async def _acall(
    system: str, content: list[dict], schema: dict, model: str, max_turns: int
) -> LLMResult:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    opts = ClaudeAgentOptions(
        model=model,
        system_prompt=system,
        tools=[],  # looking only: no file/shell access
        setting_sources=[],
        skills=[],
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": schema},
        stderr=forward_stderr,
    )

    async def message():
        yield {
            "type": "user",
            "message": {"role": "user", "content": content},
            "parent_tool_use_id": None,
        }

    result: ResultMessage | None = None
    async for msg in query(prompt=message(), options=opts):
        if isinstance(msg, ResultMessage):
            result = msg
    if result is None:
        raise JudgeError("Claude returned no result")
    cost = result.total_cost_usd or 0.0
    if result.is_error:
        detail = "; ".join(result.errors or []) or result.subtype
        raise JudgeError(f"Claude judge call failed: {detail}", cost)
    data = result.structured_output
    if data is None and result.result:
        try:
            data = json.loads(result.result)
        except json.JSONDecodeError:
            data = None
    return LLMResult(data=data, cost_usd=cost)


def call_claude_vision(
    system: str, content: list[dict], schema: dict, model: str, max_turns: int
) -> LLMResult:
    return asyncio.run(_acall(system, content, schema, model, max_turns))


def judge(
    shot: Shot,
    sheets: dict[str, Path],
    versions: list[Path],
    model: str,
    max_turns: int,
    call: VisionCall | None = None,
) -> Verdict:
    call = call or call_claude_vision
    res = call(SYSTEM, build_content(shot, sheets, versions), SCHEMA, model, max_turns)
    data = res.data or {}
    pick = data.get("pick")
    if not isinstance(pick, int) or not 1 <= pick <= len(versions):
        raise JudgeError(f"judge returned an invalid pick: {pick!r}", res.cost_usd)
    return Verdict(pick, data.get("scores", []), str(data.get("reason", "")), res.cost_usd)
