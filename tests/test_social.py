"""Phase 9: the Instagram post written when the final cut is approved."""

from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from reelfoundry.agents.base import StepContext
from reelfoundry.agents.social import (
    CAPTION_MAX,
    PostDraft,
    SocialWriter,
    cover_time,
    normalize,
    template_post,
)
from reelfoundry.agents.story_director import LLMResult, StoryDirectorError
from reelfoundry.cli import app
from reelfoundry.models import Edl, EdlClip, Stage, Storyboard
from reelfoundry.orchestrator import PipelineError

from .conftest import ROOT, _button

STORY = "bulldog-vs-cat"
IDS = [f"shot_0{i}" for i in range(1, 7)]


def _draft(**kw) -> PostDraft:
    base = dict(
        caption="Brutus has one job. 🐶\n\nGuard the treats.",
        hashtags=["bulldog", "#CatsOfInstagram", "#bulldog", "funny pets"],
        alt_text="A bulldog chases a cat around a kitchen.",
        cover_shot_id="shot_02",
        cover_reason="Brutus mid-shout",
    )
    base.update(kw)
    return PostDraft(**base)


# ---------- Instagram's limits, enforced in code ----------


def test_hashtags_are_cleaned_deduplicated_and_capped():
    d, log = normalize(_draft(hashtags=[f"tag{i}" for i in range(8)]), IDS, 5)
    assert d.hashtags == ["#tag0", "#tag1", "#tag2", "#tag3", "#tag4"]
    assert "kept the first 5 of 8 hashtags" in log
    d, _ = normalize(_draft(), IDS, 5)
    assert d.hashtags == ["#bulldog", "#CatsOfInstagram", "#funnypets"]


def test_hashtags_never_stay_in_the_caption():
    d, _ = normalize(_draft(caption="Guard the treats #dog #cat\nNo #s"), IDS, 5)
    assert "#dog" not in d.caption and "#cat" not in d.caption


def test_caption_and_hashtags_fit_2200_characters():
    d, log = normalize(_draft(caption="x" * 3000), IDS, 5)
    assert len(d.caption) + len(" ".join(d.hashtags)) + 2 <= CAPTION_MAX
    assert d.caption.endswith("…") and any("2200" in x for x in log)


def test_unknown_cover_shot_falls_back_to_the_first():
    d, log = normalize(_draft(cover_shot_id="shot_99"), IDS, 5)
    assert d.cover_shot_id == "shot_01" and "shot_99" in log[0]


def test_template_post_uses_the_storyboard():
    sb = Storyboard.model_validate_json(
        (ROOT / "studio" / "01_polished_storyboard" / STORY / "shots.json").read_text()
    )
    d = template_post(sb, "Slapstick comedy", 5)
    assert d.caption.startswith(sb.title) and d.hashtags == ["#slapstick", "#comedy"]


# ---------- the writer ----------


@pytest.fixture
def final_ctx(orch, studio, config) -> StepContext:
    orch.run(STORY, dry_run=True)
    for _ in range(3):
        orch.approve(STORY)
    st = studio.load(STORY)
    assert st.stage == Stage.FINAL
    return StepContext(studio.paths(STORY), st, config)


def _llm(calls: list, data: dict | None = None):
    def fake(system, prompt, schema, model, max_turns):
        calls.append(prompt)
        return LLMResult(data=data or _draft().model_dump(), cost_usd=0.013)

    return fake


def test_dry_run_approval_writes_a_template_post(final_ctx):
    post = (final_ctx.paths.final / "post.md").read_text()
    assert "## Caption" in post and "the storyboard (no Claude)" in post
    assert "Turn on Instagram's AI label" in post
    assert "cover frame skipped" in post  # placeholder reel: no real frame to take
    assert not (final_ctx.paths.final / "cover.jpg").exists()


