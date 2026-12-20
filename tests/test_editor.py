import json
import shutil

import pytest
from PIL import Image

from reelfoundry.agents.base import StepContext
from reelfoundry.agents.editor import Editor, EditorError, build_prompt
from reelfoundry.agents.fake import FakeStoryDirector
from reelfoundry.agents.story_director import LLMResult, StoryDirectorError
from reelfoundry.budget import BudgetExceeded
from reelfoundry.edit import (
    caption_window,
    check_edl,
    default_edl,
    placed,
    speech_window,
    total_sec,
)
from reelfoundry.models import EdlCaption, EdlClip, EdlDraft, EdlMusic, Storyboard
from reelfoundry.providers import ffmpeg
from reelfoundry.providers.captions import caption_png

STORY = "bulldog-vs-cat"


class FakeLLM:
    def __init__(self, *responses, cost=0.04):
        self.responses, self.cost, self.calls = list(responses), cost, []

    def __call__(self, system, prompt, schema, model, max_turns):
        self.calls.append(prompt)
        data = self.responses.pop(0) if self.responses else None
        return LLMResult(data=data, cost_usd=self.cost)


@pytest.fixture
def ctx(studio, config, tmp_path):
    state = studio.load(STORY)
    c = StepContext(studio.paths(STORY), state, config)
    FakeStoryDirector().run(c)
    sb = Storyboard.model_validate_json(c.paths.shots_json.read_text())
    c.paths.clips.mkdir(parents=True)
    for s in sb.shots:
        (c.paths.clips / f"{s.id}.mp4").write_bytes(b"FAKE MP4")
    state.shots = {s.id: "CLIP_DONE" for s in sb.shots}
    state.dry_run = False
    config.raw["music"]["library_dir"] = str(tmp_path / "music")  # empty unless a test adds one
    return c


def _sb(ctx) -> Storyboard:
    return Storyboard.model_validate_json(ctx.paths.shots_json.read_text())


def _durations(sb):
    return {s.id: float(s.duration_sec) for s in sb.shots}


def _good(sb, cfg) -> dict:
    """A valid Claude edit: default timing, a crossfade after shot 1."""
    d = default_edl(sb, _durations(sb), {}, cfg).model_dump()
    d["clips"][0]["transition"], d["clips"][0]["transition_sec"] = "crossfade", 0.25
    d["notes"] = "tight cuts"
    return d


# ---------- edit rules ----------


def test_default_edl_is_valid_and_captions_every_line(ctx):
    sb, cfg = _sb(ctx), ctx.config
    edl = default_edl(sb, _durations(sb), {}, cfg)
    assert check_edl(edl, sb, _durations(sb), {}, cfg) == []
    assert [c.shot_id for c in edl.clips] == [s.id for s in sb.shots]
    n_lines = sum(len(s.lines) for s in sb.shots)
    assert len([c for c in edl.captions if any(c.text == ln.text for s in sb.shots
                                               for ln in s.lines)]) == n_lines  # fmt: skip
    assert total_sec(edl) == sum(s.duration_sec for s in sb.shots)


def test_crossfade_overlaps_timeline():
    edl = EdlDraft(
        clips=[
            EdlClip(
                shot_id="shot_01", in_sec=0, out_sec=4, transition="crossfade", transition_sec=0.3
            ),  # fmt: skip
            EdlClip(shot_id="shot_02", in_sec=1, out_sec=4),
        ],
        captions=[EdlCaption(shot_id="shot_02", text="x", start_sec=1.5, end_sec=3)],
    )
    p = placed(edl)
    assert p[1].reel_start == pytest.approx(3.7) and total_sec(edl) == pytest.approx(6.7)
    assert caption_window(edl, edl.captions[0]) == (pytest.approx(4.2), pytest.approx(5.7))


