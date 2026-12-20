"""The orchestrator: advances a story stage by stage, stopping at approval gates."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from reelfoundry.agents.base import AgentSet, StepContext
from reelfoundry.agents.reviewer import estimate_cost, plan_md, regex_plan
from reelfoundry.config import Config
from reelfoundry.costs import Forecast, forecast
from reelfoundry.models import GATES, ReviewPlan, Revision, Stage, Storyboard, StoryState, now
from reelfoundry.studio import Studio


class PipelineError(RuntimeError):
    pass


@dataclass
class RejectPlan:
    """What a gate-3 rejection will redo, shown to the user before anything is spent."""

    notes: str
    plan: ReviewPlan
    source: str  # claude | regex
    est_cost_usd: float
    log: list[str] = field(default_factory=list)
    started: datetime = field(default_factory=now)  # the review call's cost counts from here


class Orchestrator:
    def __init__(self, studio: Studio, config: Config, agents: AgentSet):
        self.studio = studio
        self.config = config
        self.agents = agents
        self.on_progress: Callable[[str], None] | None = None  # set by the CLI and web app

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

    def forecast(self, story: str) -> Forecast | None:
        """At gate 1 or 2: what approving will start, before anything is spent (None at any
        other stage)."""
        state = self.studio.load(story)
        if state.stage not in (Stage.STORYBOARD_READY, Stage.CHARACTERS_READY):
            return None
        sb = self._storyboard(state)
        return forecast(state, sb, self.config, self.studio.paths(story).library)

    def post(self, story: str, notes: str = "") -> StoryState:
        """FINAL only: write the Instagram post again, following the notes."""
        state = self.studio.load(story)
        if state.stage != Stage.FINAL:
            raise PipelineError(f"{story} is at {state.stage}: the post is written at FINAL")
        if self.agents.social is None:
            raise PipelineError("no social writer configured")
        try:
            self._say(state, "Rewriting the Instagram post")
            for line in self.agents.social.run(self._ctx(state), notes):
                state.log(f"post: {line}")
        finally:
            self.studio.save(state)
        return state

    def reopen(self, story: str) -> StoryState:
        """FINAL → back to gate 3 (only ever run by the user). The gate-3 approval is
        cleared, so the story must be approved again; reels, clips and costs are kept."""
        state = self.studio.load(story)
        if state.stage != Stage.FINAL:
            raise PipelineError(f"{story} is at {state.stage}, not FINAL: nothing to reopen")
        reel = self.studio.paths(story).review / f"reel_v{state.reel_version}.mp4"
        if not reel.exists():
            raise PipelineError(f"{story}: {reel} is missing, so there is nothing to review")
        state.approvals.pop("gate3_final_cut", None)
        state.stage = Stage.IN_REVIEW
        state.log(f"reopened: reel_v{state.reel_version} back at gate 3")
        self.studio.save(state)
        return state

    def plan_rejection(self, story: str, notes: str) -> RejectPlan:
        """Gate 3: map the notes to the smallest redo per shot (Claude, or 'shot N' in a dry
        run) and estimate the cost. Changes nothing but the cost log."""
        started = now()
        state = self.studio.load(story)
        if state.stage != Stage.IN_REVIEW:
            raise PipelineError(f"{story} is at {state.stage}, not waiting at gate 3")
        sb = self._storyboard(state)
        ids = [s.id for s in sb.shots]
        if self.agents.reviewer is None:
            plan, source, log = regex_plan(notes, ids), "regex", []
        else:
            plan, source, log = self.agents.reviewer.plan(self._ctx(state), notes)
            self.studio.save(state)  # the review call's cost is spent either way
        est = 0.0 if state.dry_run else estimate_cost(plan, sb, self.config)  # dry run: free
        return RejectPlan(notes, plan, source, est, log, started)

    def reject(self, story: str, notes: str, plan: RejectPlan | None = None) -> StoryState:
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
            if plan is None:
                plan = self.plan_rejection(story, notes)
                state = self.studio.load(story)  # reload: planning logged its cost
            self._apply(state, plan)
        state.log(f"rejected {gate}: {notes}")
        self.studio.save(state)
        return self.run(story)

    def _apply(self, state: StoryState, rp: RejectPlan) -> None:
        """Send each shot back only as far as its redo needs:
        storyboard → gate 1 (cached pictures and clips are reused where nothing changed);
        keyframe → new picture + clip; clip → new clip; nothing named → re-edit only."""
        version = state.reel_version + 1
        levels = {r.shot_id: r.level for r in rp.plan.shots}
        state.revisions.append(
            Revision(
                at=rp.started,
                notes=rp.notes,
                shots=list(levels),
                version=version,
                levels=levels,
                shot_notes={r.shot_id: r.note for r in rp.plan.shots},
                source=rp.source,
                est_cost_usd=rp.est_cost_usd,
            )
        )
        paths = self.studio.paths(state.story)
        paths.review.mkdir(parents=True, exist_ok=True)
        (paths.review / f"revision_v{version}.md").write_text(
            plan_md(version, rp.notes, rp.plan, rp.source, rp.est_cost_usd, rp.log)
        )
        story_notes = [f"{r.shot_id}: {r.note}" for r in rp.plan.shots if r.level == "storyboard"]
        if story_notes:
            (paths.storyboard / "feedback.md").write_text(
                f"Notes on reel v{state.reel_version}:\n{rp.notes}\n\n"
                + "Storyboard changes needed:\n- "
                + "\n- ".join(story_notes)
                + "\n\nKeep every other shot exactly as it is.\n"
            )
            state.stage = Stage.DRAFT
            state.log(f"revision v{version}: storyboard change, back to gate 1")
            return
        for sid, level in levels.items():
            state.shots[sid] = "PENDING" if level == "keyframe" else "IMAGE_DONE"
        if "keyframe" in levels.values():
            state.stage = Stage.CHARACTERS_APPROVED
        elif levels:
            state.stage = Stage.SHOTS_READY
        else:
            state.stage = Stage.CLIPS_READY
        state.log(
            f"revision v{version}: "
            + (", ".join(f"{s} {lv}" for s, lv in levels.items()) or "re-edit only")
        )

    # ---------- internals ----------

    def _ctx(self, state: StoryState) -> StepContext:
        return StepContext(
            self.studio.paths(state.story), state, self.config, lambda m: self._say(state, m)
        )

    def _say(self, state: StoryState, message: str) -> None:
        """One progress line with the money spent so far. Never lets a display error stop
        the run."""
        if self.on_progress is None:
            return
        try:
            self.on_progress(f"{message}  ·  ${state.cost_usd:.2f} spent")
        except Exception:  # noqa: BLE001  a closed browser tab must not stop a paid run
            self.on_progress = None

    def _storyboard(self, state: StoryState) -> Storyboard:
        return Storyboard.model_validate_json(self.studio.paths(state.story).shots_json.read_text())

    def _pending(self, state: StoryState, status: str) -> list[str]:
        return [sid for sid, st in state.shots.items() if st == status]

    def _step(self, state: StoryState) -> None:
        ctx = self._ctx(state)
        a = self.agents
        match state.stage:
            case Stage.DRAFT | Stage.NEEDS_INPUT:
                ctx.say("Writing the storyboard")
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
                ctx.say("Character sheets")
                if a.character_artist.run(ctx):
                    state.stage = Stage.CHARACTERS_READY
                    state.log("new character sheets — waiting for gate 2")
                else:
                    state.approvals["gate2_characters"] = now()
                    state.stage = Stage.CHARACTERS_APPROVED
                    state.log("all characters in library — gate 2 skipped")
            case Stage.CHARACTERS_APPROVED:
                todo = self._pending(state, "PENDING")
                ctx.say(f"Keyframes for {len(todo)} shot{'s' if len(todo) != 1 else ''}")
                a.shot_artist.run(ctx, todo)
                for sid in todo:
                    state.shots[sid] = "IMAGE_DONE"
                state.stage = Stage.SHOTS_READY
                state.log(f"keyframes: {', '.join(todo) or 'none'}")
            case Stage.SHOTS_READY:
                todo = self._pending(state, "IMAGE_DONE")
                ctx.say(f"Clips for {len(todo)} shot{'s' if len(todo) != 1 else ''}")
                a.animator.run(ctx, todo)
                for sid in todo:
                    if state.shots[sid] != "FAILED":  # FAILED = Ken Burns fallback clip
                        state.shots[sid] = "CLIP_DONE"
                state.stage = Stage.CLIPS_READY
                state.log(f"clips: {', '.join(todo) or 'none'}")
            case Stage.CLIPS_READY:
                version = state.reel_version + 1
                ctx.say(f"Editing reel v{version}")
                a.editor.run(ctx, version)
                state.reel_version = version
                state.stage = Stage.IN_REVIEW
                state.log(f"reel_v{version} ready — waiting for gate 3")
            case _:
                return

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
        v = state.reel_version
        shutil.copy2(paths.review / f"reel_v{v}.mp4", paths.final / f"{state.story}.mp4")
        shutil.copy2(paths.storyboard / "storyboard.md", paths.final / "storyboard.md")
        edl = paths.review / f"edl_v{v}.json"
        if edl.exists():
            shutil.copy2(edl, paths.final / "edl.json")
        (paths.final / "summary.md").write_text(summary_md(state))
        if self.agents.social is not None:
            try:  # the approval stands whatever happens here
                self._say(state, "Writing the Instagram post")
                for line in self.agents.social.run(self._ctx(state)):
                    state.log(f"post: {line}")
            except Exception as e:  # noqa: BLE001  never fail an approval over a caption
                state.log(f"instagram post not written: {e}")


def _started(state: StoryState) -> datetime | None:
    """When the story's first step ran (first history entry), if known."""
    for entry in state.history:
        try:
            return datetime.fromisoformat(entry.split(" ", 1)[0])
        except ValueError:
            continue
    return None


