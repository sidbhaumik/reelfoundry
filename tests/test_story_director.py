import copy
import json

import pytest
from typer.testing import CliRunner

from reelfoundry.agents.base import StepContext
from reelfoundry.agents.story_director import (
    NO_MUSIC,
    LLMResult,
    StoryDirector,
    StoryDirectorError,
    load_character,
)
from reelfoundry.budget import BudgetExceeded
from reelfoundry.models import Stage, Storyboard

STORY = "bulldog-vs-cat"
BRUTUS_VOICE = "Gender / age feel: male, middle-aged; Accent: Southern US drawl; Texture: gravelly"

BRUTUS_MD = """# Brutus
## Look (fill in)
- Breed / size: American Bulldog, large
- Collar / accessories:
## Voice (copied into every prompt)
- Gender / age feel: male, middle-aged
- Accent: Southern US drawl
- Pitch and pace:
- Texture: gravelly
<!-- comment -->
"""
PICKLES_MD = """# Pickles
## Look
- Coat colour and markings: orange tabby
## Voice / sounds
- Non-speaking cat: smug mrrp
"""


def _shot(i: int, dur: int = 4, **kw) -> dict:
    s = {
        "id": f"shot_{i:02d}",
        "duration_sec": dur,
        "characters": ["Brutus", "Pickles"],
        "setting": "sunny suburban kitchen",
        "action": f"beat {i}",
        "camera": "medium, slow push-in",
        "mood": "sunny",
        "image_prompt": f"keyframe {i}",
        "motion_prompt": f"skids on hardwood {i}",
        "lines": [],
        "sfx": ["claws scrabbling"],
        "ambience": "quiet kitchen hum",
        "caption": None,
    }
    s.update(kw)
    return s


def good_output() -> dict:
    # model-chosen rhythm: 6 shots, uneven durations, all 3–5s (slapstick brief), sum 24
    durs = [3, 4, 5, 4, 3, 5]
    shots = [_shot(i, d) for i, d in enumerate(durs, start=1)]
    shots[0]["hook"] = "Brutus's eyes go huge at Pickles beside the treat jar."
    shots[-1]["caption"] = "Every. Single. Time."
    shots[1]["lines"] = [
        {"speaker": "brutus", "text": "No no no!", "delivery": "panicked", "voice": "made up"}
    ]
    return {
        "storyboard": {
            "title": "whatever the model said",
            "logline": "Brutus chases, Pickles wins.",
            "total_sec": 99,
            "beats": ["The spot", "The chase", "Pickles wins"],
            "shots": shots,
        },
        "ambiguities": ["Should the counter be marble or wood?"],
    }


class FakeLLM:
    def __init__(self, *responses, cost=0.05):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.cost = cost

    def __call__(self, system, prompt, schema, model, max_turns):
        self.calls.append({"system": system, "prompt": prompt, "model": model})
        return LLMResult(data=copy.deepcopy(self.responses.pop(0)), cost_usd=self.cost)


@pytest.fixture
def ctx(studio, config):
    lib = studio.paths(STORY).library
    for name, text in (("brutus", BRUTUS_MD), ("pickles", PICKLES_MD)):
        (lib / name).mkdir(parents=True)
        (lib / name / "description.md").write_text(text)
    (lib / "style_guide.md").write_text("Stylized 3D animated look.")
    state = studio.load(STORY)
    return StepContext(studio.paths(STORY), state, config)


def test_load_character_drops_empty_template_fields(ctx):
    c = load_character(ctx.paths.library, "Brutus")
    assert c.voice == BRUTUS_VOICE
    assert "accessories" not in c.look and "comment" not in c.voice
    assert load_character(ctx.paths.library, "Pickles").voice == "Non-speaking cat: smug mrrp"
    assert not load_character(ctx.paths.library, "Nobody").found


