"""Agent 2a — Art Director: one character sheet per new character (Gemini / Nano Banana).

Characters that already have `studio/characters/<slug>/sheet.png` are reused (no call, no
gate). New sheets go to `02_shots/<story>/characters/<slug>.png` and wait for gate 2;
`reel approve` promotes them into the library.

Every paid call goes through the budget guard and the content-hash cache, so re-running a
story (or another story with an identical prompt and references) never pays twice.
"""

from __future__ import annotations

import json
from pathlib import Path

from reelfoundry.agents.base import StepContext
from reelfoundry.agents.keyframe_judge import JudgeError, VisionCall, judge
from reelfoundry.agents.story_director import _COMMENT, _md_section, load_character
from reelfoundry.budget import check_budget
from reelfoundry.models import Shot, Storyboard, StoryState
from reelfoundry.providers.cache import FileCache, content_hash
from reelfoundry.providers.gemini_image import GeminiImageProvider, ImageProvider

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


class ArtDirectorError(RuntimeError):
    pass


def slugify(name: str) -> str:
    return name.strip().lower().replace(" ", "-")


SHEET_SECTIONS = ("Look", "Never")  # Framing is about 9:16 shots, not sheets
SHOT_SECTIONS = ("Look", "Framing", "Never")


def style_text(style_guide: Path, sections: tuple[str, ...] = SHEET_SECTIONS) -> str:
    """The named sections of style_guide.md, as plain text for an image prompt."""
    if not style_guide.exists():
        return ""
    text = _COMMENT.sub("", style_guide.read_text())
    parts = []
    for title, key in ((t, t.lower()) for t in sections):
        body = _md_section(text, key).strip()
        if body:
            parts.append(f"{title}:\n{body}")
    return "\n\n".join(parts)


def reference_photos(library: Path, slug: str, limit: int) -> list[Path]:
    """Optional user-supplied references in studio/characters/<slug>/refs/."""
    d = library / slug / "refs"
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.suffix.lower() in IMAGE_EXTS)[:limit]


def sheet_prompt(name: str, look: str, style: str, feedback: str, revising: bool) -> str:
    lines = [
        f"Character reference sheet for an animated short. Character: {name}.",
        f"Appearance (follow exactly): {look}",
        "",
        "Layout: one wide sheet on a plain light-grey background with even, neutral studio "
        "lighting. Top row: the same character full-body in front view, three-quarter view, "
        "side profile and back view, all the same scale. Bottom row: three head close-ups "
        "showing the expression range listed above.",
        "Keep every detail identical across all views: proportions, colours, markings, "
        "accessories. Only this one character; no props, no scenery.",
        "No text, labels, captions, arrows or watermarks anywhere in the image.",
    ]
    if style:
        lines += ["", "Style guide:", style]
    if revising:
        lines += [
            "",
            "The first reference image is the previous version of this sheet, which was "
            "rejected. Keep what works and fix what the notes below ask for.",
        ]
    if feedback:
        lines += ["", "Reviewer notes on the previous version (must be addressed):", feedback]
    lines += ["", "Any other reference images are photos or art of this same character."]
    return "\n".join(lines).strip()


class ArtDirector:
    """CharacterArtist: ensure a sheet per character; True if any new one needs approval."""

    def __init__(self, provider: ImageProvider | None = None):
        self.provider = provider

    def _provider(self, ctx: StepContext) -> ImageProvider:
        if self.provider is None:
            self.provider = GeminiImageProvider(ctx.config.models.get("image", ""))
        return self.provider

    def run(self, ctx: StepContext) -> bool:
        p, cfg = ctx.paths, ctx.config
        img_cfg = cfg.raw.get("images", {}) or {}
        aspect = str(img_cfg.get("sheet_aspect_ratio", "16:9"))
        size = str(img_cfg.get("sheet_size", "2K"))
        cost = float(img_cfg.get("cost_per_image_usd", 0.05))
        max_refs = int(img_cfg.get("max_character_refs", 4))

        sb = Storyboard.model_validate_json(p.shots_json.read_text())
        names = sorted({c for s in sb.shots for c in s.characters})
        style = style_text(p.library / "style_guide.md")
        fb_file = p.characters / "feedback.md"
        feedback = fb_file.read_text().strip() if fb_file.exists() else ""
        cache = FileCache(p.root / "_cache" / "images")

        new = False
        todo = [n for n in names if not (p.library / slugify(n) / "sheet.png").exists()]
        for i, name in enumerate(todo, 1):
            slug = slugify(name)
            info = load_character(p.library, name)
            if not info.found or not info.look:
                raise ArtDirectorError(
                    f"No Look section for {name}: add it to "
                    f"characters/{slug}/description.md before generating a sheet"
                )
            out = p.characters / f"{slug}.png"
            previous = out if (feedback and out.exists()) else None
            refs = ([previous] if previous else []) + reference_photos(
                p.library, slug, max_refs - (1 if previous else 0)
            )
            prompt = sheet_prompt(name, info.look, style, feedback, previous is not None)
            provider = self._provider(ctx)
            params = {"aspect_ratio": aspect, "image_size": size}
            key = content_hash(provider.model, prompt, refs, params)

            if cache.get(key):
                ctx.say(f"Sheet {i} of {len(todo)}: {name} (cached, free)")
                ctx.state.log(f"sheet {name}: cache hit, no cost")
            else:
                check_budget(ctx.state, cost, cfg)
                ctx.say(f"Sheet {i} of {len(todo)}: {name}")
                data = provider.generate(prompt, refs, aspect, size)
                cache.put(key, data)
                ctx.state.add_cost("art_director", f"sheet {name} ({provider.model} {size})", cost)
            cache.copy_to(key, out)
            new = True
        return new


