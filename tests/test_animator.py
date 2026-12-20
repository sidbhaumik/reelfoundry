import base64
import io
import json
import shutil
from types import SimpleNamespace

import pytest
from PIL import Image
from typer.testing import CliRunner

from reelfoundry.agents.animator import (
    NO_MUSIC,
    Animator,
    AnimatorError,
    match_score,
    retry_schedule,
    spoken_text,
    video_prompt,
    voiced_lines,
)
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.fake import FakeStoryDirector
from reelfoundry.budget import BudgetExceeded
from reelfoundry.models import Shot, SpokenLine, Storyboard
from reelfoundry.providers import ffmpeg
from reelfoundry.providers.video import (
    FakeTranscriber,
    FakeVideoProvider,
    OmniVideoProvider,
    VideoBlocked,
    VideoQuotaError,
)

from .conftest import ROOT

STORY = "bulldog-vs-cat"


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (36, 64), (90, 60, 30)).save(buf, "PNG")
    return buf.getvalue()


def _shot(**kw) -> Shot:
    base = dict(
        id="shot_02",
        duration_sec=4,
        characters=["Brutus"],
        setting="Kitchen",
        action="Brutus charges at the camera.",
        camera="Low tracking shot",
        mood="Heroic",
        image_prompt="Brutus charging.",
        motion_prompt="Brutus charges, paws pounding. No background music.",
        lines=[
            SpokenLine(
                speaker="Brutus",
                text="Not on MY counter!",
                delivery="loud",
                voice="deep Southern drawl",
            ),
            SpokenLine(speaker="Narrator", text="He was wrong.", narrator=True, start_sec=2.5),
        ],
        sfx=["Pounding paws"],
        ambience="Fridge hum",
    )
    return Shot(**(base | kw))


@pytest.fixture
def ctx(studio, config):
    """Sample story with shots.json, sheets in the library and a keyframe per shot."""
    src = ROOT / "studio" / "characters"
    lib = studio.paths(STORY).library
    for name in ("brutus", "pickles"):
        (lib / name).mkdir(parents=True)
        shutil.copy(src / name / "description.md", lib / name / "description.md")
        (lib / name / "sheet.png").write_bytes(_png())
    shutil.copy(src / "style_guide.md", lib / "style_guide.md")
    state = studio.load(STORY)
    c = StepContext(studio.paths(STORY), state, config)
    FakeStoryDirector().run(c)
    sb = Storyboard.model_validate_json(c.paths.shots_json.read_text())
    for s in sb.shots:
        c.paths.shots.mkdir(parents=True, exist_ok=True)
        (c.paths.shots / f"{s.id}.png").write_bytes(_png())
    state.shots = {s.id: "IMAGE_DONE" for s in sb.shots}
    return c


def _shots(ctx):
    return Storyboard.model_validate_json(ctx.paths.shots_json.read_text()).shots


def _with_lines(ctx):
    return next(s for s in _shots(ctx) if s.lines)


def _silent(ctx):
    return next(s for s in _shots(ctx) if not s.lines)


# ---------- prompt ----------


def test_prompt_native_has_exact_lines_voice_sfx_and_no_music():
    p = video_prompt(_shot(), "native", ["Brutus"], "Look:\n- stylized 3D")
    assert '"Not on my counter!"' in p and "deep Southern drawl" in p and "Delivery: loud" in p
    assert "Stress the word 'my'" in p and "MY" not in p  # caps were spelled out as letters
    assert "Narrator (voice-over, off screen)" in p
    assert "Pounding paws" in p and "Fridge hum" in p and p.count(NO_MUSIC) == 1
    assert "first image is the opening frame" in p and "reference sheets for Brutus" in p
    assert "stylized 3D" in p  # style guide goes with every video call


def test_prompt_modes():
    shot = _shot()
    hybrid = video_prompt(shot, "hybrid", ["Brutus"], "")
    assert "Not on my counter!" in hybrid and "He was wrong." not in hybrid
    eleven = video_prompt(shot, "elevenlabs", ["Brutus"], "")
    assert "counter" not in eleven and "No dialogue, speech or voice-over." in eleven
    assert voiced_lines(shot, "elevenlabs") == []


