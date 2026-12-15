"""Budget guard: call before every paid API request."""

from __future__ import annotations

from reelforge.config import Config
from reelforge.models import StoryState


class BudgetExceeded(RuntimeError):
    pass


def check_budget(state: StoryState, estimate_usd: float, cfg: Config) -> None:
    limit = cfg.budget.budget_usd
    if state.cost_usd + estimate_usd > limit:
        raise BudgetExceeded(
            f"{state.story}: spent ${state.cost_usd:.2f} + next ${estimate_usd:.2f} "
            f"would exceed budget ${limit:.2f}"
        )