# ---------- Agent 2b: shot keyframes ----------


def revision_notes(state: StoryState, shot_id: str) -> str:
    """Notes from the latest gate-3 rejection that named this shot ('' if none): the part
    that applies to this shot when the reviewer split them, else the whole notes."""
    for rev in reversed(state.revisions):
        if shot_id in rev.shots:
            return rev.shot_notes.get(shot_id) or rev.notes
    return ""


def keyframe_prompt(shot: Shot, style: str, notes: str, has_previous: bool, has_prev_shot: bool):
    lines = [
        f"Keyframe {shot.id} of a vertical 9:16 animated short: one single frame, full bleed.",
        shot.image_prompt,
        "",
        f"Setting: {shot.setting}",
        f"Action (show the key moment): {shot.action}",
        f"Camera: {shot.camera}",
        f"Mood: {shot.mood}",
        f"Characters in frame: {', '.join(shot.characters)}. No other characters.",
        "",
        "The first reference images are the approved character sheets, in this order: "
        f"{', '.join(shot.characters)}. Match each character to their sheet exactly: "
        "proportions, colours, markings and accessories. Show them in the pose and expression "
        "the action needs, not the sheet's poses.",
        "No text, captions, labels or watermarks anywhere in the image.",
    ]
    if style:
        lines += ["", "Style guide:", style]
    if has_previous:
        lines += [
            "",
            "The next reference image is the previous version of this keyframe, which was "
            "rejected. Keep what works and fix what the notes below ask for.",
        ]
    if notes:
        lines += ["", "Reviewer notes (must be addressed):", notes]
    if has_prev_shot:
        lines += [
            "",
            "The last reference image is the previous shot. If this shot is in the same place, "
            "match its environment, colours and lighting. Do not copy its composition or poses.",
        ]
    return "\n".join(lines).strip()


