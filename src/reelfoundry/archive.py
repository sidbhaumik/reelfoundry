"""Archive a story instead of deleting it: its stage folders and state move, layout intact,
to `<studio>/_archive/<story>/`, and restore() moves them back. The character library,
the shared caches and the music library are never touched."""

from __future__ import annotations

import shutil
from pathlib import Path

from reelfoundry.studio import STAGE_DIRS, Studio

ARCHIVE = "_archive"


class ArchiveError(RuntimeError):
    pass


def _parts(root: Path, story: str) -> list[Path]:
    """Every path a story owns, relative to a studio root."""
    return [Path(d) / story for d in STAGE_DIRS.values()] + [Path("_state") / f"{story}.json"]


def archive_dir(studio: Studio) -> Path:
    return studio.root / ARCHIVE


def archived(studio: Studio) -> list[str]:
    d = archive_dir(studio)
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.exists() else []


def _move(src_root: Path, dst_root: Path, story: str) -> list[str]:
    moved = []
    for rel in _parts(src_root, story):
        src = src_root / rel
        if src.exists():
            dst = dst_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append(str(rel))
    return moved


def archive(studio: Studio, story: str) -> list[str]:
    """Move the story out of the way. Returns what moved."""
    if not story or story.startswith("_") or "/" in story:
        raise ArchiveError(f"Not a story name: {story!r}")
    dest = archive_dir(studio) / story
    if dest.exists():
        raise ArchiveError(f"{story} is already archived: restore that one first")
    if not any((studio.root / rel).exists() for rel in _parts(studio.root, story)):
        raise ArchiveError(f"No story called {story}")
    return _move(studio.root, dest, story)


def restore(studio: Studio, story: str) -> list[str]:
    """Put an archived story back. Refused if the name is in use again."""
    src = archive_dir(studio) / story
    if not src.is_dir():
        raise ArchiveError(f"No archived story called {story}")
    clash = [str(rel) for rel in _parts(studio.root, story) if (studio.root / rel).exists()]
    if clash:
        raise ArchiveError(
            f"A story called {story} exists again ({clash[0]}): archive or rename it first"
        )
    moved = _move(src, studio.root, story)
    shutil.rmtree(src)  # only empty folders are left
    if not any(archive_dir(studio).iterdir()):
        archive_dir(studio).rmdir()
    return moved
