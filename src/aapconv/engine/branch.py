"""Branch-level work: plan and convert every file of a scanned branch (de-duplicated by blob)."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .. import __version__
from ..config import Settings
from ..models import (
    DATA_FILE_KINDS,
    TASK_FILE_KINDS,
    TEXT_FILE_KINDS,
    Approval,
    BranchPlan,
    BranchScan,
    Change,
    FileKind,
    FileResult,
    FileStatus,
    Finding,
    ScannedFile,
    Tier,
)
from ..rules.base import Rule, RuleContext
from ..rules.order import all_rules
from ..rules.r5_collections import REQUIREMENTS_PATH, requirements_update
from ..rules.routing import RoutingTable
from ..scan import blob_id
from .approvals import apply_approvals
from .convert import FileOutcome, build_context, convert_text, file_status, rule_options

CONVERTIBLE = (
    TASK_FILE_KINDS
    | DATA_FILE_KINDS
    | TEXT_FILE_KINDS
    | {FileKind.VAULT, FileKind.AMBIGUOUS, FileKind.CHECK_ONLY, FileKind.ERROR}
)


@dataclass
class BranchWork:
    """Everything convert produced for one branch, before it is written anywhere."""

    files: list[FileResult] = field(default_factory=list)
    new_content: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # path -> (mode, bytes)
    requirements: FileResult | None = None
    collections: list[str] = field(default_factory=list)
    rule_counts: dict[str, int] = field(default_factory=dict)
    approved: list[Approval] = field(default_factory=list)  # approved fixes that were applied


APPROVED = "APPROVED"  # rule id of a change a person approved (ledger and rule counts)


class Converter:
    """Runs the rules over branches. Thread-safe; identical files are converted once."""

    def __init__(
        self,
        settings: Settings,
        routing: RoutingTable,
        rules: list[Rule] | None = None,
        approvals: Sequence[Approval] = (),
    ) -> None:
        self.settings = settings
        self.approvals: dict[str, list[Approval]] = {}
        for a in approvals:
            self.approvals.setdefault(a.path, []).append(a)
        self.routing = routing
        self.options = rule_options(settings)
        self.rules = rules if rules is not None else all_rules()
        self._cache: dict[tuple[object, ...], FileOutcome] = {}
        self._lock = threading.Lock()
        self.stats = Counter[str]()

    def context(self, scan: BranchScan, path: str, kind: FileKind) -> RuleContext:
        return build_context(
            path, kind, self.routing, self.options, frozenset(scan.custom_modules), scan.role_collections, scan.facts
        )

    def convert_file(self, scan: BranchScan, f: ScannedFile, data: bytes) -> FileOutcome:
        if f.kind == FileKind.ERROR:
            result = FileResult(
                path=f.path,
                kind=f.kind,
                blob=f.blob,
                status=FileStatus.ERROR,
                findings=[
                    Finding(
                        rule_id="SCAN", tier=Tier.T3, file=f.path, line=1, message=f.error or "File cannot be read."
                    )
                ],
            )
            return FileOutcome(result, "")
        ctx = self.context(scan, f.path, f.kind)
        key = (
            f.blob,
            f.kind,
            f.path.rsplit("/", 1)[0] if "/" in f.path else "",
            ctx.custom_modules,
            ctx.search_collections,
            ctx.facts.key,
        )
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            self.stats["dedup_hits"] += 1
            return _repath(cached, f.path)
        outcome = convert_text(f.path, data.decode("utf-8"), ctx, self.rules, blob=f.blob)
        with self._lock:
            self._cache[key] = outcome
            self.stats["converted_unique"] += 1
        return outcome

    def work(self, scan: BranchScan, contents: Mapping[str, bytes]) -> BranchWork:
        work = BranchWork()
        needed: set[str] = set()
        rule_counts: Counter[str] = Counter()
        for f in scan.files:
            if f.kind not in CONVERTIBLE:
                continue
            outcome = self.convert_file(scan, f, contents.get(f.blob, b""))
            result = outcome.result.model_copy(deep=True)
            text = outcome.text
            if f.kind == FileKind.CHECK_ONLY:  # never written, whatever a rule reported
                result.changes, result.new_blob = [], None
            elif f.path in self.approvals and result.kind in (TASK_FILE_KINDS | DATA_FILE_KINDS):
                result, text, applied = self._approve(scan, f, result, text)
                work.approved.extend(applied)
            if result.changes:
                data = text.encode("utf-8")
                result.new_blob = blob_id(data)
                work.new_content[f.path] = (f.mode, data)
            needed.update(result.collections)
            rule_counts.update(c.rule_id for c in result.changes)
            work.files.append(result)
        existing = next((f for f in scan.files if f.path == REQUIREMENTS_PATH), None)
        existing_text = contents[existing.blob].decode("utf-8") if existing else None
        versions = dict(self.options.collection_versions)
        new_text, changes, findings = requirements_update(existing_text, needed, versions)
        if new_text is not None or findings:
            data = new_text.encode("utf-8") if new_text is not None else b""
            req = FileResult(
                path=REQUIREMENTS_PATH,
                kind=FileKind.REQUIREMENTS,
                blob=existing.blob if existing else "",
                new_blob=blob_id(data) if new_text is not None else None,
                status=FileStatus.REVIEW if findings else FileStatus.CONVERTED,
                changes=changes,
                findings=findings,
            )
            if new_text is not None:
                work.new_content[REQUIREMENTS_PATH] = (existing.mode if existing else "100644", data)
            work.requirements = req
            rule_counts.update(c.rule_id for c in changes)
        work.collections = sorted(needed)
        work.rule_counts = dict(sorted(rule_counts.items()))
        return work

    def _approve(
        self, scan: BranchScan, f: ScannedFile, result: FileResult, text: str
    ) -> tuple[FileResult, str, list[Approval]]:
        """Apply the approved fixes for this file on top of the rule changes, then run every rule again on
        the approved text: its findings replace the old ones, and anything a rule still changes (for example
        a short module name in a hand edit) is applied as usual."""
        new_text, applied, skipped = apply_approvals(f.path, text, self.approvals[f.path])
        notes = [
            Finding(
                rule_id=APPROVED,
                tier=Tier.INFO,
                file=f.path,
                line=x.approval.line,
                message=f"Approved fix {x.approval.id} for {x.approval.rule_id} was not applied: {x.reason}. "
                "Review the finding again on the current file.",
            )
            for x in skipped
        ]
        if not applied:
            result.findings.extend(notes)
            result.status = file_status(result)
            return result, text, []
        rerun = convert_text(f.path, new_text, self.context(scan, f.path, f.kind), self.rules, blob=f.blob)
        again, final = rerun.result, rerun.text
        approved_changes = [
            Change(rule_id=APPROVED, file=f.path, line=x.line, before=x.approval.original, after=x.approval.replacement)
            for x in applied
        ]
        result.changes = [*result.changes, *approved_changes, *again.changes]
        result.findings = [
            *again.findings,
            *notes,
            *(
                Finding(
                    rule_id=APPROVED,
                    tier=Tier.INFO,
                    file=f.path,
                    line=x.line,
                    message=f"Approved fix {x.approval.id} applied for {x.approval.rule_id}"
                    f"{' (' + x.approval.title + ')' if x.approval.title else ''}: approved by "
                    f"{x.approval.approved_by}. It changes behaviour on purpose; test it before use.",
                )
                for x in applied
            ),
        ]
        result.findings.sort(key=lambda x: (x.line, x.rule_id, x.message))
        result.collections = sorted(set(result.collections) | set(again.collections))
        result.status = file_status(result)
        return result, final, [x.approval for x in applied]

    def plan(self, scan: BranchScan, contents: Mapping[str, bytes]) -> BranchPlan:
        work = self.work(scan, contents)
        tiers: Counter[str] = Counter()
        files = list(work.files) + ([work.requirements] if work.requirements else [])
        for r in files:
            tiers[Tier.T1.value] += len(r.changes)
            tiers.update(f.tier.value for f in r.findings)
        return BranchPlan(
            repo=scan.repo,
            branch=scan.branch,
            commit=scan.commit,
            files=files,
            rule_counts=work.rule_counts,
            tier_counts=dict(sorted(tiers.items())),
            collections=work.collections,
        )


def _repath(outcome: FileOutcome, path: str) -> FileOutcome:
    if outcome.result.path == path:
        return outcome
    result = outcome.result.model_copy(deep=True)
    result.path = path
    for c in result.changes:
        c.file = path
    for f in result.findings:
        f.file = path
    return FileOutcome(result, outcome.text)


def commit_message(scan: BranchScan, work: BranchWork, routing_sha: str) -> str:
    rules = " ".join(f"{k}={v}" for k, v in work.rule_counts.items()) or "none"
    return (
        f"aap216: convert {scan.branch} for ansible-core 2.16\n\n"
        f"Rule-based conversion by aapconv {__version__}. Every change is listed in the conversion ledger.\n\n"
        f"Source-Branch: {scan.branch}\n"
        f"Source-Commit: {scan.commit}\n"
        f"Files-Changed: {len(work.new_content)}\n"
        f"Rules: {rules}\n"
        f"Routing-Table: sha256:{routing_sha}\n"
        f"Converter: aapconv {__version__}\n"
    )
