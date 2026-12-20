"""Stand-ins for real agents that are not built yet.

Real runs must not fall back to fake agents: placeholder sheets would be promoted into the
character library at gate 2. These stop the pipeline with a clear message instead; the story
keeps its approvals and resumes once the real agent lands.
"""

from __future__ import annotations

from reelfoundry.orchestrator import PipelineError


class NotBuiltAgent:
    def __init__(self, name: str, phase: int):
        self.name, self.phase = name, phase

    def run(self, ctx, *args) -> bool:
        raise PipelineError(
            f"{self.name} is not built yet (Phase {self.phase}). The story stays at "
            f"{ctx.state.stage.value}; run `reel run {ctx.state.story}` again once it lands, "
            "or use --dry-run on a separate story to see the rest of the pipeline."
        )