def test_check_catches_bad_edits(ctx):
    sb, cfg = _sb(ctx), ctx.config
    d = _durations(sb)
    spoken = next(s for s in sb.shots if s.lines)
    a, b = speech_window(spoken.lines[0], d[spoken.id], cfg)

    edl = default_edl(sb, d, {}, cfg)
    clip = next(c for c in edl.clips if c.shot_id == spoken.id)
    clip.in_sec = a + 0.5  # cuts into the line
    errs = check_edl(edl, sb, d, {}, cfg)
    assert any("cuts into" in e for e in errs)

    edl = default_edl(sb, d, {}, cfg)
    edl.captions[0].text = "Something nobody wrote"
    assert any("word for word" in e for e in check_edl(edl, sb, d, {}, cfg))

    edl = default_edl(sb, d, {}, cfg)
    edl.clips = list(reversed(edl.clips))
    assert any("storyboard order" in e for e in check_edl(edl, sb, d, {}, cfg))

    edl = default_edl(sb, d, {}, cfg)
    edl.clips[-1].transition, edl.clips[-1].transition_sec = "crossfade", 0.2
    edl.clips[0].transition, edl.clips[0].transition_sec = "crossfade", 0.9
    errs = check_edl(edl, sb, d, {}, cfg)
    assert any("last clip" in e for e in errs) and any("<= 0.3" in e for e in errs)

    edl = default_edl(sb, d, {}, cfg)
    edl.captions = []
    assert any("no caption for the line" in e for e in check_edl(edl, sb, d, {}, cfg))

    edl = default_edl(sb, d, {}, cfg)
    edl.music = EdlMusic(track="downloaded.mp3")
    assert any("not in the library" in e for e in check_edl(edl, sb, d, {"a.mp3": 30}, cfg))


# ---------- editor agent ----------


def test_claude_edit_is_rendered(ctx):
    llm = FakeLLM(_good(_sb(ctx), ctx.config))
    Editor(llm).run(ctx, 1)
    r = ctx.paths.review
    edl = json.loads((r / "edl_v1.json").read_text())
    assert edl["source"] == "claude" and edl["clips"][0]["transition"] == "crossfade"
    assert (r / "reel_v1.mp4").read_bytes() == b"FAKE KEN BURNS"  # stubbed ffmpeg wrote it
    md = (r / "review_v1.md").read_text()
    assert "Edit: Claude: tight cuts" in md and "crossfade 0.25s" in md and "Music: none" in md
    assert [e.agent for e in ctx.state.cost_log] == ["editor"]
    assert len(list((r / ".captions_v1").glob("*.png"))) == len(edl["captions"])


def test_repair_round_then_valid(ctx):
    bad = _good(_sb(ctx), ctx.config)
    bad["captions"] = []
    llm = FakeLLM(bad, _good(_sb(ctx), ctx.config))
    Editor(llm).run(ctx, 1)
    assert len(llm.calls) == 2 and "no caption for the line" in llm.calls[1]
    assert json.loads((ctx.paths.review / "edl_v1.json").read_text())["source"] == "claude"
    assert len(ctx.state.cost_log) == 2


def test_falls_back_to_default_edit(ctx):
    llm = FakeLLM({"clips": []}, {"nonsense": True})
    Editor(llm).run(ctx, 1)
    assert len(llm.calls) == 2
    assert json.loads((ctx.paths.review / "edl_v1.json").read_text())["source"] == "default"
    assert "default" in (ctx.paths.review / "review_v1.md").read_text()


def test_claude_failure_falls_back(ctx):
    def broken(*a):
        raise StoryDirectorError("Claude call failed: overloaded")

    Editor(broken).run(ctx, 1)
    md = (ctx.paths.review / "review_v1.md").read_text()
    assert "overloaded" in md and "default" in md


def test_prompt_has_speech_windows_failed_shots_and_notes(ctx):
    sb, cfg = _sb(ctx), ctx.config
    status = {s.id: "CLIP_DONE" for s in sb.shots} | {sb.shots[0].id: "FAILED"}
    p = build_prompt(sb, _durations(sb), status, {"song.mp3": 31.0}, cfg, notes="snappier")
    assert "speech_window" in p and "Ken Burns" in p and "song.mp3" in p and "snappier" in p


def test_music_library_and_ducking(ctx, tmp_path, monkeypatch):
    lib = tmp_path / "music"
    lib.mkdir()
    (lib / "bed.mp3").write_bytes(b"x")
    (lib / "notes.txt").write_text("not music")
    monkeypatch.setattr("reelfoundry.agents.editor.ffmpeg.probe_duration", lambda p: 30.0)
    seen = {}
    monkeypatch.setattr(
        "reelfoundry.agents.editor.ffmpeg.render_cmd",
        lambda *a, **k: seen.update(k) or ["ffmpeg", str(a[2])],
    )
    good = _good(_sb(ctx), ctx.config) | {"music": {"track": "bed.mp3", "gain_db": -20}}
    Editor(FakeLLM(good)).run(ctx, 1)
    bed = seen["music"]
    assert bed.path.name == "bed.mp3" and bed.gain_db == -20 and bed.duck_db == -12
    assert len(bed.duck_windows) == sum(len(s.lines) for s in _sb(ctx).shots)
    assert "Music: bed.mp3" in (ctx.paths.review / "review_v1.md").read_text()


