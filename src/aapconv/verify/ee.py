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
    IssueCategory.ENVIRONMENT: "Check environment",
}
ENV_RULE = "collection-not-installed"
# a fully qualified name in an error message: 'namespace.collection.name'
_FQCN_IN = re.compile(
    r"(?:couldn't resolve module/action|module|filter|test|lookup|plugin) "
    r"'([A-Za-z0-9_]+\.[A-Za-z0-9_]+)\.[A-Za-z0-9_.]+'"
)


def installed_collections(runner: CommandRunner, cwd: Path, timeout: int) -> set[str] | None:
    """Collections the check environment can load (``ansible-galaxy collection list``; static, no network).
    None when it cannot be determined: then nothing is reclassified."""
    r = runner.run(["ansible-galaxy", "collection", "list", "--format", "json"], cwd, timeout)
    start = r.stdout.find("{")
    if r.rc != 0 or start < 0:
        return None
    try:
        data = json.loads(r.stdout[start:])
    except json.JSONDecodeError:
        return None
    names: set[str] = set()
    for found in data.values() if isinstance(data, dict) else []:
        if isinstance(found, dict):
            names.update(str(k) for k in found)
    return names


def mark_environment(issue: CheckIssue, installed: set[str] | None) -> bool:
    """Re-categorise a problem caused by a collection that is not installed in the check environment."""
    if installed is None or issue.category == IssueCategory.ENVIRONMENT:
        return issue.category == IssueCategory.ENVIRONMENT
    m = _FQCN_IN.search(issue.message)
    if not m or m.group(1) == "ansible.builtin" or m.group(1) in installed:
        return False
    issue.category = IssueCategory.ENVIRONMENT
    issue.message = f"collection {m.group(1)} is not installed in the check environment ({issue.message})"
    issue.rule = ENV_RULE
    return True


def missing_collections(issues: Sequence[CheckIssue]) -> list[str]:
    out = {
        m.group(1)
        for i in issues
        if i.category == IssueCategory.ENVIRONMENT and (m := re.match(r"collection (\S+) is not installed", i.message))
    }
    return sorted(out)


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


def _relative(file: str, workdir: Path) -> str:
    for root in (str(workdir).replace("\\", "/").rstrip("/") + "/", "/work/"):
        if file.replace("\\", "/").startswith(root):
            return file.replace("\\", "/")[len(root) :]
    return file


def _error_text(r: CommandResult) -> str:
    """The ``ERROR!`` paragraph of ansible output (the real reason), else the last lines."""
    lines = (r.stderr or r.stdout or "").splitlines()
    for n, ln in enumerate(lines):
        if ln.startswith("ERROR!"):
            para = [ln[len("ERROR!") :].strip()]
            for nxt in lines[n + 1 :]:
                if not nxt.strip():
                    break
                para.append(nxt.strip())
            return " ".join(para)[:500]
    return _tail(r)


def _playbook_issue(pb: str, flag: str, r: CommandResult, workdir: Path) -> CheckIssue:
    m = _ERR_AT.search(r.stderr or r.stdout or "")
    file, line = (pb, 0)
    if m:
        file, line = _relative(m.group(1), workdir), int(m.group(2))
    text = _error_text(r)
    if file != pb:
        text += f" (while loading {pb})"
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


def _status(content: int, env: int) -> CheckStatus:
    if content:
        return CheckStatus.FAILED
    return CheckStatus.SKIPPED if env else CheckStatus.PASSED