def test_softened_prompt_differs():
    shot = _shot()
    assert video_prompt(shot, "native", [], "", 0) != video_prompt(shot, "native", [], "", 1)
    assert "nobody gets hurt" in video_prompt(shot, "native", [], "", 2)


def test_match_score():
    assert match_score("Not on MY counter!", "not on my counter") == 1.0
    assert match_score("Not on MY counter!", "not my counter") < 1.0
    assert match_score("Not on MY counter!", "") == 0.0


# ---------- animator ----------


def test_silent_shot_one_take_with_refs(ctx):
    shot = _silent(ctx)
    video = FakeVideoProvider()
    Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    assert len(video.calls) == 1
    call = video.calls[0]
    assert call["first_frame"] == ctx.paths.shots / f"{shot.id}.png"
    assert call["refs"] == [ctx.paths.library / c.lower() / "sheet.png" for c in shot.characters]
    assert call["aspect_ratio"] == "9:16" and call["duration"] == shot.duration_sec
    assert call["resolution"] == "720p"
    assert (ctx.paths.clips / f"{shot.id}.mp4").read_bytes() == b"FAKE MP4 1"
    assert ctx.state.interactions[shot.id] == "v1_fake_1"
    assert ctx.state.cost_usd == pytest.approx(0.07 * shot.duration_sec)


def test_dialogue_takes_picked_by_transcript(ctx):
    shot = _with_lines(ctx)
    line = shot.lines[0].text
    video = FakeVideoProvider()
    tr = FakeTranscriber(texts=["something else entirely", line])
    Animator(video, tr).run(ctx, [shot.id])
    n = ctx.config.raw["video"]["dialogue_variants"]
    assert len(video.calls) == n and len(tr.calls) == n
    assert (ctx.paths.clips / f"{shot.id}.mp4").read_bytes() == b"FAKE MP4 2"  # better match
    assert ctx.state.interactions[shot.id] == "v1_fake_2"
    md = (ctx.paths.clips / "clips.md").read_text()
    assert f"{shot.id}: take 2" in md and "script match 100%" in md
    assert len(list((ctx.paths.clips / "variants").glob(f"{shot.id}_t*.mp4"))) == n


def test_tie_goes_to_less_softened_take(ctx):
    shot = _with_lines(ctx)
    line = shot.lines[0].text
    video = FakeVideoProvider(block=2)  # take 1 only passes softened; take 2 passes at once
    Animator(video, FakeTranscriber(texts=[line, line])).run(ctx, [shot.id])
    report = json.loads((ctx.paths.clips / "clips.json").read_text())[shot.id]
    assert report["takes"][0]["softened"] == 1 and "softened" not in report["takes"][1]
    assert report["pick"] == 2


def test_rerun_is_free(ctx):
    shot = _with_lines(ctx)
    Animator(FakeVideoProvider(), FakeTranscriber(texts=["a", "b"])).run(ctx, [shot.id])
    spent = ctx.state.cost_usd
    video, tr = FakeVideoProvider(), FakeTranscriber()
    Animator(video, tr).run(ctx, [shot.id])
    assert video.calls == [] and tr.calls == []  # clips and transcripts cached
    assert ctx.state.cost_usd == spent


def test_spoken_text_lowercases_emphasis():
    assert spoken_text("Not on MY counter!") == ("Not on my counter!", ["my"])
    assert spoken_text("I DON'T care, OK?") == ("I don't care, ok?", ["don't", "ok"])
    assert spoken_text("Plain line.") == ("Plain line.", [])


def test_retry_schedule():
    assert retry_schedule({}) == [0, 0, 1, 2]
    assert retry_schedule({"same_prompt_retries": 0, "max_retries": 1}) == [0, 1]


def test_blocked_retries_same_prompt_first(ctx):
    shot = _silent(ctx)
    video = FakeVideoProvider(block=1)
    Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    assert len(video.calls) == 2
    assert video.calls[1]["prompt"] == video.calls[0]["prompt"]  # unchanged on the 1st retry


