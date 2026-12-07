"""File index for the Conversions page: every file of the latest run of each repo + branch.

Rows are read from each completed job's ``output/index.json`` (written by ``run_job``; ``results.json``
for older jobs) and kept in memory. Filtering, sorting and paging run on the server, so the page stays
fast with thousands of files across many repo + branch combinations.
"""

from __future__ import annotations

import difflib
import json
import threading
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..rules.order import ORDER

STATES = ("CERTIFIED", "REVIEW", "NOT_CONVERTED")
TIERS = ("T1", "T2", "T3", "INFO")
SEVERITY_TIER = {"error": "T3", "warning": "T2", "info": "INFO"}  # results.json written before 'tier' existed
SORT_KEYS = ("repo", "branch", "path", "status", "rules", "findings", "last_run", "lob")
UPLOAD_BRANCH = "(upload)"
MAX_PAGE = 200


def file_state(status: str, verdict: str | None, kind: str = "") -> str:
    """CERTIFIED: proven equivalent · REVIEW: needs a person · NOT_CONVERTED: failed or not verified.

    collections/requirements.yml is written by R5 and has no original to compare with; the equivalence
    check verifies instead that it lists every collection used, so a written requirements file counts as
    certified (a missing collection makes the branch REVIEW).
    """
    if status == "review" or verdict == "REVIEW":
        return "REVIEW"
    if status in ("converted", "unchanged") and verdict == "CERTIFIED":
        return "CERTIFIED"
    if status == "converted" and verdict is None and kind == "requirements":
        return "CERTIFIED"
    return "NOT_CONVERTED"


def finding_tier(f: Mapping[str, Any]) -> str:
    return str(f.get("tier") or SEVERITY_TIER.get(str(f.get("severity")), "INFO"))


@lru_cache(maxsize=1)
def _covered_by() -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {}
    for cls in ORDER:
        for cid in cls.covers:
            out.setdefault(cid, set()).add(cls.id)
    return {k: frozenset(v) for k, v in out.items()}


def expand_rule(rule: str) -> frozenset[str]:
    """A rule id plus the engine rules that implement it (a catalogue id like C212-06 -> {C212-06, ...})."""
    return frozenset({rule}) | _covered_by().get(rule, frozenset())


def job_meta(job: Mapping[str, Any]) -> dict[str, Any]:
    src = job.get("source") or {}
    repo = str(job.get("name") or "")
    branch = str(src.get("branch") or UPLOAD_BRANCH)
    return {
        "job": job["id"],
        "lob": str(src.get("lob") or "UNASSIGNED"),
        "repo": repo,
        "repo_key": str(src.get("repo_url") or repo),
        "branch": branch,
        "last_run": job.get("finished") or job.get("created"),
        "mode": job.get("mode", "convert"),
    }


