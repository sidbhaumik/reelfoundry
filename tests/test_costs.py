"""Phase 9: the cost forecast shown at gates 1 and 2 (what approving will start)."""

import pytest
from typer.testing import CliRunner

from reelfoundry import costs
from reelfoundry.cli import app
from reelfoundry.models import Stage, Storyboard, StoryState

from .conftest import ROOT

STORY = "bulldog-vs-cat"
SAMPLE_SB = ROOT / "studio" / "01_polished_storyboard" / STORY / "shots.json"


@pytest.fixture
def sb() -> Storyboard:
    return Storyboard.model_validate_json(SAMPLE_SB.read_text())


def _state(sb, stage, dry_run=False, spent=0.12, **status) -> StoryState:
    shots = {s.id: status.get(s.id, "PENDING") for s in sb.shots}
    return StoryState(story=STORY, stage=stage, dry_run=dry_run, shots=shots, cost_usd=spent)


def test_gate1_counts_sheets_keyframes_clips_and_edit(sb, config, tmp_path):
    fc = costs.forecast(_state(sb, Stage.STORYBOARD_READY), sb, config, tmp_path)
    labels = [c.label for c in fc.lines]
    assert labels == ["2 character sheets", "6 keyframes", "6 clips", "edit"]
    assert fc.lines[1].usd == pytest.approx(6 * costs.keyframe_cost(config), abs=0.01)
    clips = sum(costs.clip_cost(s, config) for s in sb.shots)
    assert fc.lines[2].usd == pytest.approx(clips, abs=0.01)
    assert fc.total == pytest.approx(sum(c.usd for c in fc.lines))
    assert fc.summary().startswith("Approving starts: 2 character sheets $")
    assert not fc.over_budget and fc.left == pytest.approx(config.budget.budget_usd - 0.12)


def test_sheets_already_in_the_library_cost_nothing(sb, config, tmp_path):
    for name in ("brutus", "pickles"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "sheet.png").write_bytes(b"png")
    fc = costs.forecast(_state(sb, Stage.STORYBOARD_READY), sb, config, tmp_path)
    assert [c.label for c in fc.lines] == ["6 keyframes", "6 clips", "edit"]


def test_gate2_has_no_sheets_and_skips_finished_shots(sb, config, tmp_path):
    done = {"shot_01": "IMAGE_DONE", "shot_02": "CLIP_DONE"}
    fc = costs.forecast(_state(sb, Stage.CHARACTERS_READY, **done), sb, config, tmp_path)
    assert [c.label for c in fc.lines] == ["4 keyframes", "5 clips", "edit"]


def test_dialogue_shots_pay_for_several_takes(sb, config):
    spoken = next(s for s in sb.shots if s.lines)
    silent = next(s for s in sb.shots if not s.lines)
    rate = config.raw["video"]["cost_per_sec_usd"][config.raw["video"]["resolution"]]
    assert costs.clip_takes(spoken, config) == config.raw["video"]["dialogue_variants"]
    assert costs.clip_cost(silent, config) == pytest.approx(rate * silent.duration_sec)


def test_dry_run_is_free(sb, config, tmp_path):
    fc = costs.forecast(_state(sb, Stage.STORYBOARD_READY, dry_run=True), sb, config, tmp_path)
    assert fc.total == 0 and "dry run" in fc.summary() and not fc.over_budget


def test_over_budget_is_flagged(sb, config, tmp_path):
    spent = config.budget.budget_usd - 1.0
    fc = costs.forecast(_state(sb, Stage.STORYBOARD_READY, spent=spent), sb, config, tmp_path)
    assert fc.over_budget and any(line.startswith("Over budget") for line in fc.details())


def test_forecast_only_at_gates_1_and_2(orch):
    assert orch.forecast(STORY) is None  # not started
    orch.run(STORY, dry_run=True)
    assert orch.forecast(STORY) is not None  # gate 1
    orch.approve(STORY)
    assert orch.forecast(STORY) is not None  # gate 2
    orch.approve(STORY)
    assert orch.forecast(STORY) is None  # gate 3: the redo plan has its own estimate


def _args(studio) -> list[str]:
    return ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]


def test_cli_approve_asks_first_and_no_changes_nothing(studio):
    runner = CliRunner()
    r = runner.invoke(app, ["run", STORY, "--dry-run", *_args(studio)])
    assert "Approving continues the dry run" in r.output  # run shows the forecast too

    r = runner.invoke(app, ["approve", STORY, *_args(studio)], input="n\n")
    assert r.exit_code == 0 and "Nothing changed" in r.output
    assert studio.load(STORY).stage == Stage.STORYBOARD_READY
    assert "gate1_storyboard" not in studio.load(STORY).approvals

    r = runner.invoke(app, ["approve", STORY, *_args(studio)], input="y\n")
    assert r.exit_code == 0 and studio.load(STORY).stage == Stage.CHARACTERS_READY


def test_cli_status_shows_the_forecast(studio):
    runner = CliRunner()
    runner.invoke(app, ["run", STORY, "--dry-run", *_args(studio)])
    r = runner.invoke(app, ["status", STORY, *_args(studio)])
    assert "Approving continues the dry run" in r.output


def test_review_page_shows_the_forecast(page, orch):
    orch.run(STORY, dry_run=True)
    at = page()
    assert not at.exception
    assert any("Approving continues the dry run" in m.value for m in at.markdown)
