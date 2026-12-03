"""Check 2, loads under 2.16 (inside the EE): collection install, syntax-check, list-tasks, lint.

All commands are static: ``--syntax-check`` and ``--list-tasks`` parse and resolve the playbook
without connecting to any host; ansible-lint runs offline and in report mode (no ``--fix``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ..models import CheckResult, CheckStatus
from .runner import CommandResult, CommandRunner

NAME = "loads-under-2.16"


def _tail(result: CommandResult, limit: int = 3) -> str:
    lines = [ln for ln in (result.stderr or result.stdout).strip().splitlines() if ln.strip()]
    return " | ".join(lines[-limit:])[:500]


def lint_violations(stdout: str) -> list[str]:
    start = stdout.find("[")
    if start < 0:
        return []
    try:
        items = json.loads(stdout[start:])
    except json.JSONDecodeError:
        return ["ansible-lint output could not be parsed"]
    out = []
    for it in items:
        loc = it.get("location", {})
        lines = loc.get("lines", {}) or {}
        line = lines.get("begin", 1)
        if isinstance(line, dict):
            line = line.get("line", 1)
        out.append(f"{loc.get('path', '?')}:{line} {it.get('check_name', 'lint')}: {it.get('description', '')}")
    return out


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
    failed = False
    if galaxy_install and (workdir / "collections" / "requirements.yml").is_file():
        r = runner.run(
            ["ansible-galaxy", "collection", "install", "-r", "collections/requirements.yml", "-p", "collections"],
            workdir,
            timeout,
            network=True,
        )
        if r.rc != 0:
            failed = True
            details.append(f"ansible-galaxy collection install failed: {_tail(r)}")
    for pb in playbooks:
        for flag in ("--syntax-check", "--list-tasks"):
            r = runner.run(["ansible-playbook", flag, "-i", "localhost,", pb], workdir, timeout)
            if r.rc != 0:
                failed = True
                details.append(f"{pb}: ansible-playbook {flag} failed: {_tail(r)}")
    r = runner.run(
        ["ansible-lint", "--offline", "--nocolor", "--profile", lint_profile, "-f", "codeclimate"], workdir, timeout
    )
    violations = lint_violations(r.stdout)
    if r.rc not in (0, 2):
        failed = True
        details.append(f"ansible-lint could not run: {_tail(r)}")
    elif violations:
        failed = True
        details.extend(f"lint: {v}" for v in violations[:200])
    status = CheckStatus.FAILED if failed else CheckStatus.PASSED
    summary = (
        f"{len(playbooks)} playbook(s) pass syntax-check and list-tasks; ansible-lint --profile {lint_profile} clean."
        if not failed
        else f"{len(details)} problem(s)."
    )
    return CheckResult(name=NAME, status=status, summary=summary, details=details)
