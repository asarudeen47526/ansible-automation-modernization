"""Approved fixes, stored per repository and branch (``approvals.json`` in the data directory).

An approval is a person's decision about one T2/T3 finding: the exact lines to replace and the text to
put there. It is applied by the next conversion of the same repository and branch, and only where the
lines are still unchanged.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

from ..models import Approval

MAX_TEXT = 20_000
MAX_NAME = 100


class ApprovalStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> list[Approval]:
        if not self.path.exists():
            return []
        try:
            return [Approval.model_validate(a) for a in json.loads(self.path.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            return []

    def _write(self, items: list[Approval]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([a.model_dump(mode="json") for a in items], indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def list(self, repo: str | None = None, branch: str | None = None, path: str | None = None) -> list[Approval]:
        with self._lock:
            items = self._read()
        return [
            a
            for a in items
            if (repo is None or a.repo == repo)
            and (branch is None or a.branch == branch)
            and (path is None or a.path == path)
        ]

    def add(self, **fields: object) -> Approval:
        """Store an approval; one for the same finding (repo, branch, path, rule, line) is replaced."""
        a = Approval.model_validate({"id": uuid.uuid4().hex[:8], "approved_at": time.time(), **fields})
        with self._lock:
            items = [
                x
                for x in self._read()
                if (x.repo, x.branch, x.path, x.rule_id, x.line) != (a.repo, a.branch, a.path, a.rule_id, a.line)
            ]
            items.append(a)
            self._write(items)
        return a

    def delete(self, aid: str) -> bool:
        with self._lock:
            items = self._read()
            keep = [a for a in items if a.id != aid]
            if len(keep) == len(items):
                return False
            self._write(keep)
        return True
