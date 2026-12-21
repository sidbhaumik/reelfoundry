"""`reel` command-line interface."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Annotated

import typer
from dotenv import load_dotenv

from reelfoundry.app import AGENT_ERRORS, build_orchestrator
from reelfoundry.config import load_config
from reelfoundry.models import GATES, Stage
from reelfoundry.studio import Studio

load_dotenv()  # API keys from .env (never printed)

app = typer.Typer(help="ReelFoundry: story brief → Instagram reel", no_args_is_help=True)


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
    Stage.FINAL: "done — see 04_final_cut/<story>/ (post.md has the Instagram caption)",
}


def _orch(studio: Path, config: Path, dry_run: bool):
    orch = build_orchestrator(studio, config, dry_run)
    orch.on_progress = lambda line: typer.echo(f"  · {line}")  # live progress in the terminal
    return orch


def _report(state) -> None:
    typer.echo(
        f"{state.story}: {state.stage.value}  (reel v{state.reel_version}, "
        f"${state.cost_usd:.2f} spent{', dry run' if state.dry_run else ''})"
    )
    if state.stage in NEXT_STEP:
        typer.echo(f"  next: {NEXT_STEP[state.stage].replace('<story>', state.story)}")


def _show_forecast(fc) -> None:
    for line in fc.details():
        typer.echo(f"  {line}")


def _report_with_forecast(state, studio: Path, config: Path) -> None:
    """Report, and at gates 1 and 2 also what approving will cost."""
    _report(state)
    fc = _orch(studio, config, True).forecast(state.story)  # estimating is free: no agents
    if fc is not None:
        _show_forecast(fc)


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
        state = _orch(studio, config, use_dry).run(name, dry_run=use_dry)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    _report_with_forecast(state, studio, config)


@app.command()
def approve(
    story: str,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="At gates 1 and 2, continue without asking")
    ] = False,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Approve the gate a story is waiting at, then continue.

    At gates 1 and 2 you first see what approving will make and cost, and confirm.
    """
    s = Studio(studio)
    name = s.resolve_story(story)
    orch = _orch(studio, config, s.load(name).dry_run)
    try:
        fc = orch.forecast(name)
        if fc is not None:
            _show_forecast(fc)
            if not yes and not typer.confirm("Approve and continue?", default=True):
                typer.echo("Nothing changed: still waiting for your approval.")
                raise typer.Exit()
        state = orch.approve(name)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    _report_with_forecast(state, studio, config)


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
        state = orch.reject(name, notes, plan)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    _report_with_forecast(state, studio, config)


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
def post(
    story: str,
    notes: Annotated[
        str, typer.Option("--notes", "-n", help='What to change, e.g. "shorter, more playful"')
    ] = "",
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Rewrite a FINAL story's Instagram post (caption, hashtags, alt text, cover).

    It is written for you when you approve the final cut; this writes it again, following
    your notes (about $0.02). Posting stays manual.
    """
    s = Studio(studio)
    name = s.resolve_story(story)
    try:
        state = _orch(studio, config, s.load(name).dry_run).post(name, notes)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    final = s.paths(name).final
    typer.echo(f"{name}: {final / 'post.md'}  (${state.cost_usd:.2f} spent in total)")
    if (final / "cover.jpg").exists():
        typer.echo(f"  cover: {final / 'cover.jpg'}")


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
    from reelfoundry.agents.animator import Animator
    from reelfoundry.agents.base import StepContext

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
def watch(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Free placeholder agents")] = False,
    debounce: Annotated[float, typer.Option(help="Seconds a brief must be quiet")] = 3.0,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Run a story as soon as its brief.md is saved (up to gate 1; never approves)."""
    from reelfoundry.watch import BriefWatcher
    from reelfoundry.watch import watch as watch_loop

    def run_story(name: str) -> None:
        typer.echo(f"{name}: brief saved, running{' (dry run)' if dry_run else ''}…")
        try:
            _report(_orch(studio, config, dry_run).run(name, dry_run=dry_run))
        except AGENT_ERRORS as e:
            typer.echo(f"{name}: stopped: {e}")

    w = BriefWatcher(Studio(studio), run_story, debounce=debounce)
    waiting = w.not_started()
    if waiting:
        typer.echo(
            f"Not started yet: {', '.join(waiting)}. Save the brief again (or `reel run`) to "
            "start one."
        )
    watch_loop(w, typer.echo)


PortOpt = Annotated[int, typer.Option(help="Local port")]
BrowserOpt = Annotated[bool, typer.Option(help="Open it in your browser")]


@app.command("app")
def web_app(
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
    port: PortOpt = 8501,
    browser: BrowserOpt = True,
) -> None:
    """Open the web app: new stories, every gate, the final post."""
    import importlib.util
    import subprocess
    import sys
    import threading
    import webbrowser

    if importlib.util.find_spec("streamlit") is None:
        raise typer.BadParameter("the web app needs Streamlit: run `uv run --extra ui reel app`")
    page = Path(__file__).with_name("review_app.py")
    cmd = [
        sys.executable, "-m", "streamlit", "run", str(page),
        "--server.address", "localhost", "--server.port", str(port),
        "--server.headless", "true",  # no first-run e-mail prompt; we open the browser
        "--client.toolbarMode", "minimal",  # no Deploy button: this page is local only
        "--browser.gatherUsageStats", "false",
        "--server.maxUploadSize", "25",  # MB, for music; photo boxes set their own 10 MB
        "--", "--studio", str(studio.resolve()), "--config", str(config.resolve()),
    ]  # fmt: skip
    url = f"http://localhost:{port}"
    typer.echo(f"Web app: {url}  (Ctrl-C to stop)")
    if browser:
        threading.Timer(2.0, webbrowser.open, [url]).start()
    raise typer.Exit(subprocess.call(cmd))


@app.command("review", hidden=True)
def review(
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
    port: PortOpt = 8501,
    browser: BrowserOpt = True,
) -> None:
    """Old name for `reel app`, kept so existing scripts keep working."""
    web_app(studio, config, port, browser)


# ---------- the character library ----------

CharOpt = Annotated[str, typer.Argument(help="Character name, e.g. Brutus")]


@app.command()
def characters(studio: StudioOpt = Path("studio")) -> None:
    """List the character library: sheet, redraws waiting, photos, stories using each."""
    from reelfoundry.library import cards

    rows = cards(Studio(studio))
    if not rows:
        typer.echo("No characters yet: each story's gate 2 adds its new characters.")
    for c in rows:
        sheet = "sheet ✓" if c.sheet else "no sheet yet"
        extra = (" · redraw waiting: `reel keep` or `reel discard`" if c.new else "") + (
            " · earlier sheet kept (`reel undo-sheet`)" if c.previous else ""
        )
        typer.echo(f"{c.name}: {sheet}, {len(c.refs)} photo(s){extra}")
        if c.stories:
            used = ", ".join(f"{s} ({st.value if st else 'not started'})" for s, st in c.stories)
            typer.echo(f"  used in: {used}")


@app.command()
def redraw(
    name: CharOpt,
    notes: Annotated[str, typer.Option("--notes", help="What should change")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Free placeholder")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask first")] = False,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Redraw a library character's sheet. The old one stays until you `reel keep`."""
    from reelfoundry.config import load_config
    from reelfoundry.library import card, redraw_cost
    from reelfoundry.library import redraw as do_redraw

    cfg, s = load_config(config), Studio(studio)
    try:
        c = card(s, name)
        cost = 0.0 if dry_run else redraw_cost(cfg)
        typer.echo(
            f"Redraw {c.name}'s sheet: about ${cost:.2f}" + (" (dry run)" if dry_run else "")
        )
        if not (yes or dry_run) and not typer.confirm("Go ahead?", default=True):
            typer.echo("Nothing changed.")
            raise typer.Exit()
        out = do_redraw(s, cfg, name, notes, dry_run=dry_run)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    typer.echo(f"New sheet: {out}")
    typer.echo(f"  next: look at it, then `reel keep {c.slug}` or `reel discard {c.slug}`")


def _library_step(fn_name: str, name: str, studio: Path, done: str) -> None:
    from reelfoundry import library

    s = Studio(studio)
    try:
        getattr(library, fn_name)(s, name)
        c = library.card(s, name)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    typer.echo(f"{c.name}: {done}")
    if fn_name != "discard":
        typer.echo(f"  {library.after_change(c)}")


@app.command()
def keep(name: CharOpt, studio: StudioOpt = Path("studio")) -> None:
    """Use the redrawn sheet from now on (the old one is kept for `reel undo-sheet`)."""
    _library_step("keep", name, studio, "the redraw is now the sheet")


@app.command()
def discard(name: CharOpt, studio: StudioOpt = Path("studio")) -> None:
    """Throw away a waiting redraw; the sheet stays as it was."""
    _library_step("discard", name, studio, "redraw discarded, sheet unchanged")


@app.command("undo-sheet")
def undo_sheet(name: CharOpt, studio: StudioOpt = Path("studio")) -> None:
    """Put a character's earlier sheet back (run it again to swap back)."""
    _library_step("undo", name, studio, "the earlier sheet is back")


# ---------- archive ----------


@app.command("archive")
def archive_story(story: str, studio: StudioOpt = Path("studio")) -> None:
    """Move a story out of the way (into _archive/), keeping everything. Undo: `reel restore`."""
    from reelfoundry.archive import archive

    s = Studio(studio)
    name = s.resolve_story(story)
    try:
        moved = archive(s, name)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    typer.echo(
        f"{name}: archived ({len(moved)} folders and files). `reel restore {name}` undoes it."
    )


@app.command()
def restore(story: str, studio: StudioOpt = Path("studio")) -> None:
    """Bring an archived story back where it was."""
    from reelfoundry.archive import restore as do_restore

    try:
        do_restore(Studio(studio), story)
    except AGENT_ERRORS as e:
        raise typer.BadParameter(str(e)) from e
    typer.echo(f"{story}: restored")


@app.command()
def check(config: ConfigOpt = Path("config/pipeline.yaml")) -> None:
    """Check this machine is ready: API keys (set or not, never shown), FFmpeg, music, budget."""
    from reelfoundry.config import load_config
    from reelfoundry.setup import blockers, report

    cfg = load_config(config)
    typer.echo(report(cfg))
    if blockers(cfg, dry_run=True):
        typer.echo("Not ready: install FFmpeg first (dry runs need it too).")
        raise typer.Exit(1)
    if blockers(cfg, dry_run=False):
        typer.echo("Ready for dry runs. Real runs need the missing keys above.")
    else:
        typer.echo("Ready for dry runs and real runs.")


@app.command()
def status(
    story: Annotated[str | None, typer.Argument()] = None,
    studio: StudioOpt = Path("studio"),
    config: ConfigOpt = Path("config/pipeline.yaml"),
) -> None:
    """Show where each story is (one story: also its history and, at gates 1 and 2, what
    approving will cost)."""
    s = Studio(studio)
    if story:
        st = s.load(s.resolve_story(story))
        _report_with_forecast(st, studio, config)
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
    from reelfoundry.archive import archived

    if gone := archived(s):
        typer.echo(
            f"({len(gone)} archived: {', '.join(gone)}. `reel restore <story>` brings one back)"
        )


if __name__ == "__main__":
    app()
