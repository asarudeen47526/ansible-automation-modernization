"""Certify: one certificate per repo + branch (JSON + HTML)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape

from .. import TARGET, __version__
from ..models import (
    BranchConversion,
    BranchResult,
    BranchVerification,
    Certificate,
    CheckStatus,
    FileStatus,
    Tier,
    Verdict,
)
from ..rules.catalogue import load_catalogue, platform_checklist
from ..rules.order import ORDER

_ENV = Environment(
    loader=PackageLoader("aapconv.certify", "templates"),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _rollback(conv: BranchConversion) -> str:
    if conv.target_branch is None:
        return "Directory conversion: the source was not modified; discard the output directory to roll back."
    return (
        f"The source branch '{conv.branch}' was not modified (still at {conv.source_commit}). Job templates keep "
        f"running '{conv.branch}' until they are switched to '{conv.target_branch}'. To roll back, set each "
        f"switched template's branch back to '{conv.branch}' (and its execution environment back to the 2.9 one); "
        f"'{conv.target_branch}' can then be deleted."
    )


def _owner_rules() -> frozenset[str]:
    return frozenset({"F1"} | {cls.id for cls in ORDER if getattr(cls, "owner_test", False)})


def catalogue_counts(conv: BranchConversion) -> dict[str, int]:
    """Catalogue id -> changes + findings of the rules covering it (a rule covering several ids counts for each)."""
    covers: dict[str, tuple[str, ...]] = {cls.id: tuple(cls.covers) for cls in ORDER}
    ids = {e.id for e in load_catalogue().rules}
    hits: Counter[str] = Counter()
    for f in conv.files:
        for rid in [c.rule_id for c in f.changes] + [x.rule_id for x in f.findings]:
            for cid in [rid] if rid in ids else covers.get(rid, ()):
                hits[cid] += 1
    return dict(sorted(hits.items()))


def certify(conv: BranchConversion, ver: BranchVerification, lob: str, routing_sha256: str) -> Certificate:
    statuses = Counter(f.status for f in conv.files)
    verdicts = {v.path: v.verdict for v in ver.files}
    file_counts = {
        "ansible_files": len(ver.files),
        "converted": statuses[FileStatus.CONVERTED],
        "unchanged": statuses[FileStatus.UNCHANGED],
        "review": statuses[FileStatus.REVIEW],
        "error": statuses[FileStatus.ERROR],
        "certified": sum(1 for v in verdicts.values() if v == Verdict.CERTIFIED),
        "not_certified": sum(1 for v in verdicts.values() if v == Verdict.REVIEW),
    }
    review_items: list[str] = []
    owner_items: list[str] = []
    notes: list[str] = []
    owner_rules = _owner_rules()
    for f in conv.files:
        for x in f.findings:
            text = f"{x.file}:{x.line} [{x.rule_id} {x.tier}] {x.message}"
            if x.tier in (Tier.T2, Tier.T3):
                review_items.append(text)
            elif x.rule_id in owner_rules:
                owner_items.append(text)
            else:
                notes.append(text)
    for check in ver.checks:
        if check.status == CheckStatus.FAILED:
            review_items.extend(f"[{check.name}] {d}" for d in check.details[:200])
    owner_items.append(
        "Run each switched job template once in check mode (--check --diff) against a "
        "non-production inventory in the 2.16 execution environment before using it for real."
    )
    problems = (
        file_counts["review"]
        or file_counts["error"]
        or file_counts["not_certified"]
        or any(c.status == CheckStatus.FAILED for c in ver.checks)
    )
    if problems:
        result = BranchResult.REVIEW
    elif any(c.status == CheckStatus.SKIPPED for c in ver.checks):
        result = BranchResult.INCOMPLETE
    else:
        result = BranchResult.CERTIFIED
    return Certificate(
        repo=conv.repo,
        lob=lob,
        branch=conv.branch,
        source_commit=conv.source_commit,
        target_branch=conv.target_branch,
        target_commit=conv.target_commit,
        aapconv_version=__version__,
        routing_sha256=routing_sha256,
        result=result,
        rule_counts=dict(sorted(conv.rule_counts.items())),
        file_counts=file_counts,
        checks=ver.checks,
        templates_ready=ver.templates,
        owner_test_items=owner_items,
        review_items=review_items[:1000],
        rollback=_rollback(conv),
        notes=notes[:1000],
        platform_checklist=platform_checklist(conv.collections),
        catalogue=catalogue_counts(conv),
    )


def write_certificate(cert: Certificate, out_dir: Path, stem: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{stem}.json"
    html_path = out_dir / f"{stem}.html"
    json_path.write_text(json.dumps(cert.model_dump(mode="json"), indent=2), encoding="utf-8")
    html = _ENV.get_template("certificate.html.j2").render(c=cert, target=TARGET)
    html_path.write_text(html, encoding="utf-8")
    return json_path, html_path