def test_valid_output_writes_storyboard(ctx):
    llm = FakeLLM(good_output())
    assert StoryDirector(llm).run(ctx) is True
    assert len(llm.calls) == 1
    assert llm.calls[0]["model"] == ctx.config.models["story_director"]
    prompt = llm.calls[0]["prompt"]
    assert "kitchen" in prompt and "Stylized 3D" in prompt
    assert "every shot 3-5s" in prompt and "quick cuts" in prompt
    assert "Fallback suggestion only" in prompt and "[4, 4, 4, 4, 4, 4]" in prompt
    assert "first 2s of shot_01" in prompt
    assert BRUTUS_VOICE.split(";")[0] in prompt
    system = llm.calls[0]["system"]
    assert "You choose the number of shots" in system and "EXACTLY the shot count" not in system
    assert "One continuous camera setup per shot" in system and '"cut to"' in system

    sb = Storyboard.model_validate_json(ctx.paths.shots_json.read_text())
    assert sb.title == "The Great Kitchen Chase" and sb.total_sec == 24
    assert [s.duration_sec for s in sb.shots] == [3, 4, 5, 4, 3, 5]  # model's choice kept
    line = sb.shots[1].lines[0]
    assert line.speaker == "Brutus"
    assert (
        line.voice == load_character(ctx.paths.library, "Brutus").voice
    )  # verbatim, not "made up"
    assert all(s.motion_prompt.lower().endswith(NO_MUSIC + ".") for s in sb.shots)

    md = (ctx.paths.storyboard / "storyboard.md").read_text()
    assert "**Hook" in md and "eyes go huge" in md
    assert "## Beat sheet" in md and "No no no!" in md and "Every. Single. Time." in md
    assert "marble or wood" in (ctx.paths.storyboard / "questions.md").read_text()
    assert ctx.state.cost_usd == pytest.approx(0.05)
    assert ctx.state.cost_log[0].agent == "story_director"


def test_repair_loop_fixes_rule_violations(ctx):
    bad = good_output()
    shots = bad["storyboard"]["shots"]
    shots[0]["duration_sec"] = 10  # too long for quick cuts, and total is now 31s
    shots[0]["hook"] = None
    shots[1]["camera"] = "Wide on Brutus, then cut to a close-up of the paws"
    shots[2]["sfx"] = []
    llm = FakeLLM(bad, good_output())
    assert StoryDirector(llm).run(ctx) is True
    assert len(llm.calls) == 2
    repair = llm.calls[1]["prompt"]
    assert "sum to 31s, expected 24s" in repair
    assert "shot_01: duration 10s outside 3-5s (comedy / quick cuts)" in repair
    assert "shot_01: hook is empty" in repair
    assert "shot_02: camera has a cut" in repair and "one continuous camera setup" in repair
    assert "shot_03: list at least one" in repair
    assert [c.item for c in ctx.state.cost_log] == ["storyboard", "storyboard repair"]


def test_repair_fails_loudly(ctx):
    bad = good_output()
    bad["storyboard"]["shots"][0]["lines"] = [{"speaker": "Bob", "text": "hi"}]
    llm = FakeLLM({"nonsense": True}, bad)
    with pytest.raises(StoryDirectorError, match="not a character"):
        StoryDirector(llm).run(ctx)
    assert len(llm.calls) == 2
    assert not ctx.paths.shots_json.exists()
    assert ctx.state.cost_usd == pytest.approx(0.10)


def test_feedback_and_previous_storyboard_in_prompt(ctx):
    StoryDirector(FakeLLM(good_output())).run(ctx)
    (ctx.paths.storyboard / "feedback.md").write_text("Make Pickles yawn in shot 3.\n")
    llm = FakeLLM(good_output())
    StoryDirector(llm).run(ctx)
    prompt = llm.calls[0]["prompt"]
    assert "Make Pickles yawn in shot 3." in prompt
    assert "Previous storyboard" in prompt and '"shot_01"' in prompt


def test_incomplete_brief_makes_no_llm_call(ctx):
    ctx.paths.brief.write_text("# Story Brief\n\n## Title *\nOnly a title\n")
    llm = FakeLLM()
    assert StoryDirector(llm).run(ctx) is False
    assert llm.calls == []
    assert "characters" in (ctx.paths.draft / "questions.md").read_text()


