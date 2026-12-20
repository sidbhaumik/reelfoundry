import io
import json
import shutil

import pytest
from PIL import Image

from reelfoundry.agents.art_director import ArtDirectorError, KeyframeArtist, keyframe_prompt
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.fake import FakeStoryDirector
from reelfoundry.agents.keyframe_judge import build_content
from reelfoundry.agents.story_director import LLMResult
from reelfoundry.budget import BudgetExceeded
from reelfoundry.models import Revision, Storyboard
from reelfoundry.providers.gemini_image import FakeImageProvider

from .conftest import ROOT

STORY = "bulldog-vs-cat"


def _png(color=(200, 100, 50), size=(64, 36)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


class FakeVision:
    def __init__(self, pick=2, cost=0.03, data=None):
        self.pick, self.cost, self.data = pick, cost, data
        self.calls = []

    def __call__(self, system, content, schema, model, max_turns):
        self.calls.append({"system": system, "content": content, "model": model})
        data = self.data or {
            "pick": self.pick,
            "reason": "best likeness",
            "scores": [
                {"version": 1, "score": 6, "notes": "collar missing"},
                {"version": 2, "score": 9, "notes": "on model"},
            ],
        }
        return LLMResult(data=data, cost_usd=self.cost)


@pytest.fixture
def ctx(studio, config):
    src = ROOT / "studio" / "characters"
    lib = studio.paths(STORY).library
    for i, name in enumerate(("brutus", "pickles")):
        (lib / name).mkdir(parents=True)
        shutil.copy(src / name / "description.md", lib / name / "description.md")
        (lib / name / "sheet.png").write_bytes(_png((40 + i * 100, 80, 120)))
    shutil.copy(src / "style_guide.md", lib / "style_guide.md")
    state = studio.load(STORY)
    c = StepContext(studio.paths(STORY), state, config)
    FakeStoryDirector().run(c)
    return c


def _shots(ctx):
    return Storyboard.model_validate_json(ctx.paths.shots_json.read_text()).shots


def test_versions_refs_and_pick(ctx):
    shot = _shots(ctx)[0]
    img, vision = FakeImageProvider(), FakeVision(pick=2)
    KeyframeArtist(img, vision).run(ctx, [shot.id])

    n = ctx.config.raw["images"]["variants_per_shot"]
    assert len(img.calls) == n
    call = img.calls[0]
    assert call["aspect_ratio"] == "9:16" and call["size"] == "2K"
    lib = ctx.paths.library
    expected = [lib / c.lower() / "sheet.png" for c in shot.characters]
    assert call["refs"] == expected  # sheets only: first shot has no previous shot
    assert "headroom for captions" in call["prompt"]  # style guide Framing section
    assert shot.image_prompt in call["prompt"]

    out = ctx.paths.shots / f"{shot.id}.png"
    picked = ctx.paths.shots / "variants" / f"{shot.id}_v2.png"
    assert out.read_bytes() == picked.read_bytes()
    assert len(list((ctx.paths.shots / "variants").glob("*.png"))) == n
    md = (ctx.paths.shots / "keyframes.md").read_text()
    assert f"{shot.id}: picked v2" in md and "collar missing" in md

    agents = [e.agent for e in ctx.state.cost_log]
    assert agents.count("art_director") == n and agents.count("keyframe_judge") == 1
    assert ctx.state.cost_usd == pytest.approx(n * 0.0504 + 0.03)


def test_judge_sees_sheets_then_versions(ctx):
    shot = _shots(ctx)[0]
    sheets = {c: ctx.paths.library / c.lower() / "sheet.png" for c in shot.characters}
    versions = [sheets[shot.characters[0]]] * 2
    blocks = build_content(shot, sheets, versions)
    texts = [b["text"] for b in blocks if b["type"] == "text"]
    assert texts[1].startswith("Approved character sheet") and "Version 2" in texts
    assert sum(b["type"] == "image" for b in blocks) == len(sheets) + 2
    img = next(b for b in blocks if b["type"] == "image")
    assert img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/png"


def test_previous_shot_is_continuity_ref(ctx):
    shots = _shots(ctx)
    img = FakeImageProvider()
    KeyframeArtist(img, FakeVision()).run(ctx, [shots[0].id, shots[1].id])
    second = [c for c in img.calls if shots[1].image_prompt in c["prompt"]][0]
    assert second["refs"][-1] == ctx.paths.shots / f"{shots[0].id}.png"
    assert "previous shot" in second["prompt"]


def test_rerun_is_free(ctx):
    sid = _shots(ctx)[0].id
    KeyframeArtist(FakeImageProvider(), FakeVision()).run(ctx, [sid])
    spent = ctx.state.cost_usd
    img, vision = FakeImageProvider(), FakeVision()
    KeyframeArtist(img, vision).run(ctx, [sid])
    assert img.calls == [] and vision.calls == []  # images and verdict both cached
    assert ctx.state.cost_usd == spent


def test_judge_failure_falls_back_to_v1(ctx):
    sid = _shots(ctx)[0].id
    vision = FakeVision(data={"pick": 7, "reason": "?", "scores": []}, cost=0.02)
    KeyframeArtist(FakeImageProvider(), vision).run(ctx, [sid])
    assert (ctx.paths.shots / f"{sid}.png").read_bytes() == (
        ctx.paths.shots / "variants" / f"{sid}_v1.png"
    ).read_bytes()
    assert (
        "judge failed"
        in json.loads((ctx.paths.shots / "keyframes.json").read_text())[sid]["reason"]
    )
    assert any(e.agent == "keyframe_judge" and e.usd == 0.02 for e in ctx.state.cost_log)


def test_single_version_skips_judge(ctx):
    ctx.config.raw["images"]["variants_per_shot"] = 1
    sid = _shots(ctx)[0].id
    img, vision = FakeImageProvider(), FakeVision()
    KeyframeArtist(img, vision).run(ctx, [sid])
    assert len(img.calls) == 1 and vision.calls == []


def test_redo_uses_notes_and_previous_keyframe(ctx):
    sid = _shots(ctx)[0].id
    KeyframeArtist(FakeImageProvider(), FakeVision()).run(ctx, [sid])
    ctx.state.revisions.append(
        Revision(notes="shot 1: Brutus needs his red collar", shots=[sid], version=2)
    )
    img = FakeImageProvider()
    KeyframeArtist(img, FakeVision()).run(ctx, [sid])
    assert img.calls, "a redo must not be served from the cache"
    assert "Brutus needs his red collar" in img.calls[0]["prompt"]
    assert ctx.paths.shots / f"{sid}.png" in img.calls[0]["refs"]


def test_reference_limit(ctx):
    ctx.config.raw["images"]["max_character_refs"] = 1
    shot = next(s for s in _shots(ctx) if len(s.characters) > 1)
    img = FakeImageProvider()
    KeyframeArtist(img, FakeVision()).run(ctx, [shot.id])
    sheets = [r for r in img.calls[0]["refs"] if r.name == "sheet.png"]
    assert len(sheets) == 1


def test_missing_sheet_is_an_error(ctx):
    (ctx.paths.library / "pickles" / "sheet.png").unlink()
    shot = next(s for s in _shots(ctx) if "Pickles" in s.characters)
    img = FakeImageProvider()
    with pytest.raises(ArtDirectorError, match="Pickles"):
        KeyframeArtist(img, FakeVision()).run(ctx, [shot.id])
    assert img.calls == []


def test_budget_guard_blocks_before_any_call(ctx):
    ctx.state.cost_usd = ctx.config.budget.budget_usd - 0.01
    img, vision = FakeImageProvider(), FakeVision()
    with pytest.raises(BudgetExceeded):
        KeyframeArtist(img, vision).run(ctx, [_shots(ctx)[0].id])
    assert img.calls == [] and vision.calls == []


def test_prompt_mentions_only_the_refs_sent():
    shot = Storyboard.model_validate_json(
        (ROOT / "studio/01_polished_storyboard/bulldog-vs-cat/shots.json").read_text()
    ).shots[0]
    p = keyframe_prompt(shot, "", "", has_previous=False, has_prev_shot=False)
    assert "previous version" not in p and "previous shot" not in p
    assert "No other characters" in p
