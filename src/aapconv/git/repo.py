"""Small git wrapper using plumbing only: no checkout, no working tree, no pushes.

* ``ls_tree`` / ``cat_blobs`` read a branch without checking it out.
* ``write_branch`` builds a commit from a source commit plus changed files in a private index
  and creates ``refs/heads/aap216/<branch>``. It refuses to touch any ref outside the target
  prefix, never force-updates (compare-and-swap on update-ref), and uses the source commit's
  dates and a fixed identity so the same input always produces the same commit id.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

ZERO_OID = "0" * 40


class GitError(Exception):
    pass


class BranchExistsError(GitError):
    pass


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    type: str
    sha: str
    size: int
    path: str


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    tree: str
    parents: tuple[str, ...]
    author_date: str
    committer_date: str


class GitRepo:
    def __init__(self, path: Path) -> None:
        self.path = path

    # ---- plumbing
    def _git(self, *args: str, input: bytes | None = None, env: Mapping[str, str] | None = None) -> bytes:
        cmd = ["git", "-C", str(self.path), "-c", "core.quotepath=off", *args]
        full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", **(env or {})}
        proc = subprocess.run(cmd, input=input, capture_output=True, env=full_env, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise GitError(f"git {args[0]} failed: {err[-1] if err else 'exit ' + str(proc.returncode)}")
        return proc.stdout

    def is_repo(self) -> bool:
        try:
            self._git("rev-parse", "--git-dir")
            return True
        except (GitError, FileNotFoundError):
            return False

    def branches(self) -> dict[str, str]:
        out = self._git("for-each-ref", "--format=%(refname)%00%(objectname)", "refs/heads").decode()
        result: dict[str, str] = {}
        for line in out.splitlines():
            ref, sha = line.split("\0")
            result[ref.removeprefix("refs/heads/")] = sha
        return result

    def rev_parse(self, rev: str) -> str | None:
        try:
            return self._git("rev-parse", "--verify", "--quiet", rev + "^{commit}").decode().strip() or None
        except GitError:
            return None

    def commit_info(self, rev: str) -> CommitInfo:
        out = self._git("show", "-s", "--format=%H%n%T%n%P%n%aI%n%cI", rev).decode().splitlines()
        return CommitInfo(out[0], out[1], tuple(out[2].split()), out[3], out[4])

    def is_ancestor(self, ancestor: str, rev: str) -> bool:
        cmd = ["git", "-C", str(self.path), "merge-base", "--is-ancestor", ancestor, rev]
        return subprocess.run(cmd, capture_output=True, check=False).returncode == 0

    def ls_tree(self, rev: str) -> list[TreeEntry]:
        out = self._git("ls-tree", "-r", "-l", "-z", "--full-tree", rev)
        entries: list[TreeEntry] = []
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, path = record.split(b"\t", 1)
            mode, typ, sha, size = meta.decode().split()
            entries.append(TreeEntry(mode, typ, sha, int(size) if size.isdigit() else 0, path.decode("utf-8")))
        return entries

    def cat_blobs(self, shas: Iterable[str]) -> dict[str, bytes]:
        wanted = sorted(set(shas))
        if not wanted:
            return {}
        out = self._git("cat-file", "--batch", input=("\n".join(wanted) + "\n").encode())
        result: dict[str, bytes] = {}
        pos = 0
        while pos < len(out):
            nl = out.index(b"\n", pos)
            header = out[pos:nl].decode().split()
            if len(header) < 3 or header[1] == "missing":
                raise GitError(f"blob {header[0]} is missing")
            size = int(header[2])
            start = nl + 1
            result[header[0]] = out[start : start + size]
            pos = start + size + 1
        return result

    # ---- writing the target branch
    def write_branch(
        self,
        base_commit: str,
        changes: Mapping[str, tuple[str, bytes]],
        target_branch: str,
        message: str,
        identity: tuple[str, str],
        allowed_prefix: str,
        update_existing: bool = False,
    ) -> tuple[str, bool]:
        """Create (or reuse) ``target_branch`` = base_commit + changes. Returns (commit, created)."""
        if not allowed_prefix or not target_branch.startswith(allowed_prefix):
            raise GitError(f"Refusing to write '{target_branch}': only '{allowed_prefix}*' branches are written.")
        ref = f"refs/heads/{target_branch}"
        base = self.commit_info(base_commit)
        with tempfile.TemporaryDirectory(prefix="aapconv-idx-") as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            self._git("read-tree", base.sha, env=env)
            if changes:
                blob_dir = Path(tmp) / "blobs"
                blob_dir.mkdir()
                paths = sorted(changes)
                files = []
                for i, p in enumerate(paths):
                    f = blob_dir / str(i)
                    f.write_bytes(changes[p][1])
                    files.append(str(f))
                shas = self._git(
                    "hash-object", "-w", "--no-filters", "--stdin-paths", input=("\n".join(files) + "\n").encode()
                )
                sha_list = shas.decode().split()
                info = b"".join(
                    f"{changes[p][0]} {s}\t{p}".encode() + b"\0" for p, s in zip(paths, sha_list, strict=True)
                )
                self._git("update-index", "-z", "--index-info", input=info, env=env)
            tree = self._git("write-tree", env=env).decode().strip()
        existing = self.rev_parse(ref)
        if existing:
            current = self.commit_info(existing)
            if current.tree == tree and self.is_ancestor(base.sha, existing):
                return existing, False
            if not update_existing:
                raise BranchExistsError(
                    f"{target_branch} already exists with different content; set update_existing_branches to add a "
                    "commit on top of it, or delete it."
                )
            parent = existing
        else:
            parent = base.sha
        name, email = identity
        commit_env = {
            "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": base.committer_date,
            "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": base.committer_date,
        }  # fmt: skip
        commit = self._git("commit-tree", tree, "-p", parent, "-F", "-", input=message.encode(), env=commit_env)
        sha = commit.decode().strip()
        self._git("update-ref", "-m", "aapconv convert", ref, sha, existing or ZERO_OID)
        return sha, True

    def export_tree(self, rev: str, dest: Path) -> None:
        """Write the files of ``rev`` to ``dest`` (for static load checks); skips links/submodules."""
        entries = [e for e in self.ls_tree(rev) if e.type == "blob" and e.mode in ("100644", "100755")]
        blobs = self.cat_blobs(e.sha for e in entries)
        root = dest.resolve()
        for e in entries:
            target = (root / e.path).resolve()
            if not str(target).startswith(str(root)):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blobs[e.sha])
