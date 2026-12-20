"""`reel` command-line interface."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from reelforge.agents import AgentSet, fake_agents
from reelforge.agents.animator import AnimatorError
from reelforge.agents.art_director import ArtDirectorError
from reelforge.agents.editor import EditorError
from reelforge.agents.story_director import StoryDirectorError
from reelforge.budget import BudgetExceeded
from reelforge.config import load_config
from reelforge.models import GATES, Stage
from reelforge.orchestrator import Orchestrator, PipelineError
from reelforge.providers.ffmpeg import FFmpegError
from reelforge.providers.gemini_image import ImageGenError
from reelforge.providers.video import VideoGenError
from reelforge.studio import Studio

load_dotenv()  # API keys from .env (never printed)

app = typer.Typer(help="ReelForge: story brief → Instagram reel", no_args_is_help=True)

AGENT_ERRORS = (
    PipelineError,
    StoryDirectorError,
    BudgetExceeded,
    ArtDirectorError,
    ImageGenError,
    AnimatorError,
    VideoGenError,
    EditorError,
    FFmpegError,
)

StudioOpt = Annotated[
    Path,
    typer.Option(
        "--studio",
        envvar="REEL_STUDIO",
        help="Studio folder (default: $REEL_STUDIO from .env, else ./studio)",
    ),
]
ConfigOpt = Annotated[Path, typer.Option("--config", help="Pipeline config")]

NEXT_STEP = {
    Stage.NEEDS_INPUT: "complete brief.md (see questions.md), then `reel run`",
    Stage.STORYBOARD_READY: (
        "review 01_polished_storyboard/<story>/storyboard.md → `reel approve` / `reel reject`"
    ),
    Stage.CHARACTERS_READY: "review 02_shots/<story>/characters/ → `reel approve` / `reel reject`",
    Stage.IN_REVIEW: "watch 03_review/<story>/reel_vN.mp4 → `reel approve` / `reel reject --notes`",
    Stage.FINAL: "done — see 04_final_cut/<story>/",
}


def real_agents() -> AgentSet:
    """The real (paid) agent for every stage."""
    from reelforge.agents.animator import Animator
    from reelforge.agents.art_director import ArtDirector, KeyframeArtist
    from reelforge.agents.editor import Editor
    from reelforge.agents.reviewer import Reviewer
    from reelforge.agents.story_director import StoryDirector

    return AgentSet(
        story_director=StoryDirector(),
        character_artist=ArtDirector(),
        shot_artist=KeyframeArtist(),
        animator=Animator(),
        editor=Editor(),
        reviewer=Reviewer(),
    )


def _orch(studio: Path, config: Path, dry_run: bool) -> Orchestrator:
    agents = fake_agents() if dry_run else real_agents()
    return Orchestrator(Studio(studio), load_config(config), agents)


def _report(state) -> None:
    typer.echo(
        f"{state.story}: {state.stage.value}  (reel v{state.reel_version}, "
        f"${state.cost_usd:.2f} spent{', dry run' if state.dry_run else ''})"
    )
    if state.stage in NEXT_STEP:
        typer.echo(f"  next: {NEXT_STEP[state.stage].replace('<story>', state.story)}")


@app.command()
def new(name: str, studio: StudioOpt = Path("studio")) -> None:
    """Create a new story brief from the template."""
    dest = studio / "00_draft_storyboard" / name / "brief.md"
    if dest.exists():
        raise typer.BadParameter(f"{dest} already exists")
    dest.parent.mkdir(parents=True)
    shutil.copy(Path("templates/brief_template.md"), dest)
    typer.echo(f"Created {dest} — fill it in, then `reel run {name} --dry-run`")


@app.command()
def run(
    story: str,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Free placeholder agents")] = False,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Advance a story until the next approval gate."""
    s = Studio(studio)
    name = s.resolve_story(story)
    existing = s.load(name)
    use_dry = dry_run or (existing.stage != Stage.DRAFT and existing.dry_run)
    try:
        _report(_orch(studio, config, use_dry).run(name, dry_run=use_dry))
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e


@app.command()
def approve(
    story: str, studio: StudioOpt = Path("studio"), config: ConfigOpt = Path("config/pipeline.yaml")
) -> None:
    """Approve the gate a story is waiting at, then continue."""
    s = Studio(studio)
    name = s.resolve_story(story)
    try:
        _report(_orch(studio, config, s.load(name).dry_run).approve(name))
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e