def test_blocked_then_softened_retry(ctx):
    shot = _silent(ctx)
    video = FakeVideoProvider(block=2)
    Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    assert len(video.calls) == 3
    assert "nobody gets hurt" in video.calls[2]["prompt"]
    assert ctx.state.shots[shot.id] == "IMAGE_DONE"  # not FAILED
    # the softened take is cached: a re-run pays nothing, not even for attempt 1
    again = FakeVideoProvider()
    Animator(again, FakeTranscriber()).run(ctx, [shot.id])
    assert again.calls == []


def test_all_attempts_fail_falls_back_to_ken_burns(ctx):
    shot = _silent(ctx)
    video = FakeVideoProvider(block=99)
    Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    vc = ctx.config.raw["video"]
    assert len(video.calls) == 1 + vc["same_prompt_retries"] + vc["max_retries"]
    assert (ctx.paths.clips / f"{shot.id}.mp4").read_bytes() == b"FAKE KEN BURNS"
    assert ctx.state.shots[shot.id] == "FAILED"
    assert ctx.state.cost_usd == 0  # failed attempts are not logged as cost
    assert "Ken Burns" in (ctx.paths.clips / "clips.md").read_text()


def test_quota_error_stops_without_fallback(ctx):
    class Quota(FakeVideoProvider):
        def generate(self, *a, **k):
            raise VideoQuotaError("429 Free Tier")

    shot = _silent(ctx)
    with pytest.raises(VideoQuotaError):
        Animator(Quota(), FakeTranscriber()).run(ctx, [shot.id])
    assert not (ctx.paths.clips / f"{shot.id}.mp4").exists()


def test_transcript_failure_keeps_take_1(ctx):
    from reelfoundry.providers.video import VideoGenError

    class Broken(FakeTranscriber):
        def transcribe(self, clip):
            raise VideoGenError("no")

    shot = _with_lines(ctx)
    Animator(FakeVideoProvider(), Broken()).run(ctx, [shot.id])
    assert (ctx.paths.clips / f"{shot.id}.mp4").read_bytes() == b"FAKE MP4 1"


def test_elevenlabs_mode_one_take_no_speech(ctx):
    ctx.config.audio.mode = "elevenlabs"
    shot = _with_lines(ctx)
    video = FakeVideoProvider()
    Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    assert len(video.calls) == 1 and shot.lines[0].text not in video.calls[0]["prompt"]


def test_missing_keyframe_is_an_error(ctx):
    shot = _silent(ctx)
    (ctx.paths.shots / f"{shot.id}.png").unlink()
    video = FakeVideoProvider()
    with pytest.raises(AnimatorError, match="no keyframe"):
        Animator(video, FakeTranscriber()).run(ctx, [shot.id])
    assert video.calls == []


def test_budget_guard_blocks_before_any_call(ctx):
    ctx.state.cost_usd = ctx.config.budget.budget_usd - 0.01
    video = FakeVideoProvider()
    with pytest.raises(BudgetExceeded):
        Animator(video, FakeTranscriber()).run(ctx, [_silent(ctx).id])
    assert video.calls == []


def test_orchestrator_keeps_failed_status(ctx, studio, config):
    from reelfoundry.agents import fake_agents
    from reelfoundry.models import Stage
    from reelfoundry.orchestrator import Orchestrator

    agents = fake_agents()
    agents.animator = Animator(FakeVideoProvider(block=999), FakeTranscriber())
    ctx.state.stage = Stage.SHOTS_READY
    ctx.state.dry_run = False
    studio.save(ctx.state)
    st = Orchestrator(studio, config, agents).run(STORY)
    assert st.stage == Stage.IN_REVIEW
    assert set(st.shots.values()) == {"FAILED"}


# ---------- providers ----------


