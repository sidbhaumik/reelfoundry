"""Fake agents for --dry-run: free, offline, produce placeholder files.

If ffmpeg is installed the placeholders are real (silent) video, so a dry run gives you a
watchable slideshow reel; otherwise they are tiny stub files.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

from reelfoundry.agents.base import AgentSet, StepContext
from reelfoundry.agents.render import brief_questions_markdown, storyboard_markdown
from reelfoundry.agents.social import SocialWriter
from reelfoundry.brief import parse_brief
from reelfoundry.models import Shot, SpokenLine, Storyboard
from reelfoundry.planning import check_storyboard, plan_durations
from reelfoundry.studio import write_json

PALETTE = ["#F4A261", "#2A9D8F", "#E76F51", "#264653", "#E9C46A", "#8AB17D", "#B56576"]


def _placeholder_png(path: Path, title: str, subtitle: str, idx: int, size=(540, 960)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, PALETTE[idx % len(PALETTE)])
    d = ImageDraw.Draw(img)
    d.text((30, size[1] // 2 - 40), title, fill="white")
    d.text((30, size[1] // 2), subtitle[:60], fill="white")
    img.save(path)


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


class FakeStoryDirector:
    def run(self, ctx: StepContext) -> bool:
        p = ctx.paths
        brief, problems = parse_brief(p.brief)
        if brief is None:
            (p.draft / "questions.md").write_text(brief_questions_markdown(problems))
            return False
        durations = plan_durations(brief.length_sec, ctx.config, brief)
        names = [c.name for c in brief.characters]
        shots = []
        for i, dur in enumerate(durations, start=1):
            lines = []
            if i == len(durations) and brief.dialogue:
                lines = [
                    SpokenLine(speaker=names[0], text="(placeholder line)", delivery="dry run")
                ]
            shots.append(
                Shot(
                    id=f"shot_{i:02d}",
                    duration_sec=dur,
                    characters=names,
                    setting="(dry run) setting",
                    action=f"(dry run) beat {i} of: {brief.story[:60]}",
                    camera="static medium",
                    mood=brief.tone or "neutral",
                    image_prompt=f"placeholder keyframe {i}",
                    motion_prompt=f"placeholder motion {i}",
                    lines=lines,
                    sfx=[],
                    ambience=None,
                    caption=None,
                    hook="(dry run) opening hook" if i == 1 else None,
                )
            )
        sb = Storyboard(
            title=brief.title,
            logline=f"(dry run) {brief.story[:100]}",
            total_sec=brief.length_sec,
            shots=shots,
        )
        errs = check_storyboard(sb, ctx.config, brief)
        if errs:
            raise ValueError("storyboard failed rules: " + "; ".join(errs))
        p.storyboard.mkdir(parents=True, exist_ok=True)
        write_json(p.shots_json, sb.model_dump())
        (p.storyboard / "storyboard.md").write_text(
            storyboard_markdown(sb, note="_DRY RUN placeholder storyboard._")
        )
        return True


class FakeCharacterArtist:
    def run(self, ctx: StepContext) -> bool:
        sb = Storyboard.model_validate_json(ctx.paths.shots_json.read_text())
        names = sorted({c for s in sb.shots for c in s.characters})
        new = False
        for i, name in enumerate(names):
            slug = name.lower().replace(" ", "-")
            if (ctx.paths.library / slug / "sheet.png").exists():
                continue
            _placeholder_png(ctx.paths.characters / f"{slug}.png", name, "character sheet", i)
            new = True
        return new


class FakeShotArtist:
    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        for sid in shot_ids:
            n = int(sid.split("_")[1])
            v = ctx.state.reel_version + 1
            _placeholder_png(ctx.paths.shots / f"{sid}.png", sid, f"keyframe (take for v{v})", n)


class FakeAnimator:
    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        sb = Storyboard.model_validate_json(ctx.paths.shots_json.read_text())
        dur = {s.id: s.duration_sec for s in sb.shots}
        ctx.paths.clips.mkdir(parents=True, exist_ok=True)
        ff = _ffmpeg()
        for sid in shot_ids:
            out = ctx.paths.clips / f"{sid}.mp4"
            if ff:
                subprocess.run(
                    [ff, "-y", "-loglevel", "error", "-loop", "1",
                     "-i", str(ctx.paths.shots / f"{sid}.png"),
                     "-t", str(dur[sid]), "-r", "30", "-pix_fmt", "yuv420p",
                     "-vf", "scale=540:960", "-c:v", "libx264", "-preset", "veryfast", str(out)],
                    check=True,
                )  # fmt: skip
            else:
                out.write_bytes(b"FAKE CLIP " + sid.encode())


class FakeEditor:
    def run(self, ctx: StepContext, version: int) -> None:
        sb = Storyboard.model_validate_json(ctx.paths.shots_json.read_text())
        ctx.paths.review.mkdir(parents=True, exist_ok=True)
        out = ctx.paths.review / f"reel_v{version}.mp4"
        clips = [ctx.paths.clips / f"{s.id}.mp4" for s in sb.shots]
        ff = _ffmpeg()
        if ff and all(c.read_bytes()[:9] != b"FAKE CLIP" for c in clips):
            lst = ctx.paths.review / f".concat_v{version}.txt"
            lst.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
            subprocess.run(
                [ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                 "-i", str(lst), "-c", "copy", str(out)],
                check=True,
            )  # fmt: skip
            lst.unlink()
        else:
            out.write_bytes(b"FAKE REEL v" + str(version).encode())
        write_json(
            ctx.paths.review / f"edl_v{version}.json",
            {"version": version, "clips": [c.name for c in clips], "dry_run": True},
        )


def fake_agents() -> AgentSet:
    return AgentSet(
        story_director=FakeStoryDirector(),
        character_artist=FakeCharacterArtist(),
        shot_artist=FakeShotArtist(),
        animator=FakeAnimator(),
        editor=FakeEditor(),
        social=SocialWriter(use_claude=False),  # free: caption from the storyboard
    )
