"""The orchestrator: advances a story stage by stage, stopping at approval gates."""

from __future__ import annotations

import re
import shutil

from reelforge.agents.base import AgentSet, StepContext
from reelforge.config import Config
from reelforge.models import GATES, Revision, Stage, Storyboard, StoryState, now
from reelforge.studio import Studio


class PipelineError(RuntimeError):
    pass


class Orchestrator:
    def __init__(self, studio: Studio, config: Config, agents: AgentSet):
        self.studio = studio
        self.config = config
        self.agents = agents

    # ---------- public API ----------

    def run(self, story: str, dry_run: bool | None = None) -> StoryState:
        """Advance until the story reaches a gate, needs input, or is final."""
        state = self.studio.load(story)
        paths = self.studio.paths(story)
        if not paths.brief.exists():
            raise PipelineError(f"no brief at {paths.brief}")
        if dry_run and not state.dry_run and state.stage != Stage.DRAFT:
            # flipping a real run to dry would mix placeholder files into real work
            raise PipelineError(
                f"{story} is a real run (at {state.stage.value}, ${state.cost_usd:.2f} spent): "
                "--dry-run would mix placeholders into it. For a free test, copy its brief to "
                "a new story folder and dry-run that one."
            )
        if dry_run is not None:
            state.dry_run = dry_run
        while True:
            before = state.stage
            try:
                self._step(state)
            finally:
                self.studio.save(state)  # keep cost log even if an agent fails
            if state.stage == before or state.stage in GATES or state.stage == Stage.FINAL:
                return state

    def approve(self, story: str) -> StoryState:
        state = self.studio.load(story)
        if state.stage not in GATES:
            raise PipelineError(f"{story} is at {state.stage}, not waiting for approval")
        gate, nxt = GATES[state.stage]
        state.approvals[gate] = now()
        state.log(f"approved {gate}")
        if gate == "gate2_characters" and not state.dry_run:
            self._promote_characters(state)  # placeholders never enter the library
        if gate == "gate3_final_cut":
            self._finalize(state)
        state.stage = nxt
        self.studio.save(state)
        if nxt != Stage.FINAL:
            return self.run(story)
        return state

    def reject(self, story: str, notes: str) -> StoryState:
        state = self.studio.load(story)
        if state.stage not in GATES:
            raise PipelineError(f"{story} is at {state.stage}, nothing to reject")
        gate, _ = GATES[state.stage]
        if gate == "gate1_storyboard":
            (self.studio.paths(story).storyboard / "feedback.md").write_text(notes + "\n")
            state.stage = Stage.DRAFT
        elif gate == "gate2_characters":
            (self.studio.paths(story).characters / "feedback.md").write_text(notes + "\n")
            state.stage = Stage.STORYBOARD_APPROVED
        else:
            shots = self._shots_from_notes(state, notes)
            state.revisions.append(
                Revision(notes=notes, shots=shots, version=state.reel_version + 1)
            )
            for sid in shots:
                state.shots[sid] = "PENDING"
            state.stage = Stage.CHARACTERS_APPROVED if shots else Stage.CLIPS_READY
        state.log(f"rejected {gate}: {notes}")
        self.studio.save(state)
        return self.run(story)

    # ---------- internals ----------

    def _ctx(self, state: StoryState) -> StepContext:
        return StepContext(self.studio.paths(state.story), state, self.config)

    def _storyboard(self, state: StoryState) -> Storyboard:
        return Storyboard.model_validate_json(self.studio.paths(state.story).shots_json.read_text())

    def _pending(self, state: StoryState, status: str) -> list[str]:
        return [sid for sid, st in state.shots.items() if st == status]

    def _step(self, state: StoryState) -> None:
        ctx = self._ctx(state)
        a = self.agents
        match state.stage:
            case Stage.DRAFT | Stage.NEEDS_INPUT:
                if a.story_director.run(ctx):
                    sb = self._storyboard(state)
                    state.shots = {s.id: "PENDING" for s in sb.shots}
                    state.stage = Stage.STORYBOARD_READY
                    state.log("storyboard written — waiting for gate 1")
                else:
                    if state.stage == Stage.NEEDS_INPUT:
                        return  # still incomplete; stop
                    state.stage = Stage.NEEDS_INPUT
                    state.log("brief incomplete — wrote questions.md")
            case Stage.STORYBOARD_APPROVED:
                if a.character_artist.run(ctx):
                    state.stage = Stage.CHARACTERS_READY
                    state.log("new character sheets — waiting for gate 2")
                else:
                    state.approvals["gate2_characters"] = now()
                    state.stage = Stage.CHARACTERS_APPROVED
                    state.log("all characters in library — gate 2 skipped")
            case Stage.CHARACTERS_APPROVED:
                todo = self._pending(state, "PENDING")
                a.shot_artist.run(ctx, todo)
                for sid in todo:
                    state.shots[sid] = "IMAGE_DONE"
                state.stage = Stage.SHOTS_READY
                state.log(f"keyframes: {', '.join(todo) or 'none'}")
            case Stage.SHOTS_READY:
                todo = self._pending(state, "IMAGE_DONE")
                a.animator.run(ctx, todo)
                for sid in todo:
                    if state.shots[sid] != "FAILED":  # FAILED = Ken Burns fallback clip
                        state.shots[sid] = "CLIP_DONE"
                state.stage = Stage.CLIPS_READY
                state.log(f"clips: {', '.join(todo) or 'none'}")
            case Stage.CLIPS_READY:
                version = state.reel_version + 1
                a.editor.run(ctx, version)
                state.reel_version = version
                state.stage = Stage.IN_REVIEW
                state.log(f"reel_v{version} ready — waiting for gate 3")
            case _:
                return

    def _shots_from_notes(self, state: StoryState, notes: str) -> list[str]:
        """Phase 1: regex 'shot 3' / 'shot_03'. Phase 7 replaces this with Claude."""
        ids = {f"shot_{int(n):02d}" for n in re.findall(r"shot[\s_#-]*(\d+)", notes, re.I)}
        return sorted(i for i in ids if i in state.shots)

    def _promote_characters(self, state: StoryState) -> None:
        paths = self.studio.paths(state.story)
        if not paths.characters.exists():
            return
        for png in paths.characters.glob("*.png"):
            dest = paths.library / png.stem / "sheet.png"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(png, dest)

    def _finalize(self, state: StoryState) -> None:
        paths = self.studio.paths(state.story)
        paths.final.mkdir(parents=True, exist_ok=True)
        reel = paths.review / f"reel_v{state.reel_version}.mp4"
        shutil.copy2(reel, paths.final / f"{state.story}.mp4")
        shutil.copy2(paths.storyboard / "storyboard.md", paths.final / "storyboard.md")
        (paths.final / "summary.md").write_text(
            f"# {state.story} — final cut\n\n"
            f"- Version approved: v{state.reel_version}\n"
            f"- Revisions: {len(state.revisions)}\n"
            f"- Total cost: ${state.cost_usd:.2f}\n"
            f"- Dry run: {state.dry_run}\n"
        )