def _env_note(issues: Sequence[CheckIssue]) -> str:
    missing = missing_collections(issues)
    return f"not installed here: {', '.join(missing)}" if missing else "check environment problem"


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
                    category=IssueCategory.ENVIRONMENT,
                    file="collections/requirements.yml",
                    rule="collection-install",
                    message=f"ansible-galaxy could not install the required collections: {_tail(r)}",
                )
            )
        parts.append(
            CheckPart(
                name="collection-install",
                label="Collections install",
                status=CheckStatus.PASSED if ok else CheckStatus.SKIPPED,
                summary="collections/requirements.yml installs."
                if ok
                else "ansible-galaxy could not install them (network or Automation Hub access?).",
            )
        )
    installed = installed_collections(runner, workdir, timeout)

    for flag, label in (("--syntax-check", "Syntax check"), ("--list-tasks", "List tasks")):
        bad: list[CheckIssue] = []
        env: list[CheckIssue] = []
        for pb in playbooks:
            r = runner.run(["ansible-playbook", flag, "-i", "localhost,", pb], workdir, timeout)
            if r.rc != 0:
                issue = _playbook_issue(pb, flag, r, workdir)
                details.append(f"{pb}: ansible-playbook {flag} failed: {issue.message}")
                (env if mark_environment(issue, installed) else bad).append(issue)
                issues.append(issue)
        n = len(playbooks)
        if not n:
            summary = "No playbooks in this repository (task files are checked through ansible-lint)."
        else:
            summary = f"{n - len(bad) - len(env)} of {_plural(n, 'playbook')} pass."
            if bad:
                summary += f" {len(bad)} fail."
            if env:
                summary += f" {len(env)} could not be checked ({_env_note(env)})."
        parts.append(
            CheckPart(
                name=flag.lstrip("-"),
                label=label,
                status=_status(len(bad), len(env)),
                summary=summary,
                total=n,
                failed=len(bad),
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
        for i in found:
            i.file = _relative(i.file, workdir)
            mark_environment(i, installed)
        details.extend(f"lint: {i.file or '?'}:{i.line} {i.rule}: {i.message}" for i in found[:200])
        issues.extend(found[:2000])
        content = [i for i in found if i.category != IssueCategory.ENVIRONMENT]
        env_lint = [i for i in found if i.category == IssueCategory.ENVIRONMENT]
        summary = lint_summary(content, lint_profile)
        if env_lint:
            summary += f" {_plural(len(env_lint), 'file')} could not be linted fully ({_env_note(env_lint)})."
        lint_part = CheckPart(
            name="ansible-lint",
            label=f"ansible-lint ({lint_profile} profile)",
            status=_status(len(content), len(env_lint)),
            summary=summary,
            total=None,
            failed=len(content),
        )
    parts.append(lint_part)

    if any(p.status == CheckStatus.FAILED for p in parts):
        status = CheckStatus.FAILED
    elif any(p.status == CheckStatus.SKIPPED for p in parts):
        status = CheckStatus.SKIPPED
    else:
        status = CheckStatus.PASSED
    return CheckResult(
        name=NAME,
        status=status,
        summary=_summary(parts, issues, lint_profile),
        details=details,
        parts=parts,
        issues=issues,
    )


def _summary(parts: Sequence[CheckPart], issues: Sequence[CheckIssue], profile: str) -> str:
    """Readable sentences: what passed, what failed, and how much of it matters for 2.16."""
    by = {p.name: p for p in parts}
    out = []
    syn, lst = by.get("syntax-check"), by.get("list-tasks")
    env = [i for i in issues if i.category == IssueCategory.ENVIRONMENT]
    if syn and lst and syn.total:
        if syn.status == lst.status == CheckStatus.PASSED:
            out.append(
                f"All {_plural(syn.total, 'playbook')} load under ansible-core 2.16 (syntax-check and list-tasks)."
            )
        else:
            out.append(f"Syntax check: {syn.summary} List tasks: {lst.summary}")
    lint = by.get("ansible-lint")
    if lint:
        out.append(lint.summary)
        content = [i for i in issues if i.source == "ansible-lint" and i.category != IssueCategory.ENVIRONMENT]
        if content and all(i.category == IssueCategory.BEST_PRACTICE for i in content):
            out.append(
                f"These are style rules of the '{profile}' profile, not migration problems; "
                "choose a lighter profile in Settings if they should not block certification."
            )
    if env:
        missing = missing_collections(env)
        what = f"Collections not installed in the check environment: {', '.join(missing)}." if missing else ""
        inst = by.get("collection-install")
        if inst and inst.status != CheckStatus.PASSED:
            what = "The required collections could not be installed. " + what
        out.append(f"{what} Content that uses them could not be checked; this is not a conversion problem.")
    return " ".join(x.strip() for x in out if x.strip())
