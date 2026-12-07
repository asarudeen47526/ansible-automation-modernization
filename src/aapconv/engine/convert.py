"""Convert one file: run every enabled rule in order on one round-trip tree, then render patches."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from ..config import Settings
from ..models import (
    BLOCKING_TIERS,
    DATA_FILE_KINDS,
    TASK_FILE_KINDS,
    TEXT_FILE_KINDS,
    FileKind,
    FileResult,
    FileStatus,
    Finding,
    RepoFacts,
    Tier,
)
from ..rules.base import Rule, RuleContext, RuleOptions
from ..rules.c_jinja import plugin_collections
from ..rules.facts import Facts
from ..rules.r5_collections import collections_used
from ..rules.routing import RoutingTable
from ..yamlio import DataLoadError, Document, PatchingMutator, YamlLoadError, load_data

_ROLE = re.compile(r"(?:^|/)roles/([^/]+)/")


@dataclass
class FileOutcome:
    result: FileResult
    text: str


def role_of(path: str) -> str | None:
    m = _ROLE.search(path)
    return m.group(1) if m else None


def rule_options(settings: Settings) -> RuleOptions:
    return RuleOptions(
        optional_rules=frozenset(settings.optional_rules),
        r2_implicit_static=settings.r2_implicit_static,
        collection_versions=tuple(sorted(settings.collection_versions.items())),
    )


def build_context(
    path: str,
    kind: FileKind,
    routing: RoutingTable,
    options: RuleOptions,
    custom_modules: frozenset[str] = frozenset(),
    role_collections: Mapping[str, Sequence[str]] | None = None,
    facts: RepoFacts | Facts | None = None,
) -> RuleContext:
    role = role_of(path)
    search = tuple((role_collections or {}).get(role, ())) if role else ()
    view = facts if isinstance(facts, Facts) else Facts.of(facts)
    return RuleContext(
        path=path,
        kind=kind,
        routing=routing,
        custom_modules=custom_modules,
        search_collections=search,
        options=options,
        facts=view,
    )


def file_status(result: FileResult) -> FileStatus:
    if result.kind == FileKind.ERROR:
        return FileStatus.ERROR
    if any(f.tier in BLOCKING_TIERS for f in result.findings):
        return FileStatus.REVIEW
    if result.changes:
        return FileStatus.CONVERTED
    return FileStatus.UNCHANGED


def _finish(result: FileResult, text: str) -> FileOutcome:
    result.findings.sort(key=lambda f: (f.line, f.rule_id, f.message))
    result.changes.sort(key=lambda c: c.line)  # stable: keeps the order rules applied them
    result.status = file_status(result)
    return FileOutcome(result, text)


CHECK_ONLY_NOTE = (
    "Not certainly Ansible content (no play or task loads it by path, or it is a Kubernetes/OpenShift "
    "manifest), but it holds Jinja that Ansible may render through a template lookup. Checked only; "
    "never changed."
)


def _check_only(result: FileResult, text: str, ctx: RuleContext, rules: Sequence[Rule]) -> FileOutcome:
    """Run the Jinja rules as on a vars file, keep their findings, and turn every edit they would
    make into a review finding. The file text is never changed."""
    path = result.path

    def note(rule_id: str, tier: Tier, line: int, message: str) -> None:
        result.findings.append(Finding(rule_id=rule_id, tier=tier, file=path, line=line, message=message))

    try:
        doc = Document.parse(path, text)
        load_data(text)
    except (YamlLoadError, DataLoadError):
        return _finish(result, text)  # not YAML until rendered: nothing can be checked, nothing is changed
    as_vars = replace(ctx, kind=FileKind.VARS)
    mut = PatchingMutator(path, text)
    for rule in rules:
        result.findings.extend(rule.apply(doc, as_vars, mut))
    for ch in mut.changes:
        note(
            ch.rule_id,
            Tier.T2,
            ch.line,
            f"Would change `{ch.before.strip()}` to `{ch.after.strip()}` if this file is rendered by Ansible. "
            "Not applied: the file is not certainly Ansible content; change it by hand if it is.",
        )
    if result.findings:  # explain why a non-converted file has findings
        note("SCAN", Tier.INFO, 1, CHECK_ONLY_NOTE)
    return _finish(result, text)


def convert_text(path: str, text: str, ctx: RuleContext, rules: Sequence[Rule], blob: str = "") -> FileOutcome:
    kind = ctx.kind
    result = FileResult(path=path, kind=kind, blob=blob, status=FileStatus.UNCHANGED)

    def note(rule_id: str, tier: Tier, line: int, message: str) -> None:
        result.findings.append(Finding(rule_id=rule_id, tier=tier, file=path, line=line, message=message))

    if kind in TEXT_FILE_KINDS:
        doc = Document.text_only(path, text)
        mut = PatchingMutator(path, text)
        for rule in rules:
            result.findings.extend(rule.apply(doc, ctx, mut))
        return _finish(result, text)
    if kind == FileKind.VAULT:
        note("SCAN", Tier.INFO, 1, "Vault-encrypted file: not inspected or changed.")
        return _finish(result, text)
    if kind == FileKind.AMBIGUOUS:
        note(
            "SCAN",
            Tier.T2,
            1,
            "Cannot tell whether this is a playbook or a task list (its include targets "
            "are missing or templated); not converted.",
        )
        return _finish(result, text)
    if kind == FileKind.CHECK_ONLY:
        return _check_only(result, text, ctx, rules)
    if kind not in TASK_FILE_KINDS and kind not in DATA_FILE_KINDS:
        return _finish(result, text)

    try:
        doc = Document.parse(path, text)
        load_data(text)
    except (YamlLoadError, DataLoadError) as exc:
        result.kind = FileKind.ERROR
        line = exc.line if isinstance(exc, YamlLoadError) else 1
        note("SCAN", Tier.T3, line, str(exc))
        return _finish(result, text)

    mut = PatchingMutator(path, text)
    for rule in rules:
        result.findings.extend(rule.apply(doc, ctx, mut))
    new_text = mut.render() if mut.changed else text
    if new_text != text:
        try:
            Document.parse(path, new_text)
            data = load_data(new_text)
        except (YamlLoadError, DataLoadError):
            note(
                "ENGINE",
                Tier.T3,
                1,
                "Internal check failed: the edits did not produce valid YAML. "
                "File left unchanged; please report this case.",
            )
            return _finish(result, text)
        result.changes = list(mut.changes)
    else:
        data = load_data(text)
    used = collections_used(data, kind)
    if kind in TASK_FILE_KINDS or kind in DATA_FILE_KINDS:
        used |= plugin_collections(data, ctx)
    result.collections = sorted(used)
    return _finish(result, new_text)
