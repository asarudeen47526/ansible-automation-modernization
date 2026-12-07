"""Certify: one certificate per repo + branch (JSON + HTML)."""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from .. import TARGET, __version__
from ..models import (
    Approval,
    BranchConversion,
    BranchResult,
    BranchVerification,
    Certificate,
    CheckResult,
    CheckStatus,
    FileStatus,
    IssueCategory,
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
    review_files: dict[str, str] = {}
    for f in conv.files:
        for x in f.findings:
            if x.tier in (Tier.T2, Tier.T3):
                review_files.setdefault(f.path, f"{x.rule_id}: {x.message}")
    for check in ver.checks:
        if check.status == CheckStatus.FAILED or any(i.category == IssueCategory.ENVIRONMENT for i in check.issues):
            review_items.extend(check_review_items(check))
    approved_fixes = [approval_line(a) for a in conv.approved]
    if approved_fixes:
        owner_items.append(
            f"Test the {_n(len(approved_fixes), 'approved fix', 'approved fixes')} listed under Approved fixes: "
            "they change behaviour on purpose (a person chose them), so the static checks cannot prove them."
        )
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
    reasons = result_reasons(result, file_counts, ver, review_files)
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
        reasons=reasons,
        approved_fixes=approved_fixes,
    )


def _n(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def approval_line(a: Approval) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(a.approved_at))
    what = a.title or "hand edit"
    note = f" Note: {a.note}" if a.note else ""
    return f"{a.path}:{a.line} [{a.rule_id}] {what}: approved by {a.approved_by} on {when} (fix {a.id}).{note}"


def check_review_items(check: CheckResult) -> list[str]:
    """Review lines for a failed check: blocking and migration problems one by one, best-practice
    findings summarised per rule (they are style rules of the lint profile, not migration problems)."""
    title = check.title or check.name
    if not check.issues:
        return [f"[{title}] {d}" for d in check.details[:200]]
    out: list[str] = []
    style: dict[str, set[str]] = {}
    style_n: Counter[str] = Counter()
    env_n: Counter[str] = Counter()
    for i in check.issues:
        if i.category == IssueCategory.BEST_PRACTICE:
            style.setdefault(i.rule or "lint", set()).add(i.file)
            style_n[i.rule or "lint"] += 1
            continue
        if i.category == IssueCategory.ENVIRONMENT:
            env_n[" ".join(i.message.split()[:2]) if i.message.startswith("collection ") else i.message[:120]] += 1
            continue
        where = f"{i.file}:{i.line} " if i.file and i.line else (f"{i.file} " if i.file else "")
        rule = f"{i.rule}: " if i.rule else ""
        out.append(f"{where}[{title} · {i.category.value}] {rule}{i.message}")
    for rule, n in style_n.most_common():
        out.append(f"[{title} · best-practice] {rule}: {_n(n, 'finding')} in {_n(len(style[rule]), 'file')}")
    for what, n in env_n.most_common():
        out.append(f"[{title} · environment] {what} is not installed on the check server: {_n(n, 'item')} not checked")
    return out[:500]


def _is(n: int) -> str:
    return "is" if n == 1 else "are"


