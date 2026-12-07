"""The verification report is readable: lint findings are sorted into blocking / migration / best
practice, each check has plain-language steps and a summary sentence, and the certificate says why
it has its result."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from aapconv.certify import check_review_items, check_views, result_reasons, write_certificate
from aapconv.models import (
    BranchResult,
    BranchVerification,
    Certificate,
    CheckIssue,
    CheckResult,
    CheckStatus,
    IssueCategory,
)
from aapconv.verify.ee import lint_category, load_checks
from aapconv.verify.runner import CommandResult
from aapconv.web.index import file_checks


class Runner:
    def __init__(self, lint: str, syntax_rc: int = 0, syntax_err: str = "") -> None:
        self.lint, self.syntax_rc, self.syntax_err = lint, syntax_rc, syntax_err

    def run(self, argv: Sequence[str], cwd: Path, timeout: int, network: bool = False) -> CommandResult:
        if argv[0] == "ansible-lint":
            return CommandResult(2 if self.lint != "[]" else 0, self.lint, "")
        if argv[1] == "--syntax-check":
            return CommandResult(self.syntax_rc, "", self.syntax_err)
        return CommandResult(0, "", "")


def _lint(*items: tuple[str, str, int]) -> str:
    return json.dumps(
        [
            {"check_name": r, "location": {"path": f, "lines": {"begin": ln}}, "description": f"msg {r}"}
            for r, f, ln in items
        ]
    )


def test_lint_category_mapping() -> None:
    assert lint_category("syntax-check[specific]") == IssueCategory.BLOCKING
    assert lint_category("load-failure") == IssueCategory.BLOCKING
    assert lint_category("fqcn[action-core]") == IssueCategory.MIGRATION
    assert lint_category("deprecated-module") == IssueCategory.MIGRATION
    assert lint_category("deprecated-anything-new") == IssueCategory.MIGRATION
    assert lint_category("name[missing]") == IssueCategory.BEST_PRACTICE
    assert lint_category("yaml[line-length]") == IssueCategory.BEST_PRACTICE


def test_style_only_lint_is_explained(tmp_path: Path) -> None:
    lint = _lint(("name[missing]", "a.yml", 3), ("name[missing]", "b.yml", 4), ("yaml[truthy]", "a.yml", 9))
    res = load_checks(tmp_path, ["site.yml"], Runner(lint), galaxy_install=False, lint_profile="production", timeout=5)
    assert res.status == CheckStatus.FAILED  # lint findings still fail the check; the profile is the knob
    parts = {p.name: p for p in res.parts}
    assert parts["syntax-check"].status == CheckStatus.PASSED and parts["syntax-check"].total == 1
    assert parts["ansible-lint"].status == CheckStatus.FAILED and parts["ansible-lint"].failed == 3
    assert "All 1 playbook load under ansible-core 2.16" in res.summary
    assert "3 findings in 2 files: 0 blocking, 0 migration, 3 best practice" in res.summary
    assert "not migration problems" in res.summary
    assert res.counts() == {"blocking": 0, "migration": 0, "best-practice": 3}
    # the older text details are kept for older readers
    assert "lint: a.yml:3 name[missing]: msg name[missing]" in res.details


def test_blocking_syntax_error_points_at_the_file(tmp_path: Path) -> None:
    err = "ERROR! no action detected\n\nThe error appears to be in '/w/roles/x/tasks/main.yml': line 7, column 3"
    res = load_checks(
        tmp_path,
        ["site.yml"],
        Runner(_lint(("fqcn[action-core]", "a.yml", 2)), syntax_rc=4, syntax_err=err),
        galaxy_install=False,
        lint_profile="production",
        timeout=5,
    )
    syn = [i for i in res.issues if i.source == "syntax-check"]
    assert syn and syn[0].category == IssueCategory.BLOCKING
    assert syn[0].file == "/w/roles/x/tasks/main.yml" and syn[0].line == 7
    assert "0 of 1 pass syntax-check" in res.summary
    assert "not migration problems" not in res.summary  # a migration finding is present


def _check(issues: list[CheckIssue]) -> CheckResult:
    return CheckResult(
        name="loads-under-2.16", title="Loads under ansible-core 2.16", status=CheckStatus.FAILED,
        summary="s", issues=issues,
    )  # fmt: skip


def test_review_items_group_best_practice_by_rule() -> None:
    bp = [CheckIssue(source="ansible-lint", category=IssueCategory.BEST_PRACTICE, rule="name[missing]",
                     file=f"f{n % 3}.yml", line=n, message="m") for n in range(10)]  # fmt: skip
    mig = CheckIssue(source="ansible-lint", category=IssueCategory.MIGRATION, rule="fqcn", file="a.yml", line=2,
                     message="Use FQCN")  # fmt: skip
    items = check_review_items(_check([*bp, mig]))
    assert items[0] == "a.yml:2 [Loads under ansible-core 2.16 · migration] fqcn: Use FQCN"
    assert items[1] == "[Loads under ansible-core 2.16 · best-practice] name[missing]: 10 findings in 3 files"
    assert len(items) == 2


def test_check_views_and_reasons() -> None:
    issues = [
        CheckIssue(
            source="ansible-lint", category=IssueCategory.BEST_PRACTICE, rule="name[missing]", file="a.yml", message="m"
        ),
        CheckIssue(
            source="ansible-lint", category=IssueCategory.BEST_PRACTICE, rule="name[missing]", file="b.yml", message="m"
        ),
        CheckIssue(
            source="ansible-lint", category=IssueCategory.BLOCKING, rule="load-failure", file="c.yml", message="m"
        ),
    ]
    (v,) = check_views([_check(issues)])
    assert v["counts"] == {"blocking": 1, "migration": 0, "best-practice": 2}
    assert v["rules"][0] == {"rule": "name[missing]", "category": "best-practice", "count": 2, "files": 2}
    assert v["issues"][0].category == IssueCategory.BLOCKING  # most important first

    counts = {"error": 0, "not_certified": 0, "review": 0}
    ver = BranchVerification(repo="r", branch="b", target_commit=None, checks=[_check(issues[:2])])
    reasons = result_reasons(BranchResult.REVIEW, counts, ver)
    assert reasons == [
        "Loads under ansible-core 2.16 failed only on 2 best-practice findings from ansible-lint: "
        "style rules, not 2.16 migration problems. Nothing else in this check failed."
    ]
    ok = BranchVerification(repo="r", branch="b", target_commit=None, checks=[])
    assert result_reasons(BranchResult.CERTIFIED, counts, ok) == ["Every check passed and every Ansible file is exact."]


def test_file_checks_use_categories() -> None:
    issues = [
        CheckIssue(source="ansible-lint", category=IssueCategory.BEST_PRACTICE, rule="name[missing]",
                   file="site.yml", line=9, message="All tasks should be named"),
        CheckIssue(source="ansible-lint", category=IssueCategory.MIGRATION, rule="fqcn[action]",
                   file="site.yml", line=4, message="Use FQCN"),
        CheckIssue(source="ansible-lint", category=IssueCategory.MIGRATION, rule="fqcn[action]",
                   file="other.yml", line=1, message="Use FQCN"),
    ]  # fmt: skip
    load = _check(issues).model_dump(mode="json")
    row = {"path": "site.yml", "kind": "play", "verdict": "CERTIFIED", "differences": []}
    by = {c["name"]: c for c in file_checks(row, [load])}
    lint = by["ansible-lint"]
    assert lint["status"] == "failed"
    assert lint["summary"].startswith("2 finding(s) in this file: 0 blocking, 1 migration, 1 best practice.")
    assert lint["excerpt"] == [
        "[Migration] line 4 fqcn[action]: Use FQCN",
        "[Best practice] line 9 name[missing]: All tasks should be named",
    ]
    assert by["equivalence"]["summary"].startswith("Exact:")


def test_certificate_html_explains_the_result(tmp_path: Path) -> None:
    issues = [
        CheckIssue(source="ansible-lint", category=IssueCategory.BEST_PRACTICE, rule="name[missing]",
                   file="a.yml", line=3, message="All tasks should be named"),
    ]  # fmt: skip
    cert = Certificate(
        repo="r", lob="L", branch="main", source_commit=None, target_branch=None, target_commit=None,
        aapconv_version="x", routing_sha256="0" * 64, result=BranchResult.REVIEW, rule_counts={},
        file_counts={"certified": 16}, checks=[_check(issues)], templates_ready=[], owner_test_items=[],
        review_items=[], rollback="r", reasons=["Loads under ansible-core 2.16: only best-practice findings (1)."],
    )  # fmt: skip
    _, html_path = write_certificate(cert, tmp_path, "report")
    html = html_path.read_text("utf-8")
    assert "Why this result" in html and "only best-practice findings (1)." in html
    assert "Loads under ansible-core 2.16" in html and "Best practice: <b>1</b>" in html
    assert "<code>name[missing]</code>" in html and "All tasks should be named" in html
