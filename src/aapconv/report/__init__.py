"""Report: JSON metrics per LOB, repo and branch for the AAP Lifecycle Manager utility."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from .. import TARGET, __version__
from ..models import BranchResult, Certificate

SCHEMA = "aapconv.metrics/v1"


def _branch_row(c: Certificate) -> dict[str, Any]:
    fc = c.file_counts
    return {
        "branch": c.branch,
        "target_branch": c.target_branch,
        "target_commit": c.target_commit,
        "result": c.result.value,
        "files": fc.get("ansible_files", 0),
        "converted": fc.get("converted", 0),
        "certified": fc.get("certified", 0),
        "review": fc.get("review", 0) + fc.get("error", 0),
        "rule_counts": c.rule_counts,
        "templates": len(c.templates_ready),
        "templates_ready": sum(1 for t in c.templates_ready if t.ready),
    }


def _totals(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(rows)
    results = Counter(r["result"] for r in rows)
    return {
        "branches": len(rows),
        "branches_certified": results[BranchResult.CERTIFIED.value],
        "branches_incomplete": results[BranchResult.INCOMPLETE.value],
        "branches_review": results[BranchResult.REVIEW.value],
        "files": sum(r["files"] for r in rows),
        "files_converted": sum(r["converted"] for r in rows),
        "files_certified": sum(r["certified"] for r in rows),
        "files_review": sum(r["review"] for r in rows),
        "templates": sum(r["templates"] for r in rows),
        "templates_ready": sum(r["templates_ready"] for r in rows),
    }


def build_metrics(certificates: Iterable[Certificate]) -> dict[str, Any]:
    by_lob: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for c in certificates:
        by_lob[c.lob][c.repo].append(_branch_row(c))
    lobs = []
    all_rows: list[dict[str, Any]] = []
    for lob in sorted(by_lob):
        repos = []
        lob_rows: list[dict[str, Any]] = []
        for repo in sorted(by_lob[lob]):
            rows = sorted(by_lob[lob][repo], key=lambda r: r["branch"])
            repos.append({"repo": repo, "totals": _totals(rows), "branches": rows})
            lob_rows.extend(rows)
        lobs.append({"lob": lob, "totals": _totals(lob_rows), "repos": repos})
        all_rows.extend(lob_rows)
    return {
        "schema": SCHEMA,
        "generator": f"aapconv {__version__}",
        "target": TARGET,
        "totals": _totals(all_rows),
        "lobs": lobs,
    }
