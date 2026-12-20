"""`reel watch`: saving a brief.md starts its story, up to the next gate.

Only briefs under 00_draft_storyboard/<story>/brief.md count. Editors save in pieces
(temp file, rename, touch), so a story runs only after its brief has been quiet for
`debounce` seconds. Only stories that haven't started (or wait at NEEDS_INPUT for a
fixed brief) run; editing a brief after the storyboard exists never restarts anything,
and the watcher never approves a gate. Stories run one at a time.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from reelfoundry.models import Stage
from reelfoundry.studio import STAGE_DIRS, Studio

RUNNABLE = (Stage.DRAFT, Stage.NEEDS_INPUT)


class BriefWatcher:
    """File events in, story runs out. No threads here: the caller feeds paths and ticks."""

    def __init__(
        self,
        studio: Studio,
        run_story: Callable[[str], None],
        debounce: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.studio = studio
        self.run_story = run_story
        self.debounce = debounce
        self.clock = clock
        self.drafts = (studio.root / STAGE_DIRS["draft"]).resolve()
        self.pending: dict[str, float] = {}

    def story_for(self, path: str | Path) -> str | None:
        """'.../00_draft_storyboard/<story>/brief.md' → '<story>', anything else → None."""
        p = Path(path)
        if p.name != "brief.md":
            return None
        try:
            if p.parent.parent.resolve() != self.drafts:
                return None
        except OSError:
            return None
        return p.parent.name

    def on_path(self, path: str | Path) -> None:
        story = self.story_for(path)
        if story:
            self.pending[story] = self.clock()  # restart the quiet period

    def should_run(self, story: str) -> bool:
        if not self.studio.paths(story).brief.exists():
            return False
        return self.studio.load(story).stage in RUNNABLE

    def tick(self) -> list[str]:
        """Run every story whose brief has been quiet long enough. Returns those run."""
        now = self.clock()
        due = [s for s, t in self.pending.items() if now - t >= self.debounce]
        ran = []
        for story in sorted(due):
            del self.pending[story]
            if self.should_run(story):
                self.run_story(story)
                ran.append(story)
        return ran

    def not_started(self) -> list[str]:
        """Briefs already waiting when the watcher starts (listed, never run on their own)."""
        return [s for s in self.studio.drafts() if self.should_run(s)]


def watch(watcher: BriefWatcher, echo: Callable[[str], None], poll: float = 0.5) -> None:
    """Block and feed file events to the watcher until Ctrl-C."""
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            for attr in ("src_path", "dest_path"):
                if path := getattr(event, attr, None):
                    watcher.on_path(path)

    watcher.drafts.mkdir(parents=True, exist_ok=True)
    observer = Observer()
    observer.schedule(Handler(), str(watcher.drafts), recursive=True)
    observer.start()
    echo(f"Watching {watcher.drafts} for brief.md changes (Ctrl-C to stop)")
    try:
        while True:
            time.sleep(poll)
            watcher.tick()
    except KeyboardInterrupt:
        echo("Stopped watching.")
    finally:
        observer.stop()
        observer.join()
