"""File index behind the Conversions page: latest run per repo + branch, filters, sort, paging, file detail."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

import pytest

from aapconv.rules.order import ORDER
from aapconv.web.index import (
    FileIndex,
    diff_blocks,
    expand_rule,
    file_checks,
    file_detail,
    file_state,
    index_rows,
    job_meta,
    split_full_diff,
)


def _row(
    path: str, status: str, verdict: str | None, changes: list[str] = (), findings: list[str] = ()
) -> dict[str, Any]:  # type: ignore[assignment]
    return {
        "path": path,
        "kind": "play",
        "status": status,
        "verdict": verdict,
        "changes": [{"line": 1, "rule": r, "message": "m"} for r in changes],
        "findings": [
            {"line": 2, "rule": r.split("@")[0], "tier": r.split("@")[1], "severity": "warning", "message": "f"}
            for r in findings
        ],
        "differences": [],
        "diff": "",
        "full_diff": "",
    }


def _job(
    root: Path,
    jid: str,
    name: str,
    branch: str | None,
    created: float,
    rows: list[dict[str, Any]],
    lob: str = "UNASSIGNED",
    index_json: bool = True,
) -> tuple[dict[str, Any], Path]:
    wd = root / jid
    (wd / "output").mkdir(parents=True)
    src: dict[str, Any] = (
        {"type": "scm", "branch": branch, "repo_url": f"https://scm/{name}.git", "lob": lob}
        if branch
        else {"type": "upload", "filename": f"{name}.zip", "lob": lob}
    )
    job = {
        "id": jid,
        "name": name,
        "status": "completed",
        "mode": "convert",
        "created": created,
        "finished": created + 5,
        "source": src,
        "summary": {"ansible_files": len(rows) + 1},
    }
    (wd / "output" / "results.json").write_text(json.dumps({"files": rows, "certificate": {}}), encoding="utf-8")
    if index_json:
        (wd / "output" / "index.json").write_text(
            json.dumps({"files": index_rows(job_meta(job), rows)}), encoding="utf-8"
        )
    return job, wd


@pytest.fixture
def idx(tmp_path: Path) -> FileIndex:
    jobs = [
        _job(
            tmp_path, "j1", "payments", "main", 100, [_row("old.yml", "converted", "CERTIFIED", ["R1"])]
        ),  # superseded
        _job(
            tmp_path,
            "j2",
            "payments",
            "main",
            200,
            [
                _row("site.yml", "converted", "CERTIFIED", ["R1", "R1", "C212-06"]),
                _row("roles/db/tasks/main.yml", "review", "REVIEW", ["R1"], ["R6@T3", "C212-13@T2"]),
                _row("filter_plugins/x.py", "unchanged", None, [], ["R7@T3"]),
            ],
            lob="Retail",
        ),
        _job(tmp_path, "j3", "payments", "develop", 300, [_row("site.yml", "failed", None)], lob="Retail"),
        _job(
            tmp_path,
            "j4",
            "cards",
            None,
            400,
            [_row("deploy.yml", "unchanged", "CERTIFIED", [], ["F1@INFO"])],
            index_json=False,
        ),  # older job: rows built from results.json
    ]
    i = FileIndex()
    i.refresh(jobs)
    return i


def test_file_state() -> None:
    assert file_state("converted", "CERTIFIED") == "CERTIFIED"
    assert file_state("unchanged", "CERTIFIED") == "CERTIFIED"
    assert file_state("review", "REVIEW") == "REVIEW"
    assert file_state("converted", "REVIEW") == "REVIEW"
    assert file_state("failed", None) == "NOT_CONVERTED"
    assert file_state("unchanged", None) == "NOT_CONVERTED"  # not verified
    assert file_state("converted", None, "requirements") == "CERTIFIED"  # written by R5, checked by equivalence
    assert file_state("converted", None, "plugin") == "NOT_CONVERTED"


def test_latest_run_per_repo_and_branch(idx: FileIndex) -> None:
    d = idx.query({})
    assert d["total"] == 5
    assert {(r["repo"], r["branch"], r["path"]) for r in d["rows"]} == {
        ("payments", "main", "site.yml"),
        ("payments", "main", "roles/db/tasks/main.yml"),
        ("payments", "main", "filter_plugins/x.py"),
        ("payments", "develop", "site.yml"),
        ("cards", "(upload)", "deploy.yml"),
    }
    s = d["summary"]
    assert (s["repos"], s["repo_branches"], s["files_scanned"]) == (2, 3, 4 + 2 + 2)
    assert (s["certified"], s["review"], s["not_converted"]) == (2, 1, 2)
    assert d["facets"]["lobs"] == ["Retail", "UNASSIGNED"] and d["facets"]["branches"] == [
        "(upload)",
        "develop",
        "main",
    ]
    old = idx.query({"job": "j1"})  # older runs stay reachable by job
    assert [r["path"] for r in old["rows"]] == ["old.yml"]


def test_filters(idx: FileIndex) -> None:
    q = lambda **p: sorted(r["path"] for r in idx.query(p)["rows"])  # noqa: E731
    assert q(status="REVIEW") == ["roles/db/tasks/main.yml"]
    assert q(status="NOT_CONVERTED") == ["filter_plugins/x.py", "site.yml"]
    assert q(lob="Retail", branch="main") == ["filter_plugins/x.py", "roles/db/tasks/main.yml", "site.yml"]
    assert q(repo="cards") == ["deploy.yml"]
    assert q(tier="T3") == ["filter_plugins/x.py", "roles/db/tasks/main.yml"]
    assert q(tier="INFO") == ["deploy.yml"]
    assert q(q="ROLES/") == ["roles/db/tasks/main.yml"]
    assert q(rule="C212-13") == ["roles/db/tasks/main.yml"]  # a finding's rule
    assert q(rule="R1") == ["roles/db/tasks/main.yml", "site.yml"]  # a change's rule
    assert q(rule="COL-02") == ["roles/db/tasks/main.yml", "site.yml"]  # catalogue id -> R1 implements it


def test_expand_rule() -> None:
    implements = {c.id for c in ORDER if "COL-01" in c.covers}
    assert expand_rule("COL-01") == {"COL-01", *implements} and "R1" in implements
    assert expand_rule("R1") == {"R1"}


def test_sort_and_paging(idx: FileIndex) -> None:
    d = idx.query({"sort": "findings", "dir": "desc", "size": "2"})
    assert [r["path"] for r in d["rows"]] == ["roles/db/tasks/main.yml", "filter_plugins/x.py"]
    assert (d["page"], d["pages"], d["size"], d["total"]) == (1, 3, 2, 5)
    last = idx.query({"sort": "findings", "dir": "desc", "size": "2", "page": "3"})
    assert len(last["rows"]) == 1 and last["page"] == 3
    assert idx.query({"size": "2", "page": "99"})["page"] == 3  # clamped
    assert idx.query({"sort": "repo"})["rows"][0]["repo"] == "cards"
    assert idx.query({"sort": "last_run", "dir": "desc"})["rows"][0]["repo"] == "cards"
    assert idx.query({"sort": "rules", "dir": "desc"})["rows"][0]["rules_applied"] == ["C212-06", "R1"]
    assert idx.query({"sort": "nonsense"})["sort"] == "path"
    assert idx.query({"size": "100000"})["size"] == 200


def test_rule_file_counts(idx: FileIndex) -> None:
    counts = idx.rule_file_counts({"a": expand_rule("COL-02"), "b": frozenset({"R7"}), "c": frozenset()})
    assert counts == {"a": 2, "b": 1, "c": 0}


def test_refresh_picks_up_new_and_deleted_jobs(tmp_path: Path) -> None:
    a = _job(tmp_path, "a", "r", "main", 1, [_row("x.yml", "converted", "CERTIFIED")])
    i = FileIndex()
    i.refresh([a])
    assert i.query({})["total"] == 1
    b = _job(tmp_path, "b", "r", "main", 2, [_row("x.yml", "review", "REVIEW"), _row("y.yml", "review", "REVIEW")])
    i.refresh([a, b])
    assert i.query({})["total"] == 2 and i.query({})["summary"]["review"] == 2
    i.refresh([a])
    assert i.query({})["total"] == 1
    running = ({**b[0], "status": "running"}, b[1])
    i.refresh([a, running])
    assert i.query({})["summary"]["certified"] == 1


def _full(old: str, new: str) -> str:
    a, b = old.splitlines(True), new.splitlines(True)
    return "".join(difflib.unified_diff(a, b, "a/f", "b/f", n=max(len(a), len(b))))


def test_diff_blocks_carry_the_rule_that_changed_them() -> None:
    old = "- hosts: all\n  tasks:\n  - yum: name=x\n    when: '{{ a }}'\n  - debug: msg=1\n"
    new = "- hosts: all\n  tasks:\n  - ansible.builtin.yum: name=x\n    when: a\n  - ansible.builtin.debug: msg=1\n"
    a, b = split_full_diff(_full(old, new))
    assert a == old.splitlines() and b == new.splitlines()
    changes = [
        {"line": 3, "rule": "R1"},
        {"line": 4, "rule": "C214-01"},
        {"line": 5, "rule": "R1"},
        {"line": 99, "rule": "R5"},
    ]
    blocks = diff_blocks(a, b, changes)
    assert [(x["old_start"], x["old_end"]) for x in blocks] == [(3, 5)]
    assert blocks[0]["rules"] == ["C214-01", "R1", "R5"]  # R5 (no matching line) goes to the nearest block
    old2 = "a\nb\nc\nd\ne\nf\n"
    blocks2 = diff_blocks(
        old2.splitlines(), "A\nb\nc\nd\ne\nF\n".splitlines(), [{"line": 1, "rule": "X"}, {"line": 6, "rule": "Y"}]
    )
    assert [(x["old_start"], x["rules"]) for x in blocks2] == [(1, ["X"]), (6, ["Y"])]
    assert diff_blocks(["a"], ["a"], [{"line": 1, "rule": "X"}]) == []


def test_file_checks_pick_this_files_lines() -> None:
    row = {
        "path": "site.yml",
        "kind": "play",
        "verdict": "REVIEW",
        "differences": [{"path": "[0].tasks[1].when", "original": "a", "converted": "b"}],
    }
    checks = [
        {"name": "equivalence", "status": "failed", "summary": "", "details": []},
        {
            "name": "loads-under-2.16",
            "status": "failed",
            "summary": "2 problem(s).",
            "details": [
                "site.yml: ansible-playbook --syntax-check failed: boom",
                "other.yml: ansible-playbook --list-tasks failed: x",
                "lint: site.yml:4 fqcn[action]: use FQCN",
                "lint: other.yml:1 name[missing]: x",
            ],
        },
        {
            "name": "modules-and-arguments",
            "status": "failed",
            "summary": "",
            "details": ["other.yml:3 module 'foo' does not resolve"],
        },
        {"name": "template-readiness", "status": "not-run", "summary": "Not run: no AAP url.", "details": []},
    ]
    by = {c["name"]: c for c in file_checks(row, checks)}
    assert list(by) == ["equivalence", "syntax-check", "ansible-lint", "modules-and-arguments", "template-readiness"]
    assert by["equivalence"]["status"] == "failed" and "expected a" in by["equivalence"]["excerpt"][0]
    assert by["syntax-check"]["status"] == "failed" and by["syntax-check"]["excerpt"] == [checks[1]["details"][0]]
    assert by["ansible-lint"]["status"] == "failed" and by["ansible-lint"]["excerpt"] == [
        "lint: site.yml:4 fqcn[action]: use FQCN"
    ]
    assert by["modules-and-arguments"]["status"] == "passed"  # the failure is in another file
    assert by["template-readiness"]["status"] == "not-run"
    skipped = file_checks(
        {"path": "x.py", "kind": "plugin", "verdict": None},
        [{"name": "loads-under-2.16", "status": "not-run", "summary": "Not run: no EE.", "details": []}],
    )
    assert [c["status"] for c in skipped] == ["not-run"] * 5


def test_file_detail(tmp_path: Path) -> None:
    old, new = "- yum: name=x\n", "- ansible.builtin.yum: name=x\n"
    row = {**_row("t.yml", "converted", "CERTIFIED", ["R1"]), "full_diff": _full(old, new)}
    job, _wd = _job(tmp_path, "jx", "repo", "main", 1, [row])
    results = {
        "files": [row],
        "certificate": {
            "repo": "repo",
            "branch": "main",
            "result": "CERTIFIED",
            "checks": [],
            "review_items": ["a"],
            "owner_test_items": ["b"],
        },
    }
    d = file_detail(job, results, "t.yml")
    assert d is not None
    assert d["file"]["id"] == "jx:t.yml" and d["file"]["state"] == "CERTIFIED"
    assert d["file"]["blocks"] == [{"old_start": 1, "old_end": 1, "new_start": 1, "new_end": 1, "rules": ["R1"]}]
    assert d["job"]["branch"] == "main" and d["certificate"]["review_items"] == 1
    assert file_detail(job, results, "nope.yml") is None
