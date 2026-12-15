import pytest

from reelforge.budget import BudgetExceeded, check_budget
from reelforge.models import Shot, SpokenLine, Storyboard, StoryState
from reelforge.planning import check_storyboard, plan_durations


@pytest.mark.parametrize(
    "length,expected",
    [(24, [8, 8, 8]), (10, [10]), (45, [9, 9, 9, 9, 9]), (31, [8, 8, 8, 7]), (90, [10] * 9)],
)
def test_plan_durations(config, length, expected):
    assert plan_durations(length, config) == expected


def _shot(i, dur, lines=()):
    return Shot(
        id=f"shot_{i:02d}",
        duration_sec=dur,
        characters=["Brutus"],
        setting="s",
        action="a",
        camera="c",
        mood="m",
        image_prompt="i",
        motion_prompt="m",
        lines=list(lines),
    )


def test_storyboard_rules_catch_fast_dialogue_and_bad_total(config):
    long_line = SpokenLine(speaker="Brutus", text=" ".join(["word"] * 30), start_sec=0.5)
    sb = Storyboard(title="t", logline="l", total_sec=20, shots=[_shot(1, 8, [long_line])])
    errs = check_storyboard(sb, config)
    assert any("too fast" in e for e in errs)
    assert any("sum to 8s" in e for e in errs)


def test_storyboard_rules_pass(config):
    ok = SpokenLine(speaker="Brutus", text="Not on MY counter!", start_sec=1.0)
    sb = Storyboard(title="t", logline="l", total_sec=16, shots=[_shot(1, 8), _shot(2, 8, [ok])])
    assert check_storyboard(sb, config) == []


def test_budget_guard(config):
    st = StoryState(story="x", cost_usd=14.0)
    check_budget(st, 0.5, config)
    with pytest.raises(BudgetExceeded):
        check_budget(st, 2.0, config)
