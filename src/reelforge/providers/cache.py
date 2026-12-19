"""Content-hash cache: same model + prompt + refs + params → reuse the file, never pay twice."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path


def content_hash(model: str, prompt: str, refs: list[Path], params: dict) -> str:
    """Hash of everything that determines the output. References are hashed by their bytes,
    so editing a reference image (or swapping one for another) invalidates the cache."""
    key = {
        "model": model,
        "prompt": prompt,
        "refs": [hashlib.sha256(Path(r).read_bytes()).hexdigest() for r in refs],
        "params": params,
    }
    blob = json.dumps(key, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()


class FileCache:
    def __init__(self, root: Path, suffix: str = ".png"):
        self.root, self.suffix = root, suffix

    def path(self, key: str) -> Path:
        return self.root / f"{key}{self.suffix}"

    def get(self, key: str) -> Path | None:
        p = self.path(key)
        return p if p.exists() else None

    def put(self, key: str, data: bytes) -> Path:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)  # atomic: a crash never leaves a half-written cache entry
        return p

    def copy_to(self, key: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.path(key), dest)
        return dest
