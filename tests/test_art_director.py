import shutil
from dataclasses import replace

import pytest

from reelfoundry.agents import fake_agents
from reelfoundry.agents.art_director import ArtDirector, ArtDirectorError, sheet_prompt, style_text
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.fake import FakeStoryDirector
from reelfoundry.budget import BudgetExceeded
from reelfoundry.models import Stage
from reelfoundry.orchestrator import Orchestrator
from reelfoundry.providers.cache import content_hash
from reelfoundry.providers.gemini_image import (
    FakeImageProvider,
    GeminiImageProvider,
    ImageGenError,
)

from .conftest import ROOT

STORY = "bulldog-vs-cat"


@pytest.fixture
def lib(studio):
    """Copy the sample character library (descriptions + style guide, no sheets)."""
    src = ROOT / "studio" / "characters"
    dst = studio.paths(STORY).library
    for name in ("brutus", "pickles"):
        (dst / name).mkdir(parents=True)
        shutil.copy(src / name / "description.md", dst / name / "description.md")
    shutil.copy(src / "style_guide.md", dst / "style_guide.md")
    return dst


@pytest.fixture
def ctx(studio, config, lib):
    state = studio.load(STORY)
    c = StepContext(studio.paths(STORY), state, config)
    FakeStoryDirector().run(c)  # writes shots.json with Brutus + Pickles
    return c


def test_generates_sheet_per_new_character(ctx):
    fake = FakeImageProvider()
    assert ArtDirector(fake).run(ctx) is True
    assert {f.name for f in ctx.paths.characters.glob("*.png")} == {"brutus.png", "pickles.png"}
    assert len(fake.calls) == 2
    call = next(c for c in fake.calls if "Brutus" in c["prompt"])
    assert "brindle patch over the left eye" in call["prompt"]  # Look section
    assert "Not photorealistic" in call["prompt"]  # style guide
    assert "headroom for captions" not in call["prompt"]  # Framing section is for shots
    assert call["aspect_ratio"] == "16:9" and call["size"] == "2K"
    assert [e.agent for e in ctx.state.cost_log] == ["art_director", "art_director"]
    assert ctx.state.cost_usd == pytest.approx(2 * 0.0504)


def test_library_sheets_are_reused(ctx, lib):
    (lib / "brutus" / "sheet.png").write_bytes(b"png")
    fake = FakeImageProvider()
    assert ArtDirector(fake).run(ctx) is True
    assert len(fake.calls) == 1 and "Pickles" in fake.calls[0]["prompt"]

    (lib / "pickles" / "sheet.png").write_bytes(b"png")
    fake2 = FakeImageProvider()
    assert ArtDirector(fake2).run(ctx) is False  # nothing new → gate 2 skipped
    assert fake2.calls == []


def test_cache_hit_never_pays_twice(ctx):
    ArtDirector(FakeImageProvider()).run(ctx)
    spent = ctx.state.cost_usd
    shutil.rmtree(ctx.paths.characters)
    fake = FakeImageProvider()
    assert ArtDirector(fake).run(ctx) is True
    assert fake.calls == []  # served from studio/_cache/images
    assert ctx.state.cost_usd == spent
    assert (ctx.paths.characters / "brutus.png").exists()


def test_budget_guard_blocks_before_the_call(ctx):
    ctx.state.cost_usd = ctx.config.budget.budget_usd - 0.01
    fake = FakeImageProvider()
    with pytest.raises(BudgetExceeded):
        ArtDirector(fake).run(ctx)
    assert fake.calls == []


def test_feedback_and_previous_sheet_used_on_redo(ctx):
    ArtDirector(FakeImageProvider()).run(ctx)
    (ctx.paths.characters / "feedback.md").write_text("Make the brindle patch bigger\n")
    fake = FakeImageProvider()
    ArtDirector(fake).run(ctx)
    assert len(fake.calls) == 2  # feedback changes the prompt → new hash → regenerated
    call = next(c for c in fake.calls if "Brutus" in c["prompt"])
    assert "Make the brindle patch bigger" in call["prompt"]
    assert "previous version of this sheet" in call["prompt"]
    assert call["refs"][0].name == "brutus.png"


def test_user_reference_photos_are_passed(ctx, lib):
    refs = lib / "brutus" / "refs"
    refs.mkdir()
    for i in range(6):
        (refs / f"photo_{i}.jpg").write_bytes(b"jpg%d" % i)
    (refs / "notes.txt").write_text("ignored")
    fake = FakeImageProvider()
    ArtDirector(fake).run(ctx)
    call = next(c for c in fake.calls if "Brutus" in c["prompt"])
    assert [r.name for r in call["refs"]] == [f"photo_{i}.jpg" for i in range(4)]  # capped