def test_omni_provider_request_and_parse(tmp_path):
    frame, sheet = tmp_path / "f.png", tmp_path / "s.png"
    frame.write_bytes(_png())
    sheet.write_bytes(_png())
    seen = {}

    class Interactions:
        def create(self, **kw):
            seen.update(kw)
            return SimpleNamespace(
                id="v1_abc", output_video=SimpleNamespace(data=base64.b64encode(b"MP4").decode())
            )

    prov = OmniVideoProvider("omni-x", client=SimpleNamespace(interactions=Interactions()))
    res = prov.generate("go", frame, [sheet], "9:16", 4, "720p")
    assert res.data == b"MP4" and res.interaction_id == "v1_abc"
    assert seen["response_format"] == {
        "type": "video",
        "aspect_ratio": "9:16",
        "resolution": "720p",
        "duration": "4s",
    }
    types = [p["type"] for p in seen["input"]]
    assert types == ["image", "image", "text"]  # first frame, sheet, then the prompt


def test_omni_provider_errors(tmp_path):
    frame = tmp_path / "f.png"
    frame.write_bytes(_png())

    class Empty:
        def create(self, **kw):
            return SimpleNamespace(id="v1", output_video=None, status="failed", output_text="")

    class RateLimitError(Exception):
        pass

    class Limited:
        def create(self, **kw):
            raise RateLimitError("Error code: 429 - limit: 0 on Free Tier")

    with pytest.raises(VideoBlocked):
        OmniVideoProvider("m", client=SimpleNamespace(interactions=Empty())).generate(
            "p", frame, [], "9:16", 4, "720p"
        )
    with pytest.raises(VideoQuotaError, match="enable billing"):
        OmniVideoProvider("m", client=SimpleNamespace(interactions=Limited())).generate(
            "p", frame, [], "9:16", 4, "720p"
        )


def test_ken_burns_command_shape(tmp_path):
    cmd = ffmpeg.ken_burns_cmd("ffmpeg", tmp_path / "a.png", tmp_path / "o.mp4", 4, 720, 1280, 30)
    joined = " ".join(cmd)
    assert "zoompan" in joined and "s=720x1280" in joined and "anullsrc" in joined
    assert cmd[cmd.index("-t") + 1] == "4" and cmd[-1].endswith("o.mp4")


# ---------- CLI ----------


def test_cli_clip_makes_one_clip_without_moving_the_story(ctx, studio, monkeypatch):
    from reelfoundry.cli import app

    ctx.state.dry_run = False
    studio.save(ctx.state)
    video = FakeVideoProvider()
    monkeypatch.setattr("reelfoundry.agents.animator.OmniVideoProvider", lambda model: video)
    monkeypatch.setattr(
        "reelfoundry.agents.animator.GeminiTranscriber", lambda model: FakeTranscriber()
    )
    shot = _with_lines(ctx)
    args = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    r = CliRunner().invoke(app, ["clip", STORY, str(int(shot.id[5:])), *args])
    assert r.exit_code == 0, r.output
    assert shot.id in r.output and "this clip" in r.output
    st = studio.load(STORY)
    assert st.stage == ctx.state.stage and st.shots[shot.id] == "IMAGE_DONE"
    assert st.cost_usd > 0 and (ctx.paths.clips / f"{shot.id}.mp4").exists()
    assert json.loads((ctx.paths.clips / "clips.json").read_text())[shot.id]["pick"]


def test_cli_clip_refuses_dry_run(ctx, studio):
    from reelfoundry.cli import app

    studio.save(ctx.state)  # fixture state is a dry run
    args = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    r = CliRunner().invoke(app, ["clip", STORY, "shot_01", *args])
    assert r.exit_code != 0 and "dry run" in r.output


def test_progress_counts_clips_and_takes(ctx):
    silent, spoken = _silent(ctx), _with_lines(ctx)
    lines = []
    ctx.say = lines.append
    Animator(FakeVideoProvider(), FakeTranscriber()).run(ctx, [silent.id, spoken.id])
    assert lines[0] == f"Clip 1 of 2 ({silent.id})"
    assert f"Clip 2 of 2 ({spoken.id}), take 1 of 2" in lines
    assert f"Clip 2 of 2 ({spoken.id}), take 2 of 2" in lines
    assert lines[-1] == f"Checking what each take of {spoken.id} says"