def test_budget_guard_blocks_call(ctx):
    ctx.state.cost_usd = ctx.config.budget.budget_usd
    llm = FakeLLM(good_output())
    with pytest.raises(BudgetExceeded):
        StoryDirector(llm).run(ctx)
    assert llm.calls == []


def test_cli_real_mode_reaches_gate_3(studio, config, monkeypatch):
    from reelfoundry.cli import app
    from reelfoundry.providers.gemini_image import FakeImageProvider
    from tests.conftest import ROOT

    test_lib = studio.paths(STORY).library
    for name, text in (("brutus", BRUTUS_MD), ("pickles", PICKLES_MD)):
        (test_lib / name).mkdir(parents=True)
        (test_lib / name / "description.md").write_text(text)
    monkeypatch.setattr(
        "reelfoundry.agents.story_director.call_claude", FakeLLM(good_output(), cost=0.07)
    )
    monkeypatch.setattr(
        "reelfoundry.agents.art_director.GeminiImageProvider",
        lambda model: FakeImageProvider(model=model),
    )
    monkeypatch.setattr(
        "reelfoundry.agents.keyframe_judge.call_claude_vision",
        lambda *a: LLMResult(data={"pick": 1, "reason": "ok", "scores": []}, cost_usd=0.01),
    )
    from reelfoundry.providers.video import FakeTranscriber, FakeVideoProvider

    monkeypatch.setattr(
        "reelfoundry.agents.animator.OmniVideoProvider",
        lambda model: FakeVideoProvider(model=model),
    )
    monkeypatch.setattr(
        "reelfoundry.agents.animator.GeminiTranscriber", lambda model: FakeTranscriber(model=model)
    )
    monkeypatch.setattr(  # unusable edit list twice → the default edit is rendered
        "reelfoundry.agents.editor.call_claude", lambda *a: LLMResult(data=None, cost_usd=0.01)
    )
    args = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    runner = CliRunner()

    r = runner.invoke(app, ["run", STORY, *args])
    assert r.exit_code == 0, r.output
    assert "STORYBOARD_READY" in r.output and "$0.07" in r.output

    r = runner.invoke(app, ["approve", STORY, "--yes", *args])
    assert r.exit_code == 0, r.output
    st = studio.load(STORY)
    assert st.stage == Stage.CHARACTERS_READY and "gate1_storyboard" in st.approvals
    assert not st.dry_run
    assert any(e.agent == "art_director" for e in st.cost_log)

    r = runner.invoke(app, ["approve", STORY, "--yes", *args])
    assert r.exit_code == 0, r.output
    st = studio.load(STORY)
    assert st.stage == Stage.IN_REVIEW and st.reel_version == 1
    assert all(v == "CLIP_DONE" for v in st.shots.values())
    review = studio.paths(STORY).review
    assert (review / "reel_v1.mp4").exists() and (review / "edl_v1.json").exists()
    assert "default" in (review / "review_v1.md").read_text()
    assert (studio.paths(STORY).shots / "shot_01.png").exists()
    assert (studio.paths(STORY).clips / "shot_01.mp4").exists()
    assert any(e.agent == "keyframe_judge" for e in st.cost_log)
    assert any(e.agent == "animator" for e in st.cost_log) and st.interactions
    assert (studio.paths(STORY).library / "brutus" / "sheet.png").exists()
    assert (
        json.loads(studio.paths(STORY).shots_json.read_text())["title"] == "The Great Kitchen Chase"
    )


def test_connector_warning_is_hidden(capsys):
    from reelfoundry.agents.story_director import forward_stderr

    forward_stderr("⚠ claude.ai connectors are disabled because ANTHROPIC_API_KEY is set\n")
    forward_stderr("real problem\n")
    err = capsys.readouterr().err
    assert "connectors" not in err and "real problem" in err
