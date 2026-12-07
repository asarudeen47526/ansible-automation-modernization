"""Check 3, modules and arguments: every module, filter, lookup and test resolves with
``ansible-doc --json`` in the target EE, and every task argument is an option (or alias)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jinja2
from jinja2 import nodes

from ..models import TASK_FILE_KINDS, CheckIssue, CheckResult, CheckStatus, FileKind, IssueCategory
from ..rules.ansible import CONDITIONAL_KEYS, Action, iter_strings, iter_tasks, line_of, task_action
from ..yamlio import Document, YamlLoadError
from .ee import mark_environment, missing_collections
from .runner import CommandRunner

NAME = "modules-and-arguments"
_KV = re.compile(r"(?:^|\s)([A-Za-z_][A-Za-z0-9_]*)=")
_ENV = jinja2.Environment()  # noqa: S701 - parsing only; never renders


@dataclass
class Usage:
    modules: dict[str, list[tuple[str, int, tuple[str, ...]]]] = field(default_factory=dict)
    filters: dict[str, str] = field(default_factory=dict)
    tests: dict[str, str] = field(default_factory=dict)
    lookups: dict[str, str] = field(default_factory=dict)


def _jinja_names(expr_source: str) -> tuple[set[str], set[str], set[str]]:
    try:
        tree = _ENV.parse(expr_source)
    except jinja2.TemplateSyntaxError:
        return set(), set(), set()
    filters = {n.name for n in tree.find_all(nodes.Filter)}
    tests = {n.name for n in tree.find_all(nodes.Test)}
    lookups = set()
    for call in tree.find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name in ("lookup", "query", "q") and call.args:
            first = call.args[0]
            if isinstance(first, nodes.Const) and isinstance(first.value, str):
                lookups.add(first.value)
    return filters, tests, lookups


def collect_usage(files: Iterable[tuple[str, str, FileKind]]) -> Usage:
    usage = Usage()
    for path, text, kind in files:
        if kind not in TASK_FILE_KINDS:
            continue
        try:
            tree = Document.parse(path, text).tree
        except YamlLoadError:
            continue
        for task, _env in iter_tasks(tree, kind):
            act = task_action(task)
            if isinstance(act, Action):
                value = task[act.key]
                args: list[str] = []
                if act.form == "key" and isinstance(value, dict):
                    args.extend(str(k) for k in value)
                elif isinstance(value, str):
                    rest = (
                        value.split(None, 1)[1]
                        if act.form == "string" and len(value.split(None, 1)) > 1
                        else (value if act.form == "key" else "")
                    )
                    args.extend(_KV.findall(rest))
                if isinstance(task.get("args"), dict):
                    args.extend(str(k) for k in task["args"])
                usage.modules.setdefault(act.name, []).append((path, line_of(task, act.key), tuple(args)))
            sources = []
            for key, value in task.items():
                for s in iter_strings(value):
                    if "{{" in s or "{%" in s:
                        sources.append(s)
                    elif key in CONDITIONAL_KEYS:
                        sources.append("{{ " + s + " }}")
            for src in sources:
                f, t, lk = _jinja_names(src)
                where = f"{path}:{line_of(task)}"
                for n in f:
                    usage.filters.setdefault(n, where)
                for n in t:
                    usage.tests.setdefault(n, where)
                for n in lk:
                    usage.lookups.setdefault(n, where)
    return usage


def _doc_list(runner: CommandRunner, cwd: Path, plugin_type: str, timeout: int) -> set[str] | None:
    r = runner.run(["ansible-doc", "-t", plugin_type, "--list", "--json"], cwd, timeout)
    if r.rc != 0:
        return None
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return None
    names = set(data)
    names |= {n.split(".", 2)[2] for n in data if n.startswith("ansible.builtin.")}
    return names


def _module_docs(runner: CommandRunner, cwd: Path, names: Sequence[str], timeout: int) -> dict[str, Any]:
    docs: dict[str, Any] = {}
    for i in range(0, len(names), 40):
        chunk = list(names[i : i + 40])
        r = runner.run(["ansible-doc", "-t", "module", "--json", *chunk], cwd, timeout)
        try:
            docs.update(json.loads(r.stdout or "{}"))
        except json.JSONDecodeError:
            continue
    return docs


def check_modules(
    usage: Usage,
    runner: CommandRunner,
    cwd: Path,
    custom_modules: Iterable[str],
    timeout: int,
    installed: set[str] | None = None,
) -> CheckResult:
    details: list[str] = []
    custom = set(custom_modules)
    names = sorted(n for n in usage.modules if n not in custom)
    docs = _module_docs(runner, cwd, names, timeout)
    for name in names:
        doc = (docs.get(name) or {}).get("doc")
        where = usage.modules[name][0]
        if not doc:
            details.append(f"{where[0]}:{where[1]} module '{name}' does not resolve in the 2.16 EE")
            continue
        options = doc.get("options") or {}
        if any(k in options for k in ("free_form", "_raw_params", "key_value")):
            continue
        allowed = set(options)
        for opt in options.values():
            allowed.update((opt or {}).get("aliases") or [])
        for path, line, args in usage.modules[name]:
            for arg in args:
                if arg not in allowed and not arg.startswith("_"):
                    details.append(f"{path}:{line} '{name}' has no option '{arg}'")
    builtin_filters = set(_ENV.filters)
    builtin_tests = set(_ENV.tests)
    for plugin_type, used, extra in (
        ("filter", usage.filters, builtin_filters),
        ("test", usage.tests, builtin_tests),
        ("lookup", usage.lookups, set()),
    ):
        if not used:
            continue
        known = _doc_list(runner, cwd, plugin_type, timeout)
        if known is None:
            details.append(f"ansible-doc -t {plugin_type} --list failed; {plugin_type}s not verified")
            continue
        for n, at in sorted(used.items()):
            if n not in known and n not in extra:
                details.append(f"{at} {plugin_type} '{n}' does not resolve in the 2.16 EE")
    issues = [_issue(d) for d in details[:500]]
    env = [i for i in issues if mark_environment(i, installed)]
    content = [d for d, i in zip(details, issues, strict=False) if i.category != IssueCategory.ENVIRONMENT]
    status = CheckStatus.FAILED if content else (CheckStatus.SKIPPED if env else CheckStatus.PASSED)
    unresolved = sum(1 for d in content if "does not resolve" in d)
    options = sum(1 for d in content if "has no option" in d)
    other = len(content) - unresolved - options
    if not details:
        summary = (
            f"All {len(names)} module(s), {len(usage.filters)} filter(s), {len(usage.tests)} test(s) and "
            f"{len(usage.lookups)} lookup(s) resolve in ansible-core 2.16, and every argument is a known option."
        )
    else:
        bits = [
            f"{unresolved} module/plugin name(s) do not resolve" if unresolved else "",
            f"{options} argument(s) are not options of their module" if options else "",
            f"{other} plugin type(s) could not be listed" if other else "",
        ]
        summary = ("Will fail at run time under 2.16: " + ", ".join(x for x in bits if x) + ".") if content else ""
        if env:
            summary += (
                f" {len(env)} module/plugin name(s) could not be checked: collections not installed in the check "
                f"environment ({', '.join(missing_collections(env))}); not a conversion problem."
            )
        summary = summary.strip()
    return CheckResult(name=NAME, status=status, summary=summary, details=details[:500], issues=issues)


_AT = re.compile(r"^(?P<file>[^\s:]+):(?P<line>\d+) (?P<msg>.*)$")


def _issue(detail: str) -> CheckIssue:
    m = _AT.match(detail)
    if not m:
        return CheckIssue(source="ansible-doc", category=IssueCategory.BLOCKING, message=detail)
    rule = "unknown-option" if "has no option" in detail else "does-not-resolve"
    return CheckIssue(
        source="ansible-doc",
        category=IssueCategory.BLOCKING,
        file=m["file"],
        line=int(m["line"]),
        rule=rule,
        message=m["msg"],
    )