def _short(text: str, limit: int = 110) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def result_reasons(
    result: BranchResult,
    counts: dict[str, int],
    ver: BranchVerification,
    review_files: dict[str, str] | None = None,
) -> list[str]:
    """Why the certificate has its result, in plain language, most important first: content to fix,
    then what the check server could not check (not a conversion problem), then style findings."""
    out: list[str] = []
    if counts["error"]:
        out.append(f"{_n(counts['error'], 'file')} could not be read or parsed.")
    if counts["not_certified"]:
        n = counts["not_certified"]
        out.append(f"{_n(n, 'file')} {_is(n)} not exact: changed beyond what the rules do.")
    if counts["review"]:
        n = counts["review"]
        files = review_files or {}
        listed = "; ".join(f"{path} ({_short(why)})" for path, why in list(files.items())[:5])
        out.append(
            f"{_n(n, 'file')} {'needs' if n == 1 else 'need'} a person: the rules found code they cannot convert "
            f"with certainty and left it as it was{': ' + listed if listed else ''}. These count as Needs review "
            "even though the file passes the exactness check."
        )
    if ver.files and any(v.approved for v in ver.files):
        n = sum(1 for v in ver.files if v.approved)
        out.append(
            f"{_n(n, 'file')} {'has' if n == 1 else 'have'} fixes approved by a person (see Approved fixes). They "
            "change behaviour on purpose; verification proved they are the only changes beyond the rules."
        )
    style: list[str] = []
    env_checks: list[str] = []
    for c in ver.checks:
        title = c.title or c.name
        k = c.counts()
        content = k["blocking"] + k["migration"]
        if k["environment"]:
            env_checks.append(title)
        if c.status != CheckStatus.FAILED:
            continue
        if c.issues and not content:
            profile = next((p.label for p in c.parts if p.name == "ansible-lint"), "ansible-lint")
            style.append(
                f"{title}: the only content findings are {_n(k['best-practice'], 'best-practice finding')} from "
                f"{profile}: style rules, not 2.16 migration problems."
            )
        else:
            failing = [
                p.summary if p.summary.startswith(p.label) else f"{p.label}: {p.summary}"
                for p in c.parts
                if p.status == CheckStatus.FAILED
            ]
            out.append(f"{title} failed. " + (" ".join(failing) if failing else c.summary))
    missing = sorted(
        {
            i.message.split()[1]
            for c in ver.checks
            for i in c.issues
            if i.category == IssueCategory.ENVIRONMENT and i.message.startswith("collection ")
        }
    )
    if env_checks:
        what = (
            f"collections {', '.join(missing)} are"
            if len(missing) > 1
            else (f"collection {missing[0]} is" if missing else "some required content is")
        )
        out.append(
            f"Not checked: {what} not installed on the check server, so content that uses them could not be "
            f"verified ({', '.join(env_checks)}). This is a server setup problem, not a conversion problem: install "
            "them there (they are listed in collections/requirements.yml) or turn on 'Install required collections "
            "before checks' in Settings."
        )
    out.extend(style)
    if result == BranchResult.INCOMPLETE:
        skipped = [c.title or c.name for c in ver.checks if c.status == CheckStatus.SKIPPED]
        out.append("Everything that was checked passed, but these checks could not finish: " + ", ".join(skipped) + ".")
    if result == BranchResult.CERTIFIED:
        out.append("Every check passed and every Ansible file is exact.")
    return out


_CAT_ORDER = {
    IssueCategory.BLOCKING: 0,
    IssueCategory.MIGRATION: 1,
    IssueCategory.ENVIRONMENT: 2,
    IssueCategory.BEST_PRACTICE: 3,
}


def check_views(checks: list[CheckResult]) -> list[dict[str, Any]]:
    """Per check: counts by category, the most frequent rules, and the issues most important first."""
    views: list[dict[str, Any]] = []
    for c in checks:
        n: Counter[tuple[str, str]] = Counter()
        files: dict[tuple[str, str], set[str]] = {}
        for i in c.issues:
            key = (i.rule or i.source, i.category.value)
            n[key] += 1
            files.setdefault(key, set()).add(i.file)
        rules = [
            {"rule": k[0], "category": k[1], "count": v, "files": len(files[k])}
            for k, v in sorted(n.items(), key=lambda kv: (-kv[1], kv[0][0]))
        ]
        issues = sorted(c.issues, key=lambda i: (_CAT_ORDER[i.category], i.file, i.line, i.rule))
        views.append({"check": c, "counts": c.counts(), "rules": rules, "issues": issues})
    return views


def write_certificate(cert: Certificate, out_dir: Path, stem: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{stem}.json"
    html_path = out_dir / f"{stem}.html"
    json_path.write_text(json.dumps(cert.model_dump(mode="json"), indent=2), encoding="utf-8")
    html = _ENV.get_template("certificate.html.j2").render(c=cert, target=TARGET, views=check_views(cert.checks))
    html_path.write_text(html, encoding="utf-8")
    return json_path, html_path