def _duration(seconds: float) -> str:
    d, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    return " ".join(f"{n}{u}" for n, u in ((d, "d"), (h, "h"), (m, "m")) if n) or "under 1m"


def summary_md(state: StoryState) -> str:
    """Final-cut summary: versions with their notes, cost by agent and per version, time."""
    v = state.reel_version
    end = now()
    start = _started(state)
    lines = [
        f"# {state.story}: final cut",
        "",
        f"- Approved version: v{v} ({len(state.revisions)} revision"
        f"{'' if len(state.revisions) == 1 else 's'})",
        f"- Total cost: ${state.cost_usd:.2f}",
        f"- Time from first run to approval: {_duration((end - start).total_seconds())}"
        if start
        else "- Time from first run to approval: unknown",
        f"- Dry run: {state.dry_run}",
        "",
        "## Versions",
        "",
    ]
    # cost per version: entries logged before each revision's notes belong to the version
    # before it; the first version also carries the storyboard, sheets, keyframes, clips
    cuts = [r.at for r in state.revisions] + [end]
    spent, prev = [], None
    for c in cuts:
        spent.append(
            sum(e.usd for e in state.cost_log if (prev is None or e.at >= prev) and e.at < c)
        )
        prev = c
    lines.append(f"- v1: first cut, ${spent[0]:.2f}")
    for i, r in enumerate(state.revisions):
        redo = ", ".join(f"{s} {r.levels.get(s, 'keyframe')}" for s in r.shots) or "re-edit"
        lines.append(f"- v{r.version}: {redo}, ${spent[i + 1]:.2f}. Notes: {r.notes}")
    by_agent: dict[str, float] = {}
    for e in state.cost_log:
        by_agent[e.agent] = by_agent.get(e.agent, 0.0) + e.usd
    lines += ["", "## Cost by agent", ""]
    lines += [f"- {a}: ${u:.2f}" for a, u in sorted(by_agent.items(), key=lambda x: -x[1])] or [
        "- none (dry run)"
    ]
    return "\n".join(lines) + "\n"
