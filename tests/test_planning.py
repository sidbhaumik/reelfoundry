import pytest

from reelfoundry.budget import BudgetExceeded, check_budget
from reelfoundry.models import Brief, CharacterRef, Shot, SpokenLine, Storyboard, StoryState
from reelfoundry.planning import (
    check_storyboard,
    find_cuts,
    plan_durations,
    shot_range,
    wants_quick_cuts,
)


@pytest.mark.parametrize(
    "length,expected",
    [(24, [8, 8, 8]), (10, [10]), (45, [9, 9, 9, 9, 9]), (31, [8, 8, 8, 7]), (90, [10] * 9)],
)
def test_plan_durations(config, length, expected):
    assert plan_durations(length, config) == expected


def _brief(length=24, genre="Drama", tone=None):
    return Brief(
        title="t",
        characters=[CharacterRef(name="Brutus")],
        length_sec=length,
        genre=genre,
        goal="g",
        story="s",
        tone=tone,
    )


def _shot(i, dur, lines=(), camera="c", hook=None):
    return Shot(
        id=f"shot_{i:02d}",
        duration_sec=dur,
        characters=["Brutus"],
        setting="s",
        action="a",
        camera=camera,
        mood="m",
        image_prompt="i",
        motion_prompt="m",
        lines=list(lines),
        hook=hook or ("Brutus spots the jar" if i == 1 else None),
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


@pytest.mark.parametrize(
    "genre,tone,quick",
    [
        ("Slapstick comedy", None, True),
        ("Drama", "Cartoon physics, quick cuts", True),
        ("Comedic short", None, True),
        ("Drama", "slow and moody", False),
    ],
)
def test_wants_quick_cuts(genre, tone, quick):
    assert wants_quick_cuts(_brief(genre=genre, tone=tone)) is quick


def test_shot_range_and_fallback_suggestion(config):
    comedy = _brief(24, "Slapstick comedy")
    assert shot_range(config, comedy) == (3, 5)
    assert shot_range(config, _brief(24)) == (3, 15)
    assert shot_range(config) == (3, 15)
    assert plan_durations(24, config, comedy) == [4] * 6
    assert plan_durations(7, config, _brief(7, "comedy")) == [4, 3]


@pytest.mark.parametrize(
    "text",
    [
        "Low wide shot, quick punch-in, then whip pan to Pickles",
        "Side tracking shot, quick cut to the spinning paws",
        "Wide, then back to a wide shot as he rockets off",
        "Wide side shot of the skid, then a static medium shot of Brutus",
        "Cut to the aftermath: Brutus with a sock on his head",
        "Static wide, then a close-up of the paws",
        "Medium on Brutus; smash cut to Pickles",
    ],
)
def test_find_cuts_flags_edits_inside_a_shot(text):
    assert find_cuts(text)


@pytest.mark.parametrize(
    "text",
    [
        "Medium shot, slow push-in to a close-up",
        "Low tracking shot, then pushes in to a close-up of his face",
        "Locked-off wide shot, Brutus enters frame left then skids",
        "Quick punch-in on Brutus's face",
        "He cuts across the kitchen floor",
    ],
)
def test_find_cuts_allows_one_continuous_setup(text):
    assert find_cuts(text) == []


def test_one_setup_per_shot_rule(config):
    sb = Storyboard(
        title="t",
        logline="l",
        total_sec=16,
        shots=[_shot(1, 8), _shot(2, 8, camera="Wide, then cut to a close-up")],
    )
    errs = check_storyboard(sb, config)
    assert len(errs) == 1 and errs[0].startswith("shot_02: camera has a cut")


def test_quick_cut_rule_only_for_comedy(config):
    sb = Storyboard(title="t", logline="l", total_sec=16, shots=[_shot(1, 8), _shot(2, 8)])
    assert check_storyboard(sb, config, _brief(16)) == []
    errs = check_storyboard(sb, config, _brief(16, "Slapstick comedy"))
    assert errs == [
        "shot_01: duration 8s outside 3-5s (comedy / quick cuts)",
        "shot_02: duration 8s outside 3-5s (comedy / quick cuts)",
    ]
    quick = Storyboard(
        title="t",
        logline="l",
        total_sec=16,
        shots=[_shot(i, d) for i, d in enumerate([3, 5, 4, 4], start=1)],
    )
    assert check_storyboard(quick, config, _brief(16, "Slapstick comedy")) == []


def test_hook_rule(config):
    late = SpokenLine(speaker="Brutus", text="Not on MY counter!", start_sec=2.5)
    sb = Storyboard(title="t", logline="l", total_sec=8, shots=[_shot(1, 8, [late], hook=" ")])
    errs = check_storyboard(sb, config)
    assert any("shot_01: hook is empty" in e for e in errs)
    assert any("starts at 2.5s — the hook must land in the first 2s" in e for e in errs)
    early = SpokenLine(speaker="Brutus", text="Hey!", start_sec=1.0)
    later = SpokenLine(speaker="Brutus", text="Get down!", start_sec=5.0)
    sb.shots[0] = _shot(1, 8, [later, early])
    assert check_storyboard(sb, config) == []


def test_budget_guard(config):
    st = StoryState(story="x", cost_usd=14.0)
    check_budget(st, 0.5, config)
    with pytest.raises(BudgetExceeded):
        check_budget(st, 2.0, config)
