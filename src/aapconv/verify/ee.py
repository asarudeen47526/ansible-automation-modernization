"""Check 2, loads under 2.16 (inside the EE): collection install, syntax-check, list-tasks, lint.

All commands are static: ``--syntax-check`` and ``--list-tasks`` parse and resolve the playbook
without connecting to any host; ansible-lint runs offline and in report mode (no ``--fix``).

The result has one part per step and one issue per problem. ansible-lint findings are sorted into
categories so a reader can tell "will not load under 2.16" from "style rule of the chosen profile".
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..models import CheckIssue, CheckPart, CheckResult, CheckStatus, IssueCategory
from .runner import CommandResult, CommandRunner

NAME = "loads-under-2.16"

# ansible-lint rule ids (the part before "[") -> category. Reporting only; the conversion never uses this.
_BLOCKING_RULES = ("syntax-check", "load-failure", "parser-error", "internal-error", "args", "schema")
_MIGRATION_RULES = (
    "fqcn",
    "deprecated-bare-vars",
    "deprecated-command-syntax",
    "deprecated-local-action",
    "deprecated-module",
    "no-jinja-when",
    "jinja",
    "meta-runtime",
    "warning",
    "galaxy",
    "sanity",
)
CATEGORY_LABEL = {
    IssueCategory.BLOCKING: "Blocking",
    IssueCategory.MIGRATION: "Migration",
    IssueCategory.BEST_PRACTICE: "Best practice",
}


def lint_category(rule: str) -> IssueCategory:
    base = rule.split("[", 1)[0]
    if base in _BLOCKING_RULES:
        return IssueCategory.BLOCKING
    if base in _MIGRATION_RULES or base.startswith("deprecated-"):
        return IssueCategory.MIGRATION
    return IssueCategory.BEST_PRACTICE


def _tail(result: CommandResult, limit: int = 3) -> str:
    lines = [ln for ln in (result.stderr or result.stdout).strip().splitlines() if ln.strip()]
    return " | ".join(lines[-limit:])[:500]


def _lint_items(stdout: str) -> list[dict[str, Any]] | None:
    start = stdout.find("[")
    if start < 0:
        return []
    try:
        items = json.loads(stdout[start:])
    except json.JSONDecodeError:
        return None
    return [i for i in items if isinstance(i, dict)]


def _line(loc: dict[str, Any]) -> int:
    lines = loc.get("lines", {}) or {}
    line = lines.get("begin", 1)
    if isinstance(line, dict):
        line = line.get("line", 1)
    return int(line) if isinstance(line, int) else 1


def lint_issues(stdout: str) -> list[CheckIssue] | None:
    """ansible-lint codeclimate JSON -> issues (None if the output cannot be parsed)."""
    items = _lint_items(stdout)
    if items is None:
        return None
    out = []
    for it in items:
        loc = it.get("location", {}) or {}
        rule = str(it.get("check_name") or "lint")
        out.append(
            CheckIssue(
                source="ansible-lint",
                category=lint_category(rule),
                rule=rule,
                severity=str(it.get("severity") or ""),
                file=str(loc.get("path") or ""),
                line=_line(loc),
                message=str(it.get("description") or "").strip(),
            )
        )
    return out


def lint_violations(stdout: str) -> list[str]:
    """One line per finding (the older text form)."""
    issues = lint_issues(stdout)
    if issues is None:
        return ["ansible-lint output could not be parsed"]
    return [f"{i.file or '?'}:{i.line} {i.rule}: {i.message}" for i in issues]


_ERR_AT = re.compile(r"The error appears to be in '([^']+)': line (\d+)")


def _playbook_issue(pb: str, flag: str, r: CommandResult) -> CheckIssue:
    text = _tail(r)
    m = _ERR_AT.search(r.stderr or r.stdout or "")
    file, line = (pb, 0)
    if m:
        file, line = m.group(1), int(m.group(2))
    return CheckIssue(
        source=flag.lstrip("-"),
        category=IssueCategory.BLOCKING,
        file=file,
        line=line,
        rule=flag.lstrip("-"),
        message=text,
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def lint_summary(issues: Sequence[CheckIssue], profile: str) -> str:
    if not issues:
        return f"ansible-lint ({profile} profile): no findings."
    c = {k: sum(1 for i in issues if i.category == k) for k in IssueCategory}
    files = len({i.file for i in issues})
    return (
        f"ansible-lint ({profile} profile): {_plural(len(issues), 'finding')} in {_plural(files, 'file')}: "
        f"{c[IssueCategory.BLOCKING]} blocking, {c[IssueCategory.MIGRATION]} migration, "
        f"{c[IssueCategory.BEST_PRACTICE]} best practice."
    )


def load_checks(
    workdir: Path,
    playbooks: Sequence[str],
    runner: CommandRunner,
    *,
    galaxy_install: bool,
    lint_profile: str,
    timeout: int,
) -> CheckResult:
    details: list[str] = []
    issues: list[CheckIssue] = []
    parts: list[CheckPart] = []

    if galaxy_install and (workdir / "collections" / "requirements.yml").is_file():
        r = runner.run(
            ["ansible-galaxy", "collection", "install", "-r", "collections/requirements.yml", "-p", "collections"],
            workdir,
            timeout,
            network=True,
        )
        ok = r.rc == 0
        if not ok:
            details.append(f"ansible-galaxy collection install failed: {_tail(r)}")
            issues.append(
                CheckIssue(
                    source="collection-install",
                    category=IssueCategory.BLOCKING,
                    file="collections/requirements.yml",
                    message=_tail(r),
                )
            )
        parts.append(
            CheckPart(
                name="collection-install",
                label="Collections install",
                status=CheckStatus.PASSED if ok else CheckStatus.FAILED,
                summary="collections/requirements.yml installs." if ok else "ansible-galaxy could not install them.",
            )
        )

    for flag, label in (("--syntax-check", "Syntax check"), ("--list-tasks", "List tasks")):
        bad = 0
        for pb in playbooks:
            r = runner.run(["ansible-playbook", flag, "-i", "localhost,", pb], workdir, timeout)
            if r.rc != 0:
                bad += 1
                details.append(f"{pb}: ansible-playbook {flag} failed: {_tail(r)}")
                issues.append(_playbook_issue(pb, flag, r))
        n = len(playbooks)
        parts.append(
            CheckPart(
                name=flag.lstrip("-"),
                label=label,
                status=CheckStatus.FAILED if bad else CheckStatus.PASSED,
                summary=f"{n - bad} of {_plural(n, 'playbook')} pass."
                if n
                else "No playbooks in this repository (task files are checked through ansible-lint).",
                total=n,
                failed=bad,
            )
        )

    r = runner.run(
        [
            "ansible-lint", "--offline", "--nocolor", "--profile", lint_profile, "-f", "codeclimate",
            # collections installed for the checks are third-party code, not the repository's own content
            "--exclude", "collections/ansible_collections",
        ],
        workdir,
        timeout,
    )  # fmt: skip
    found = lint_issues(r.stdout)
    if r.rc not in (0, 2) or found is None:
        details.append(f"ansible-lint could not run: {_tail(r)}")
        issues.append(
            CheckIssue(source="ansible-lint", category=IssueCategory.BLOCKING, message=f"could not run: {_tail(r)}")
        )
        lint_part = CheckPart(
            name="ansible-lint", label="ansible-lint", status=CheckStatus.FAILED, summary="ansible-lint could not run."
        )
    else:
        details.extend(f"lint: {i.file or '?'}:{i.line} {i.rule}: {i.message}" for i in found[:200])
        issues.extend(found[:2000])
        lint_part = CheckPart(
            name="ansible-lint",
            label=f"ansible-lint ({lint_profile} profile)",
            status=CheckStatus.FAILED if found else CheckStatus.PASSED,
            summary=lint_summary(found, lint_profile),
            total=None,
            failed=len(found),
        )
    parts.append(lint_part)

    failed = any(p.status == CheckStatus.FAILED for p in parts)
    status = CheckStatus.FAILED if failed else CheckStatus.PASSED
    return CheckResult(
        name=NAME,
        status=status,
        summary=_summary(parts, issues, lint_profile),
        details=details,
        parts=parts,
        issues=issues,
    )


def _summary(parts: Sequence[CheckPart], issues: Sequence[CheckIssue], profile: str) -> str:
    """One readable sentence: what passed, what failed and how much of it matters for 2.16."""
    by = {p.name: p for p in parts}
    out = []
    syn, lst = by.get("syntax-check"), by.get("list-tasks")
    if syn and lst and syn.total:
        if not syn.failed and not lst.failed:
            out.append(
                f"All {_plural(syn.total, 'playbook')} load under ansible-core 2.16 (syntax-check and list-tasks)."
            )
        else:
            out.append(
                f"Playbooks: {syn.total - (syn.failed or 0)} of {syn.total} pass syntax-check, "
                f"{(lst.total or 0) - (lst.failed or 0)} of {lst.total} pass list-tasks."
            )
    inst = by.get("collection-install")
    if inst and inst.status == CheckStatus.FAILED:
        out.append("Collections from collections/requirements.yml could not be installed.")
    lint = by.get("ansible-lint")
    if lint:
        out.append(lint.summary)
        lint_issues_ = [i for i in issues if i.source == "ansible-lint"]
        if lint_issues_ and all(i.category == IssueCategory.BEST_PRACTICE for i in lint_issues_):
            out.append(
                f"These are style rules of the '{profile}' profile, not migration problems; "
                "choose a lighter profile in Settings if they should not block certification."
            )
    return " ".join(out)