@app.command()
def reject(
    story: str,
    notes: Annotated[str, typer.Option("--notes", "-n")],
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="At gate 3, redo without asking first")
    ] = False,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Reject at the current gate with notes; affected work is redone.

    At gate 3 the notes are first mapped to the smallest redo per shot (edit, clip,
    keyframe or storyboard); you see that plan and its cost before anything is made.
    """
    s = Studio(studio)
    name = s.resolve_story(story)
    state = s.load(name)
    try:
        orch = _orch(studio, config, state.dry_run)
        plan = None
        if state.stage == Stage.IN_REVIEW:
            plan = orch.plan_rejection(name, notes)
            _show_plan(plan)
            if not yes and not typer.confirm("Proceed?", default=True):
                typer.echo("Nothing changed: the reel is still waiting at gate 3.")
                raise typer.Exit()
        _report(orch.reject(name, notes, plan))
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e


def _show_plan(rp) -> None:
    who = "Claude" if rp.source == "claude" else "shot numbers in the notes"
    typer.echo(f"Redo plan ({who}){': ' + rp.plan.summary if rp.plan.summary else ''}")
    for r in rp.plan.shots:
        typer.echo(f"  {r.shot_id}: new {r.level} — {r.note}")
    if not rp.plan.shots:
        typer.echo("  no shots: re-edit only")
    if rp.plan.edit_note:
        typer.echo(f"  editor: {rp.plan.edit_note}")
    for line in rp.log:
        typer.echo(f"  ({line})")
    if any(r.level == "storyboard" for r in rp.plan.shots):
        typer.echo(
            "  The storyboard goes back to gate 1 for your approval. Shots that come back "
            "unchanged reuse their cached pictures and clips; changed shots are paid again."
        )
    typer.echo(f"  Estimated cost: up to ${rp.est_cost_usd:.2f} (cached work is free)")


@app.command()
def reopen(
    story: str, studio: StudioOpt = Path("studio"), config: ConfigOpt = Path("config/pipeline.yaml")
) -> None:
    """Send a FINAL story back to gate 3 so you can reject it with notes (or approve again)."""
    s = Studio(studio)
    name = s.resolve_story(story)
    try:
        _report(_orch(studio, config, s.load(name).dry_run).reopen(name))
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e


@app.command()
def clip(
    story: str,
    shot: Annotated[str, typer.Argument(help="Shot id or number, e.g. shot_02 or 2")],
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Make one shot's clip now (real, paid) to check cost, voice and lip-sync.

    The story's stage and shot status don't change; the clip is cached, so the full run
    later reuses it for free.
    """
    from reelforge.agents.animator import Animator
    from reelforge.agents.base import StepContext

    s = Studio(studio)
    name = s.resolve_story(story)
    state = s.load(name)
    if state.dry_run:
        raise typer.BadParameter(f"{name} is a dry run: clips need a real run")
    sid = shot if shot.startswith("shot_") else f"shot_{int(shot):02d}"
    if sid not in state.shots:
        raise typer.BadParameter(f"{name} has no {sid} (shots: {', '.join(state.shots)})")
    before, status_before = state.cost_usd, state.shots[sid]
    try:
        Animator().run(StepContext(s.paths(name), state, load_config(config)), [sid])
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    finally:
        failed = state.shots[sid] == "FAILED"
        state.shots[sid] = status_before  # a test clip never moves the story along
        s.save(state)
    out = s.paths(name).clips / f"{sid}.mp4"
    typer.echo(f"{name} {sid}: {out}  (${state.cost_usd - before:.2f} this clip)")
    if failed:
        typer.echo("  video failed every attempt: this is a Ken Burns fallback (see clips.md)")
    typer.echo(f"  details: {s.paths(name).clips / 'clips.md'}")


@app.command()
def status(
    story: Annotated[str | None, typer.Argument()] = None, studio: StudioOpt = Path("studio")
) -> None:
    """Show where each story is."""
    s = Studio(studio)
    if story:
        st = s.load(s.resolve_story(story))
        _report(st)
        for line in st.history[-8:]:
            typer.echo(f"    {line}")
        return
    states = {st.story: st for st in s.all_states()}
    for name in sorted(set(states) | set(s.drafts())):
        st = states.get(name)
        if st:
            flag = (
                "  ⏸ waiting for you" if st.stage in GATES or st.stage == Stage.NEEDS_INPUT else ""
            )
            typer.echo(
                f"{name:30} {st.stage.value:20} v{st.reel_version}  ${st.cost_usd:.2f}{flag}"
            )
        else:
            typer.echo(f"{name:30} {'NOT STARTED':20}")


if __name__ == "__main__":
    app()
