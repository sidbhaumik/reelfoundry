"""Agent 2a — Art Director: one character sheet per new character (Gemini / Nano Banana).

Characters that already have `studio/characters/<slug>/sheet.png` are reused (no call, no
gate). New sheets go to `02_shots/<story>/characters/<slug>.png` and wait for gate 2;
`reel approve` promotes them into the library.

Every paid call goes through the budget guard and the content-hash cache, so re-running a
story (or another story with an identical prompt and references) never pays twice.
"""

from __future__ import annotations

from pathlib import Path

from reelforge.agents.base import StepContext
from reelforge.agents.story_director import _COMMENT, _md_section, load_character
from reelforge.budget import check_budget
from reelforge.models import Storyboard
from reelforge.providers.cache import FileCache, content_hash
from reelforge.providers.gemini_image import GeminiImageProvider, ImageProvider

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


class ArtDirectorError(RuntimeError):
    pass


def slugify(name: str) -> str:
    return name.strip().lower().replace(" ", "-")


def style_text(style_guide: Path) -> str:
    """The style guide's Look and Never sections (Framing is about 9:16 shots, not sheets)."""
    if not style_guide.exists():
        return ""
    text = _COMMENT.sub("", style_guide.read_text())
    parts = []
    for title, key in (("Look", "look"), ("Never", "never")):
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
        for name in names:
            slug = slugify(name)
            if (p.library / slug / "sheet.png").exists():
                continue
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
                ctx.state.log(f"sheet {name}: cache hit, no cost")
            else:
                check_budget(ctx.state, cost, cfg)
                data = provider.generate(prompt, refs, aspect, size)
                cache.put(key, data)
                ctx.state.add_cost("art_director", f"sheet {name} ({provider.model} {size})", cost)
            cache.copy_to(key, out)
            new = True
        return new