def test_claude_writes_the_post_once_and_logs_cost(final_ctx):
    calls: list = []
    before = final_ctx.state.cost_usd
    SocialWriter(llm=_llm(calls)).run(final_ctx)
    post = (final_ctx.paths.final / "post.md").read_text()
    assert "Brutus has one job." in post and "#bulldog #CatsOfInstagram #funnypets" in post
    assert "Written by: Claude" in post and "3 of 5 hashtags" in post
    assert final_ctx.state.cost_usd == pytest.approx(before + 0.013)
    assert final_ctx.state.cost_log[-1].agent == "social"

    SocialWriter(llm=_llm(calls)).run(final_ctx)  # same inputs: cached, free
    assert len(calls) == 1 and final_ctx.state.cost_usd == pytest.approx(before + 0.013)

    SocialWriter(llm=_llm(calls)).run(final_ctx, notes="shorter")
    assert len(calls) == 2 and "shorter" in calls[-1]


def test_claude_failure_falls_back_to_the_template(final_ctx):
    def broken(*a):
        raise StoryDirectorError("no network")

    log = SocialWriter(llm=broken).run(final_ctx)
    assert any("no network" in x for x in log)
    assert "the storyboard (no Claude)" in (final_ctx.paths.final / "post.md").read_text()


def test_no_budget_means_no_claude_call(final_ctx, config):
    calls: list = []
    final_ctx.state.cost_usd = config.budget.budget_usd
    log = SocialWriter(llm=_llm(calls)).run(final_ctx)
    assert not calls and any("budget" in x for x in log)


def test_cover_is_a_real_frame_from_the_chosen_shot(final_ctx, monkeypatch):
    seen = {}

    def frame(cmd):
        seen["at"] = float(cmd[cmd.index("-ss") + 1])
        Image.new("RGB", (1080, 1920), "orange").save(cmd[-1])

    monkeypatch.setattr("reelfoundry.providers.ffmpeg.run", frame)
    monkeypatch.setattr("reelfoundry.providers.ffmpeg.ffmpeg_bin", lambda: "ffmpeg")
    SocialWriter(llm=_llm([])).run(final_ctx)
    assert (final_ctx.paths.final / "cover.jpg").exists()
    sb = Storyboard.model_validate_json(final_ctx.paths.shots_json.read_text())
    s1 = sb.shots[0].duration_sec
    assert seen["at"] == pytest.approx(s1 + sb.shots[1].duration_sec / 2)  # middle of shot_02
    assert (
        "- cover.jpg: frame from shot_02 (Brutus mid-shout)"
        in (final_ctx.paths.final / "post.md").read_text()
    )


def test_cover_time_follows_the_edit_list(final_ctx):
    edl = Edl(
        version=final_ctx.state.reel_version,
        clips=[
            EdlClip(shot_id="shot_01", in_sec=0, out_sec=3),
            EdlClip(shot_id="shot_02", in_sec=1, out_sec=5),
        ],
    )
    f = final_ctx.paths.review / f"edl_v{final_ctx.state.reel_version}.json"
    f.write_text(edl.model_dump_json())
    sb = Storyboard.model_validate_json(final_ctx.paths.shots_json.read_text())
    assert cover_time(final_ctx, sb, "shot_02") == 5.0  # starts at 3s, lasts 4s


def test_a_crashing_writer_never_blocks_approval(orch, studio):
    class Boom:
        def run(self, ctx, notes=""):
            raise RuntimeError("disk full")

    orch.agents.social = Boom()
    orch.run(STORY, dry_run=True)
    for _ in range(3):
        orch.approve(STORY)
    st = studio.load(STORY)
    assert st.stage == Stage.FINAL
    assert any("instagram post not written: disk full" in h for h in st.history)


def test_post_only_at_final(orch):
    orch.run(STORY, dry_run=True)
    with pytest.raises(PipelineError, match="written at FINAL"):
        orch.post(STORY)


def test_cli_post_rewrites(final_ctx, studio):
    (final_ctx.paths.final / "post.md").unlink()
    args = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    r = CliRunner().invoke(app, ["post", STORY, "--notes", "more playful", *args])
    assert r.exit_code == 0, r.output
    assert Path(final_ctx.paths.final / "post.md").exists()


def test_page_final_view_shows_the_post(final_ctx, page):
    at = page()
    assert not at.exception
    assert any(e.label == "Instagram post" for e in at.expander)
    assert any(b.key == "post_btn" for b in at.button)
    at.text_input(key="post_notes").input("more playful").run()
    _button(at, "post_btn").click().run()
    assert not at.exception and any("final cut approved" in s.value for s in at.success)