def index_rows(meta: Mapping[str, Any], files: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compact rows (no diffs) for one job."""
    rows = []
    for f in files:
        tiers = {t: 0 for t in TIERS}
        for x in f.get("findings", []):
            tiers[finding_tier(x)] += 1
        applied = sorted({c["rule"] for c in f.get("changes", [])})
        seen = sorted(set(applied) | {x["rule"] for x in f.get("findings", [])})
        rows.append(
            {
                "id": f"{meta['job']}:{f['path']}",
                "job": meta["job"],
                "lob": meta["lob"],
                "repo": meta["repo"],
                "branch": meta["branch"],
                "path": f["path"],
                "kind": f.get("kind", ""),
                "file_status": f["status"],
                "status": file_state(f["status"], f.get("verdict"), f.get("kind", "")),
                "rules_applied": applied,
                "changes": len(f.get("changes", [])),
                "findings": tiers,
                "rule_ids": seen,
                "last_run": meta["last_run"],
            }
        )
    return rows


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=64)
def _results_cached(path: str, _mtime: float) -> dict[str, Any]:
    data: dict[str, Any] = _read_json(Path(path))
    return data


def load_results(workdir: Path) -> dict[str, Any] | None:
    p = workdir / "output" / "results.json"
    if not p.exists():
        return None
    return _results_cached(str(p), p.stat().st_mtime)


class FileIndex:
    """In-memory index over the jobs of a :class:`~aapconv.web.jobs.JobManager`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_job: dict[str, tuple[float | None, dict[str, Any], list[dict[str, Any]], int]] = {}
        self._signature: tuple[tuple[str, float | None], ...] = ()
        self._latest: list[dict[str, Any]] = []
        self._latest_jobs: dict[str, dict[str, Any]] = {}

    # -- loading -------------------------------------------------------------------------------
    def _job_rows(self, job: Mapping[str, Any], workdir: Path) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        cached = self._by_job.get(job["id"])
        if cached and cached[0] == job.get("finished"):
            return cached[1], cached[2], cached[3]
        meta = job_meta(job)
        out = workdir / "output"
        rows: list[dict[str, Any]] = []
        if (out / "index.json").exists():
            rows = _read_json(out / "index.json")["files"]
        elif (out / "results.json").exists():
            rows = index_rows(meta, _read_json(out / "results.json").get("files", []))
        scanned = int((job.get("summary") or {}).get("ansible_files") or 0)
        self._by_job[job["id"]] = (job.get("finished"), meta, rows, scanned)
        return meta, rows, scanned

    def refresh(self, jobs: Iterable[tuple[Mapping[str, Any], Path]]) -> None:
        done = sorted(((j, wd) for j, wd in jobs if j.get("status") == "completed"), key=lambda x: x[0]["created"])
        sig = tuple((j["id"], j.get("finished")) for j, _ in done)
        with self._lock:
            if sig == self._signature:
                return
            latest: dict[tuple[str, str], tuple[Mapping[str, Any], Path]] = {}
            for j, wd in done:  # oldest first, so the newest run of a repo + branch wins
                m = job_meta(j)
                if m["mode"] == "test":  # a test of converted content never replaces the conversion
                    continue
                latest[(m["repo_key"], m["branch"])] = (j, wd)
            ids = {j["id"] for j, _ in done}
            self._by_job = {k: v for k, v in self._by_job.items() if k in ids}
            rows: list[dict[str, Any]] = []
            jobs_meta: dict[str, dict[str, Any]] = {}
            for j, wd in latest.values():
                meta, r, scanned = self._job_rows(j, wd)
                rows.extend(r)
                jobs_meta[j["id"]] = {**meta, "files_scanned": scanned}
            for j, wd in done:  # older runs stay reachable through the 'job' filter
                self._job_rows(j, wd)
            self._latest, self._latest_jobs, self._signature = rows, jobs_meta, sig

    # -- queries -------------------------------------------------------------------------------
    def _rows_for(self, job: str | None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        if not job:
            return self._latest, self._latest_jobs
        cached = self._by_job.get(job)
        if not cached:
            return [], {}
        _f, meta, rows, scanned = cached
        return rows, {job: {**meta, "files_scanned": scanned}}

    def query(self, params: Mapping[str, str]) -> dict[str, Any]:
        with self._lock:
            rows, jobs = self._rows_for(params.get("job") or None)
        facets = {
            "lobs": sorted({r["lob"] for r in rows}),
            "repos": sorted({r["repo"] for r in rows}),
            "branches": sorted({r["branch"] for r in rows}),
            "rules": sorted({x for r in rows for x in r["rule_ids"]}),
        }
        sel = filter_rows(rows, params)
        key = params.get("sort") or "path"
        if key not in SORT_KEYS:
            key = "path"
        desc = params.get("dir") == "desc"
        sel = sorted(sel, key=lambda r: (_sort_value(r, key), r["repo"], r["branch"], r["path"]), reverse=desc)
        size = max(1, min(MAX_PAGE, _int(params.get("size"), 50)))
        pages = max(1, -(-len(sel) // size))
        page = max(1, min(pages, _int(params.get("page"), 1)))
        job_ids = {r["job"] for r in sel}
        summary = {
            "repos": len({(r["repo"]) for r in sel}),
            "repo_branches": len({(r["repo"], r["branch"]) for r in sel}),
            "files_scanned": sum(jobs[j]["files_scanned"] for j in job_ids if j in jobs),
            "files": len(sel),
            **{s.lower(): sum(1 for r in sel if r["status"] == s) for s in STATES},
        }
        return {
            "rows": sel[(page - 1) * size : page * size],
            "total": len(sel),
            "page": page,
            "pages": pages,
            "size": size,
            "sort": key,
            "dir": "desc" if desc else "asc",
            "summary": summary,
            "facets": facets,
        }

    def rule_file_counts(self, rule_sets: Mapping[str, frozenset[str]]) -> dict[str, int]:
        """For each key, the number of files (latest runs) whose rules intersect the key's rule set."""
        with self._lock:
            rows = self._latest
        return {k: sum(1 for r in rows if not s.isdisjoint(r["rule_ids"])) for k, s in rule_sets.items()}

    def has_data(self) -> bool:
        with self._lock:
            return bool(self._latest_jobs)


def _int(v: str | None, default: int) -> int:
    try:
        return int(v) if v is not None else default
    except ValueError:
        return default


def _sort_value(r: Mapping[str, Any], key: str) -> Any:
    if key == "rules":
        return len(r["rules_applied"])
    if key == "findings":
        f = r["findings"]
        return (f["T3"], f["T2"], f["T1"], f["INFO"])
    if key == "status":
        return STATES.index(r["status"])
    if key == "last_run":
        return r["last_run"] or 0
    return str(r[key]).lower()


def filter_rows(rows: Iterable[dict[str, Any]], p: Mapping[str, str]) -> list[dict[str, Any]]:
    lob, repo, branch = p.get("lob"), p.get("repo"), p.get("branch")
    status, tier, q = p.get("status"), p.get("tier"), (p.get("q") or "").strip().lower()
    rules = expand_rule(p["rule"].strip()) if p.get("rule", "").strip() else None
    out = []
    for r in rows:
        if lob and r["lob"] != lob:
            continue
        if repo and r["repo"] != repo:
            continue
        if branch and r["branch"] != branch:
            continue
        if status and r["status"] != status:
            continue
        if tier and not r["findings"].get(tier):
            continue
        if rules is not None and rules.isdisjoint(r["rule_ids"]):
            continue
        if q and q not in r["path"].lower():
            continue
        out.append(r)
    return out


# -- file detail ---------------------------------------------------------------------------------
def split_full_diff(full_diff: str) -> tuple[list[str], list[str]]:
    """Old and new file lines from a whole-file unified diff (one hunk with full context)."""
    old: list[str] = []
    new: list[str] = []
    body = False
    for line in full_diff.splitlines():
        if line.startswith("@@"):
            body = True
            continue
        if not body or line.startswith("\\"):
            continue
        tag, text = line[:1], line[1:]
        if tag in (" ", "-"):
            old.append(text)
        if tag in (" ", "+"):
            new.append(text)
    return old, new


def diff_blocks(old: list[str], new: list[str], changes: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Changed blocks (1-based, inclusive line ranges) with the ids of the rules that caused them.

    A ledger entry's line is its line in the original file. An entry that falls in no block (for example a
    line added at the end of a file) is attached to the nearest block, so every change has a badge.
    """
    blocks: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag != "equal":
            blocks.append({"old_start": i1 + 1, "old_end": i2, "new_start": j1 + 1, "new_end": j2, "rules": []})
    if not blocks:
        return blocks
    for c in changes:
        line = int(c.get("line") or 0)
        hit = next((b for b in blocks if b["old_start"] <= line <= max(b["old_end"], b["old_start"])), None)
        if hit is None:
            hit = min(blocks, key=lambda b: abs(b["old_start"] - line))
        if c["rule"] not in hit["rules"]:
            hit["rules"].append(c["rule"])
    for b in blocks:
        b["rules"].sort()
    return blocks


CHECK_LABELS = {
    "equivalence": "Equivalence: conversion is exact",
    "syntax-check": "Loads under 2.16 (syntax-check, list-tasks)",
    "ansible-lint": "ansible-lint (blocking / migration / best practice)",
    "modules-and-arguments": "Modules and arguments resolve",
    "template-readiness": "AAP job templates ready",
}


_CAT_LABEL = {
    "blocking": "Blocking",
    "migration": "Migration",
    "environment": "Not checked (server)",
    "best-practice": "Best practice",
}
_CAT_ORDER = {k: n for n, k in enumerate(_CAT_LABEL)}


def _from_issues(name: str, issues: list[Mapping[str, Any]], ok: str) -> dict[str, Any]:
    """One check for one file from its categorised issues: content problems fail it; problems caused only
    by the check server (a collection not installed) leave it 'not run'."""
    issues = sorted(issues, key=lambda i: (_CAT_ORDER.get(str(i.get("category")), 9), int(i.get("line") or 0)))
    env = [i for i in issues if i.get("category") == "environment"]
    content = [i for i in issues if i.get("category") != "environment"]
    excerpt = [
        f"[{_CAT_LABEL.get(str(i.get('category')), '?')}] line {i.get('line') or '?'} "
        f"{i.get('rule') or i.get('source')}: {i.get('message')}"
        for i in issues[:50]
    ]
    if content:
        n = {k: sum(1 for i in content if i.get("category") == k) for k in _CAT_LABEL if k != "environment"}
        summary = (
            f"{len(content)} finding(s) in this file: "
            + ", ".join(f"{v} {_CAT_LABEL[k].lower()}" for k, v in n.items())
            + "."
        )
        if n.get("best-practice") == len(content):
            summary += " All are style rules of the lint profile, not 2.16 migration problems."
        status = "failed"
    elif env:
        status, summary = "not-run", ""
    else:
        return {"name": name, "status": "passed", "summary": ok, "excerpt": []}
    if env:
        missing = sorted(
            {str(i.get("message", "")).split()[1] for i in env if str(i.get("message", "")).startswith("collection ")}
        )
        what = f"collection {', '.join(missing)} not installed" if missing else "check environment problem"
        summary += f" {len(env)} item(s) not checked: {what} on the check server (not a conversion problem)."
    return {"name": name, "status": status, "summary": summary.strip(), "excerpt": excerpt}


def file_checks(row: Mapping[str, Any], checks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The branch's checks seen from one file: pass/fail/not-run and the output lines about this file."""
    path = str(row["path"])
    by = {c["name"]: c for c in checks}
    out: list[dict[str, Any]] = []
    verdict = row.get("verdict")
    diffs = [f"{d['path']}: expected {d['original']} · found {d['converted']}" for d in row.get("differences", [])]
    out.append(
        {
            "name": "equivalence",
            "status": {"CERTIFIED": "passed", "REVIEW": "failed"}.get(str(verdict), "not-run"),
            "summary": {
                "CERTIFIED": "Exact: equals the original with only the rule changes applied (compared as data).",
                "REVIEW": f"Not exact: {len(diffs)} difference(s) from the original plus the rule changes.",
            }.get(str(verdict), "This file is not verified for equivalence (not a YAML Ansible file)."),
            "excerpt": diffs[:50],
        }
    )

    def mine(lines: Iterable[str], *prefixes: str) -> list[str]:
        return [ln for ln in lines if any(ln.startswith(p + path + ":") for p in prefixes)]

    load = by.get("loads-under-2.16")
    mods = by.get("modules-and-arguments")
    if load is None or (load["status"] == "not-run" and not load.get("issues")):
        why = load["summary"] if load else "Not run."
        out.append({"name": "syntax-check", "status": "not-run", "summary": why, "excerpt": []})
        out.append({"name": "ansible-lint", "status": "not-run", "summary": why, "excerpt": []})
    elif "issues" in load:
        issues = [i for i in load["issues"] if i.get("file") == path]
        glob_env = [i for i in load["issues"] if i.get("source") == "collection-install"]
        syn = [i for i in issues if i.get("source") in ("syntax-check", "list-tasks")] + glob_env
        ok = (
            "This playbook passes syntax-check and list-tasks."
            if row.get("kind") == "play"
            else "No problem reported for this file (checked through the playbooks that use it)."
        )
        out.append(_from_issues("syntax-check", syn, ok))
        lint = [i for i in issues if i.get("source") == "ansible-lint"]
        out.append(_from_issues("ansible-lint", lint, "No findings in this file."))
    else:  # older runs: only the text details
        details = list(load.get("details", []))
        global_fail = [d for d in details if d.startswith("ansible-galaxy")]
        syn_d = [d for d in details if ("--syntax-check" in d or "--list-tasks" in d) and d.startswith(path + ":")]
        bad = syn_d + global_fail
        out.append(
            {
                "name": "syntax-check",
                "status": "failed" if bad else "passed",
                "summary": f"{len(bad)} problem(s) for this file." if bad else "No problem reported for this file.",
                "excerpt": bad[:50],
            }
        )
        lint_d = mine(details, "lint: ") + [d for d in details if d.startswith("ansible-lint could not run")]
        out.append(
            {
                "name": "ansible-lint",
                "status": "failed" if lint_d else "passed",
                "summary": f"{len(lint_d)} finding(s) in this file." if lint_d else "No findings in this file.",
                "excerpt": lint_d[:50],
            }
        )
    if mods is None or (mods["status"] == "not-run" and not mods.get("issues")):
        out.append(
            {
                "name": "modules-and-arguments",
                "status": "not-run",
                "summary": mods["summary"] if mods else "Not run.",
                "excerpt": [],
            }
        )
    elif "issues" in mods:
        mine_i = [i for i in mods["issues"] if i.get("file") == path or not i.get("file")]
        out.append(
            _from_issues("modules-and-arguments", mine_i, "Every module, option and plugin in this file resolves.")
        )
    else:
        m = mine(mods.get("details", []), "") + [d for d in mods.get("details", []) if d.startswith("ansible-doc")]
        out.append(
            {
                "name": "modules-and-arguments",
                "status": "failed" if m else "passed",
                "summary": f"{len(m)} problem(s): these fail at run time under 2.16."
                if m
                else "Every module, option and plugin in this file resolves.",
                "excerpt": m[:50],
            }
        )
    tpl = by.get("template-readiness")
    out.append(
        {
            "name": "template-readiness",
            "status": tpl["status"] if tpl else "not-run",
            "summary": (tpl["summary"] if tpl else "Not run.") + " (checked per branch)",
            "excerpt": [d for d in (tpl.get("details", []) if tpl else []) if path in d][:50],
        }
    )
    for c in out:
        c["label"] = CHECK_LABELS[c["name"]]
    return out


CERT_FIELDS = (
    "repo",
    "lob",
    "branch",
    "source_commit",
    "target_branch",
    "target_commit",
    "aapconv_version",
    "routing_sha256",
    "result",
    "file_counts",
    "rule_counts",
    "rollback",
)


def file_detail(job: Mapping[str, Any], results: Mapping[str, Any], path: str) -> dict[str, Any] | None:
    row = next((f for f in results.get("files", []) if f["path"] == path), None)
    if row is None:
        return None
    meta = job_meta(job)
    cert = results.get("certificate") or {}
    d = dict(row)
    d.update(
        {
            "id": f"{meta['job']}:{path}",
            "state": file_state(row["status"], row.get("verdict"), row.get("kind", "")),
            "findings": [{**f, "tier": finding_tier(f)} for f in row.get("findings", [])],
        }
    )
    if row.get("full_diff"):
        old, new = split_full_diff(row["full_diff"])
        d["blocks"] = diff_blocks(old, new, row.get("changes", []))
    else:
        d["blocks"] = []
    return {
        "file": d,
        "job": {**meta, "name": job.get("name"), "result": (job.get("summary") or {}).get("result")},
        "checks": file_checks(row, cert.get("checks") or (job.get("summary") or {}).get("checks", [])),
        "certificate": {
            **{k: cert.get(k) for k in CERT_FIELDS},
            "checks": [{k: c.get(k) for k in ("name", "status", "summary")} for c in cert.get("checks", [])],
            "review_items": len(cert.get("review_items", [])),
            "owner_test_items": cert.get("owner_test_items", [])[:20],
        },
    }
