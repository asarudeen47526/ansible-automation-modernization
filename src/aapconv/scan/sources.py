"""Where file content comes from: a git commit (no checkout) or a plain directory."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..git import GitRepo


@dataclass(frozen=True)
class SourceFile:
    path: str
    blob: str
    mode: str
    size: int


def blob_id(data: bytes) -> str:
    """The git blob id of ``data`` (same value git uses, so directory and git scans dedupe alike)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


class Source(Protocol):
    def list_files(self) -> tuple[list[SourceFile], list[str]]:
        """Regular files, plus paths skipped for safety (symlinks, submodules)."""
        ...

    def read(self, blobs: Iterable[str]) -> dict[str, bytes]: ...


class GitSource:
    def __init__(self, repo: GitRepo, commit: str) -> None:
        self.repo = repo
        self.commit = commit

    def list_files(self) -> tuple[list[SourceFile], list[str]]:
        files, skipped = [], []
        for e in self.repo.ls_tree(self.commit):
            if e.type == "blob" and e.mode in ("100644", "100755"):
                files.append(SourceFile(e.path, e.sha, e.mode, e.size))
            else:
                skipped.append(f"{e.path} ({'symlink' if e.mode == '120000' else e.type})")
        return files, skipped

    def read(self, blobs: Iterable[str]) -> dict[str, bytes]:
        return self.repo.cat_blobs(blobs)


class DirSource:
    """A directory tree (uploaded ZIP, CI workspace). ``.git`` and symlinks are skipped."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._by_blob: dict[str, Path] = {}

    def list_files(self) -> tuple[list[SourceFile], list[str]]:
        files, skipped = [], []
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d != ".git")
            base = Path(dirpath)
            for d in list(dirnames):
                if (base / d).is_symlink():
                    skipped.append(f"{(base / d).relative_to(self.root).as_posix()} (symlink)")
                    dirnames.remove(d)
            for name in sorted(filenames):
                p = base / name
                rel = p.relative_to(self.root).as_posix()
                if p.is_symlink():
                    skipped.append(f"{rel} (symlink)")
                    continue
                data = p.read_bytes()
                sha = blob_id(data)
                self._by_blob[sha] = p
                mode = "100755" if os.access(p, os.X_OK) and os.name != "nt" else "100644"
                files.append(SourceFile(rel, sha, mode, len(data)))
        return files, skipped

    def read(self, blobs: Iterable[str]) -> dict[str, bytes]:
        if not self._by_blob:
            self.list_files()
        return {b: self._by_blob[b].read_bytes() for b in blobs}