def test_missing_description_fails_loudly(ctx, lib):
    shutil.rmtree(lib / "pickles")
    with pytest.raises(ArtDirectorError, match="pickles/description.md"):
        ArtDirector(FakeImageProvider()).run(ctx)


def test_hash_changes_with_reference_bytes(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"a")
    h1 = content_hash("m", "p", [ref], {"s": 1})
    assert h1 == content_hash("m", "p", [ref], {"s": 1})
    ref.write_bytes(b"b")
    assert content_hash("m", "p", [ref], {"s": 1}) != h1
    assert content_hash("m2", "p", [], {}) != content_hash("m", "p", [], {})


def test_style_text_and_prompt_without_style(tmp_path):
    assert style_text(tmp_path / "missing.md") == ""
    p = sheet_prompt("Rex", "Breed: beagle", "", "", False)
    assert "Rex" in p and "beagle" in p and "Style guide" not in p


def test_gate_2_flow_with_real_art_director(studio, config, lib):
    fake = FakeImageProvider()
    agents = replace(fake_agents(), character_artist=ArtDirector(fake))
    orch = Orchestrator(studio, config, agents)
    p = studio.paths(STORY)

    assert orch.run(STORY, dry_run=False).stage == Stage.STORYBOARD_READY
    st = orch.approve(STORY)
    assert st.stage == Stage.CHARACTERS_READY  # waits for gate 2
    assert st.cost_usd > 0 and len(fake.calls) == 2

    st = orch.reject(STORY, "Pickles needs a white chest")
    assert st.stage == Stage.CHARACTERS_READY and len(fake.calls) == 4

    orch.approve(STORY)
    assert (p.library / "brutus" / "sheet.png").exists()
    assert (p.library / "pickles" / "sheet.png").exists()


def test_gemini_provider_parses_interaction(tmp_path):
    import base64
    from types import SimpleNamespace

    ref = tmp_path / "r.jpg"
    ref.write_bytes(b"jpgbytes")
    sent = {}

    class Interactions:
        def create(self, **kw):
            sent.update(kw)
            img = SimpleNamespace(data=base64.b64encode(b"\x89PNGDATA").decode())
            return SimpleNamespace(output_image=img, status="completed", output_text=None)

    client = SimpleNamespace(interactions=Interactions())
    prov = GeminiImageProvider("model-from-config", client=client)
    assert prov.generate("hello", [ref], "9:16", "2K") == b"\x89PNGDATA"
    assert sent["model"] == "model-from-config"
    assert sent["response_format"] == {
        "type": "image", "aspect_ratio": "9:16", "image_size": "2K", "mime_type": "image/png"
    }  # fmt: skip
    assert sent["input"][0] == {"type": "text", "text": "hello"}
    assert sent["input"][1]["mime_type"] == "image/jpeg"
    assert base64.b64decode(sent["input"][1]["data"]) == b"jpgbytes"


def test_gemini_provider_reports_refusal():
    from types import SimpleNamespace

    class Interactions:
        def create(self, **kw):
            return SimpleNamespace(output_image=None, status="completed", output_text="I can't")

    prov = GeminiImageProvider("m", client=SimpleNamespace(interactions=Interactions()))
    with pytest.raises(ImageGenError, match="no image.*I can't"):
        prov.generate("x", [], "1:1", "1K")


def test_real_client_is_blocked_in_tests():
    with pytest.raises(AssertionError, match="real Gemini image call"):
        GeminiImageProvider("m").generate("x", [], "1:1", "1K")


def test_missing_api_key_gives_clear_error(monkeypatch):
    import importlib

    from reelfoundry.providers import gemini_image

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    real = importlib.reload(gemini_image)._make_client  # unpatched original
    importlib.reload(gemini_image)
    with pytest.raises(real.__globals__["ImageGenError"], match="GEMINI_API_KEY is not set"):
        real()


def test_non_png_response_is_converted():
    import io

    from PIL import Image

    from reelfoundry.providers.gemini_image import _as_png

    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, "JPEG")
    assert _as_png(buf.getvalue()).startswith(b"\x89PNG")


def test_progress_names_each_sheet_and_cached_ones_are_free(ctx):
    lines = []
    ctx.say = lines.append
    ArtDirector(FakeImageProvider()).run(ctx)
    assert lines == ["Sheet 1 of 2: Brutus", "Sheet 2 of 2: Pickles"]
    lines.clear()
    shutil.rmtree(ctx.paths.characters)
    ArtDirector(FakeImageProvider()).run(ctx)
    assert lines == ["Sheet 1 of 2: Brutus (cached, free)", "Sheet 2 of 2: Pickles (cached, free)"]