class KeyframeArtist:
    """ShotArtist: N versions of each shot's 9:16 keyframe; Claude picks the best one.

    Writes 02_shots/<story>/shot_XX.png (the pick), variants/shot_XX_vN.png (every version)
    and keyframes.md (Claude's scores and reasons). Gemini calls and Claude's verdicts are
    both cached by content hash, so re-running a story never pays twice.
    """

    def __init__(self, provider: ImageProvider | None = None, vision: VisionCall | None = None):
        self.provider = provider
        self.vision = vision

    def _provider(self, ctx: StepContext) -> ImageProvider:
        if self.provider is None:
            self.provider = GeminiImageProvider(ctx.config.models.get("image", ""))
        return self.provider

    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        p, cfg = ctx.paths, ctx.config
        ic = cfg.raw.get("images", {}) or {}
        size = str(ic.get("keyframe_size", "2K"))
        cost = float(ic.get("cost_per_image_usd", 0.05))
        n = max(1, int(ic.get("variants_per_shot", 1)))
        max_refs = int(ic.get("max_character_refs", 4))
        continuity = bool(ic.get("continuity_ref", True))
        use_judge = bool(ic.get("judge", True)) and n > 1
        judge_est = float(ic.get("judge_est_cost_usd", 0.05))
        judge_model = cfg.models.get("keyframe_judge") or cfg.models.get("story_director", "")
        aspect = "9:16"

        sb = Storyboard.model_validate_json(p.shots_json.read_text())
        order = [s.id for s in sb.shots]
        by_id = {s.id: s for s in sb.shots}
        style = style_text(p.library / "style_guide.md", SHOT_SECTIONS)
        images = FileCache(p.root / "_cache" / "images")
        verdicts = FileCache(p.root / "_cache" / "judge", suffix=".json")
        report_file = p.shots / "keyframes.json"
        report = json.loads(report_file.read_text()) if report_file.exists() else {}

        todo = sorted(shot_ids, key=order.index)
        for i, sid in enumerate(todo, 1):
            shot = by_id[sid]
            sheets = self._sheets(ctx, shot)
            if len(sheets) > max_refs:
                ctx.state.log(
                    f"{sid}: {len(sheets)} characters, sending the first {max_refs} sheets"
                )
            refs = list(sheets.values())[:max_refs]

            out = p.shots / f"{sid}.png"
            notes = revision_notes(ctx.state, sid)
            previous = out if (notes and out.exists()) else None
            if previous:
                refs.append(previous)
            idx = order.index(sid)
            prev_shot = p.shots / f"{order[idx - 1]}.png" if idx > 0 else None
            prev_shot = prev_shot if (continuity and prev_shot and prev_shot.exists()) else None
            if prev_shot:
                refs.append(prev_shot)
            prompt = keyframe_prompt(
                shot, style, notes, previous is not None, prev_shot is not None
            )

            provider = self._provider(ctx)
            keys = [
                content_hash(
                    provider.model,
                    prompt,
                    refs,
                    {"aspect_ratio": aspect, "image_size": size, "v": v},
                )
                for v in range(1, n + 1)
            ]
            uncached = sum(1 for k in keys if not images.get(k))
            check_budget(ctx.state, uncached * cost + (judge_est if use_judge else 0.0), cfg)

            versions = []
            for v, key in enumerate(keys, 1):
                where = f"Keyframe {i} of {len(todo)} ({sid})" + (f", version {v}" if n > 1 else "")
                if images.get(key):
                    ctx.say(f"{where} (cached, free)")
                    ctx.state.log(f"{sid} v{v}: cache hit, no cost")
                else:
                    ctx.say(where)
                    data = provider.generate(prompt, refs, aspect, size)
                    images.put(key, data)
                    ctx.state.add_cost(
                        "art_director", f"keyframe {sid} v{v} ({provider.model} {size})", cost
                    )
                versions.append(images.copy_to(key, p.shots / "variants" / f"{sid}_v{v}.png"))

            if use_judge:
                ctx.say(f"Claude picks the best version of {sid}")
            entry = self._pick(ctx, shot, sheets, versions, keys, verdicts, use_judge, judge_model)
            images.copy_to(keys[entry["pick"] - 1], out)
            report[sid] = entry
            ctx.state.log(f"{sid}: picked v{entry['pick']} of {n}")

        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(json.dumps(report, indent=2) + "\n")
        (p.shots / "keyframes.md").write_text(keyframes_md(report, order))

    def _sheets(self, ctx: StepContext, shot: Shot) -> dict[str, Path]:
        sheets = {}
        for name in shot.characters:
            sheet = ctx.paths.library / slugify(name) / "sheet.png"
            if not sheet.exists():
                raise ArtDirectorError(
                    f"{shot.id}: no approved sheet for {name} (characters/{slugify(name)}/"
                    "sheet.png). Approve the character sheets at gate 2 first."
                )
            sheets[name] = sheet
        return sheets

    def _pick(self, ctx, shot, sheets, versions, keys, verdicts, use_judge, model) -> dict:
        if not use_judge:
            return {"pick": 1, "reason": "one version, no judge", "scores": []}
        vkey = content_hash(model, "keyframe-judge", [*sheets.values(), *versions], {"ids": keys})
        if hit := verdicts.get(vkey):
            ctx.state.log(f"{shot.id}: judge cache hit, no cost")
            return json.loads(hit.read_text())
        max_turns = int((ctx.config.raw.get("story_director", {}) or {}).get("max_turns", 4))
        try:
            v = judge(shot, sheets, versions, model, max_turns, self.vision)
        except JudgeError as e:  # a failed pick never blocks the pipeline
            if e.cost_usd:
                ctx.state.add_cost("keyframe_judge", f"{shot.id} (failed)", e.cost_usd)
            ctx.state.log(f"{shot.id}: judge failed ({e}); using v1")
            return {"pick": 1, "reason": f"judge failed: {e}", "scores": []}
        ctx.state.add_cost("keyframe_judge", f"pick {shot.id} ({model})", v.cost_usd)
        entry = {"pick": v.pick, "reason": v.reason, "scores": v.scores}
        verdicts.put(vkey, json.dumps(entry).encode())
        return entry


def keyframes_md(report: dict, order: list[str]) -> str:
    lines = ["# Keyframes", "", "Every version is in `variants/`; the pick is `shot_XX.png`.", ""]
    for sid in (s for s in order if s in report):
        e = report[sid]
        lines += [f"## {sid}: picked v{e['pick']}", "", e.get("reason", "")]
        for sc in e.get("scores", []):
            lines.append(f"- v{sc.get('version')}: {sc.get('score')}/10 — {sc.get('notes', '')}")
        lines.append("")
    return "\n".join(lines)