def test_missing_clip_is_an_error(ctx):
    next(ctx.paths.clips.glob("*.mp4")).unlink()
    with pytest.raises(EditorError, match="no clips"):
        Editor(FakeLLM()).run(ctx, 1)


def test_non_native_audio_mode_not_built(ctx):
    ctx.config.audio.mode = "hybrid"
    with pytest.raises(EditorError, match="not built"):
        Editor(FakeLLM()).run(ctx, 1)


def test_budget_guard_blocks_call(ctx):
    ctx.state.cost_usd = ctx.config.budget.budget_usd
    llm = FakeLLM()
    with pytest.raises(BudgetExceeded):
        Editor(llm).run(ctx, 1)
    assert llm.calls == []


# ---------- renderer and captions ----------


def test_render_command_snapshot(tmp_path):
    segs = [
        ffmpeg.Segment(tmp_path / "a.mp4", 0, 4, crossfade_after=0.3),
        ffmpeg.Segment(tmp_path / "b.mp4", 0.5, 4),
        ffmpeg.Segment(tmp_path / "c.mp4", 0, 3),
    ]
    cmd = ffmpeg.render_cmd(
        "ffmpeg",
        segs,
        tmp_path / "out.mp4",
        width=1080,
        height=1920,
        fps=30,
        lufs=-14,
        overlays=[ffmpeg.Overlay(tmp_path / "c.png", 1, 2.5, 1400)],
        music=ffmpeg.MusicBed(tmp_path / "m.mp3", offset=2, duck_windows=[(1, 2)]),
    )
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert ffmpeg.reel_total(segs) == pytest.approx(10.2)
    assert "xfade=transition=fade:duration=0.300:offset=3.700" in graph
    assert "[xv1][v2]concat=n=2:v=1:a=0" in graph  # shot 2 → 3 is a cut
    assert "trim=start=0.500:end=4.000" in graph
    assert "overlay=x=0:y=1400:enable='between(t,1.000,2.500)'" in graph
    assert "volume=-18dB" in graph and "eval=frame" in graph and "amix=inputs=2" in graph
    assert "loudnorm=I=-14:TP=-1.5" in graph and graph.count("loudnorm=I=-16") == 3
    assert cmd[cmd.index("-t") + 1] == "10.200" and cmd[-1].endswith("out.mp4")
    assert cmd[cmd.index("-stream_loop") + 1] == "-1"
    assert "scale=1080:1920" in graph and "fps=30" in graph


def test_render_without_music_or_captions(tmp_path):
    cmd = ffmpeg.render_cmd(
        "ffmpeg", [ffmpeg.Segment(tmp_path / "a.mp4", 0, 4)], tmp_path / "o.mp4",
        width=1080, height=1920, fps=30, lufs=-14,
    )  # fmt: skip
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "amix" not in graph and "overlay" not in graph and "[a0]loudnorm=I=-14" in graph


def test_duck_expression():
    assert ffmpeg._duck_expr([], -12, 0.2) == "1"
    e = ffmpeg._duck_expr([(1, 2), (5, 6)], -12, 0.2)
    assert e.startswith("1-0.7488*max(") and "0.800" in e and "6.200" in e


def test_caption_png_wraps_long_text(tmp_path):
    short = Image.open(caption_png("Hi!", tmp_path / "a.png", 1080, size=72))
    long = Image.open(
        caption_png(
            "A much longer caption line that cannot fit on one row",
            tmp_path / "b.png",
            1080,
            size=72,
        )  # fmt: skip
    )
    assert short.size[0] == long.size[0] == 1080 and long.size[1] > short.size[1]
    assert short.mode == "RGBA" and short.getpixel((0, 0))[3] == 0  # transparent background


def test_fake_text_never_reaches_shell(ctx, monkeypatch):
    """LLM notes/captions go into PNGs and JSON, never into the FFmpeg arguments."""
    good = _good(_sb(ctx), ctx.config)
    good["notes"] = "; rm -rf / #"
    seen = []
    monkeypatch.setattr("reelfoundry.providers.ffmpeg.run", lambda cmd: seen.append(cmd))
    Editor(FakeLLM(good)).run(ctx, 1)
    assert seen and all("rm -rf" not in arg for cmd in seen for arg in cmd)
    shutil.rmtree(ctx.paths.review)
