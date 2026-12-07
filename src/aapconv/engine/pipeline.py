"""Stage pipeline: scan -> plan -> convert -> verify -> certify (per repo + branch), then report.

Every stage writes ``<work>/repos/<repo>/<branch>/<stage>.json`` with a fingerprint of its
inputs. Re-running skips any stage whose fingerprint is unchanged, so a run that stops half way
resumes where it stopped. Branches are processed in parallel with a bounded worker pool.
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import re
import shutil
import traceback
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .. import __version__
from ..certify import certify, write_certificate
from ..config import Manifest, RepoSpec, Settings
from ..git import GitRepo
from ..log import event
from ..models import (
    Approval,
    BranchConversion,
    BranchPlan,
    BranchScan,
    BranchVerification,
    Certificate,
    FileResult,
    FileStatus,
    Finding,
    Tier,
)
from ..report import build_metrics
from ..rules.routing import RoutingTable
from ..scan import DirSource, GitSource, blob_id, scan_source
from ..verify import runner_for, template_inventory, verify_branch
from ..verify.runner import CommandRunner
from ..verify.templates import TemplateInventory
from .branch import BranchWork, Converter, commit_message

STAGES = ("scan", "plan", "convert", "verify", "certify")
REQUIRES = {
    "scan": ("scan",),
    "plan": ("scan", "plan"),
    "convert": ("scan", "convert"),
    "verify": ("scan", "convert", "verify"),
    "certify": ("scan", "convert", "verify", "certify"),
}
M = TypeVar("M", bound=BaseModel)


def _sha(*parts: object) -> str:
    return hashlib.sha256(json.dumps([str(p) for p in parts]).encode()).hexdigest()


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name.replace("/", "__"))


def stages_for(requested: Iterable[str]) -> list[str]:
    wanted: set[str] = set()
    for s in requested:
        if s == "all":
            wanted.update(STAGES)
        elif s in REQUIRES:
            wanted.update(REQUIRES[s])
        else:
            raise ValueError(f"Unknown stage '{s}'. Use one of: {', '.join(STAGES)}, all")
    return [s for s in STAGES if s in wanted]


def ledger_csv(files: Iterable[FileResult]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["file", "line", "rule_id", "tier", "before", "after", "message"])
    for r in files:
        for c in r.changes:
            w.writerow([c.file, c.line, c.rule_id, "T1", c.before, c.after, ""])
        for f in r.findings:
            w.writerow([f.file, f.line, f.rule_id, f.tier.value, "", "", f.message])
    return buf.getvalue()


@dataclass
class BranchOutcome:
    repo: str
    branch: str
    stages: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        routing: RoutingTable,
        *,
        runner: CommandRunner | None = None,
        templates: TemplateInventory | None = None,
        converter: Converter | None = None,
        use_configured_checks: bool = True,
    ) -> None:
        self.settings = settings
        self.routing = routing
        self.converter = converter or Converter(settings, routing)
        self.runner = runner if runner is not None or not use_configured_checks else runner_for(settings)
        self._templates = templates
        self._templates_loaded = templates is not None or not use_configured_checks
        self.engine_fp = _sha(__version__, settings.fingerprint(), routing.sha256)

    # ------------------------------------------------------------------ helpers
    @property
    def templates(self) -> TemplateInventory | None:
        if not self._templates_loaded:
            self._templates = template_inventory(self.settings)
            self._templates_loaded = True
        return self._templates

    def branch_dir(self, repo: str, branch: str) -> Path:
        return self.settings.work_dir / "repos" / slug(repo) / slug(branch)

    def _stage(self, path: Path, fingerprint: str, model: type[M], force: bool, build: Callable[[], M]) -> M:
        if path.is_file() and not force:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if raw.get("fingerprint") == fingerprint:
                    return model.model_validate(raw["data"])
            except (json.JSONDecodeError, KeyError, ValueError):
                pass
        result = build()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "stage": path.stem,
            "fingerprint": fingerprint,
            "aapconv": __version__,
            "data": result.model_dump(mode="json"),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        tmp.replace(path)
        return result

    # ------------------------------------------------------------------ git repositories
    def branches(self, spec: RepoSpec) -> list[str]:
        if spec.branches:
            return list(spec.branches)
        prefix = self.settings.branch_prefix
        return sorted(b for b in GitRepo(spec.path).branches() if not b.startswith(prefix))

    def run_branch(self, spec: RepoSpec, branch: str, stages: Sequence[str], force: bool = False) -> BranchOutcome:
        out = BranchOutcome(spec.name, branch)
        try:
            self._run_branch(spec, branch, stages, force, out)
        except Exception as exc:  # noqa: BLE001 - one broken branch must not stop the run
            out.error = f"{type(exc).__name__}: {exc}"
            event("branch_failed", repo=spec.name, branch=branch, outcome="error", detail=out.error)
            event("branch_failed_trace", repo=spec.name, branch=branch, detail=traceback.format_exc(limit=5))
        return out

    def _run_branch(self, spec: RepoSpec, branch: str, stages: Sequence[str], force: bool, out: BranchOutcome) -> None:
        repo = GitRepo(spec.path)
        commit = repo.rev_parse(f"refs/heads/{branch}")
        if commit is None:
            raise ValueError(f"branch '{branch}' not found in {spec.path}")
        d = self.branch_dir(spec.name, branch)
        source = GitSource(repo, commit)
        contents: dict[str, bytes] = {}

        scan_fp = _sha("scan", __version__, commit, self.settings.max_file_bytes)

        def do_scan() -> BranchScan:
            scan, data = scan_source(spec.name, branch, commit, source, self.settings.max_file_bytes)
            contents.update(data)
            return scan

        scan = self._stage(d / "scan.json", scan_fp, BranchScan, force, do_scan)
        out.stages["scan"] = scan
        event("stage", stage="scan", repo=spec.name, branch=branch, outcome="ok", count=len(scan.files))

        def load_contents() -> dict[str, bytes]:
            if not contents:
                contents.update(source.read({f.blob for f in scan.files}))
            return contents

        conv_fp = _sha("convert", scan_fp, self.engine_fp)
        if "plan" in stages:
            plan = self._stage(
                d / "plan.json",
                _sha("plan", conv_fp),
                BranchPlan,
                force,
                lambda: self.converter.plan(scan, load_contents()),
            )
            out.stages["plan"] = plan
            event(
                "stage", stage="plan", repo=spec.name, branch=branch, outcome="ok", count=sum(plan.tier_counts.values())
            )
        if "convert" not in stages:
            return

        def do_convert() -> BranchConversion:
            work = self.converter.work(scan, load_contents())
            return self._commit(repo, scan, work)

        conv = self._stage(d / "convert.json", conv_fp, BranchConversion, force, do_convert)
        (d / "ledger.csv").write_text(
            ledger_csv([*conv.files, *([conv.requirements] if conv.requirements else [])]), encoding="utf-8"
        )
        out.stages["convert"] = conv
        event(
            "stage",
            stage="convert",
            repo=spec.name,
            branch=branch,
            outcome="created" if conv.created else "reused",
            count=sum(conv.rule_counts.values()),
        )
        if "verify" not in stages:
            return

        ver_fp = _sha(
            "verify",
            conv_fp,
            conv.target_commit,
            self.settings.ee.model_dump_json(),
            self.settings.aap.model_dump_json(),
        )
        target = conv.target_commit or commit

        def do_verify() -> BranchVerification:
            files, checks, ready = verify_branch(
                scan=scan,
                conversion=conv,
                read_original=repo.cat_blobs,
                read_converted=repo.cat_blobs,
                export_converted=lambda dest: repo.export_tree(target, dest),
                target_paths=[e.path for e in repo.ls_tree(target)],
                routing=self.routing,
                options=self.converter.options,
                rules=self.converter.rules,
                settings=self.settings,
                runner=self.runner,
                templates=self.templates,
                repo_url=spec.url,
                context_for=lambda p, k: self.converter.context(scan, p, k),
            )
            return BranchVerification(
                repo=spec.name,
                branch=branch,
                target_commit=conv.target_commit,
                files=files,
                checks=checks,
                templates=ready,
            )

        ver = self._stage(d / "verify.json", ver_fp, BranchVerification, force, do_verify)
        out.stages["verify"] = ver
        event(
            "stage",
            stage="verify",
            repo=spec.name,
            branch=branch,
            outcome="ok",
            count=sum(1 for c in ver.checks if c.status.value == "passed"),
        )
        if "certify" not in stages:
            return
        cert = self._stage(
            d / "certify.json",
            _sha("certify", ver_fp, spec.lob),
            Certificate,
            force,
            lambda: certify(conv, ver, spec.lob, self.routing.sha256),
        )
        write_certificate(cert, d, "certificate")
        write_certificate(cert, self.settings.work_dir / "certificates", f"{slug(spec.name)}__{slug(branch)}")
        out.stages["certify"] = cert
        event("stage", stage="certify", repo=spec.name, branch=branch, outcome=cert.result.value)

    def _commit(self, repo: GitRepo, scan: BranchScan, work: BranchWork) -> BranchConversion:
        assert scan.commit is not None
        target = f"{self.settings.branch_prefix}{scan.branch}"
        sha, created = repo.write_branch(
            scan.commit,
            work.new_content,
            target,
            commit_message(scan, work, self.routing.sha256),
            (self.settings.identity_name, self.settings.identity_email),
            self.settings.branch_prefix,
            self.settings.update_existing_branches,
        )
        return BranchConversion(
            repo=scan.repo,
            branch=scan.branch,
            source_commit=scan.commit,
            target_branch=target,
            target_commit=sha,
            created=created,
            files=work.files,
            requirements=work.requirements,
            rule_counts=work.rule_counts,
            collections=work.collections,
        )

    def run(
        self, manifest: Manifest, stages: Sequence[str], *, repos: Sequence[str] | None = None, force: bool = False
    ) -> list[BranchOutcome]:
        jobs: list[tuple[RepoSpec, str]] = []
        for spec in manifest.repos:
            if repos and spec.name not in repos:
                continue
            for branch in self.branches(spec):
                jobs.append((spec, branch))
        with ThreadPoolExecutor(max_workers=max(1, self.settings.workers)) as pool:
            results = list(pool.map(lambda j: self.run_branch(j[0], j[1], stages, force), jobs))
        return results

    def report(self) -> tuple[Path, dict[str, Any]]:
        certs = []
        for path in sorted((self.settings.work_dir / "repos").glob("*/*/certificate.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            certs.append(Certificate.model_validate(raw.get("data", raw)))
        metrics = build_metrics(certs)
        out = self.settings.work_dir / "metrics.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        return out, metrics


# ---------------------------------------------------------------------- directories (ZIP upload, CI)
@dataclass
class DirectoryResult:
    scan: BranchScan
    conversion: BranchConversion
    verification: BranchVerification
    certificate: Certificate
    patch: str
    originals: dict[str, str]
    converted: dict[str, str]


NOT_YET = "Not yet converted:"


def as_test(work: BranchWork) -> BranchWork:
    """Test mode: turn every edit the rules would make into a blocking finding and write nothing.

    Content that is fully converted for ansible-core 2.16 gets no edits, so it passes; anything a rule
    would still change is reported as "not yet converted" on its line.
    """
    files = list(work.files) + ([work.requirements] if work.requirements else [])
    for r in files:
        for c in r.changes:
            after = f"`{c.after.strip()}`" if c.after else "nothing (removed)"
            r.findings.append(
                Finding(
                    rule_id=c.rule_id,
                    tier=Tier.T2,
                    file=r.path,
                    line=c.line,
                    message=f"{NOT_YET} {c.rule_id} would change `{c.before.strip()}` to {after}.",
                )
            )
        if r.changes:
            r.findings.sort(key=lambda f: (f.line, f.rule_id, f.message))
            r.changes, r.new_blob, r.status = [], None, FileStatus.REVIEW
    return BranchWork(
        files=work.files, new_content={}, requirements=work.requirements, collections=work.collections, rule_counts={}
    )


def run_directory(
    src: Path,
    out_dir: Path,
    name: str,
    settings: Settings,
    routing: RoutingTable,
    *,
    runner: CommandRunner | None = None,
    write_tree: bool = True,
    branch: str = "(directory)",
    lob: str = "UNASSIGNED",
    test_only: bool = False,
    approvals: Sequence[Approval] = (),
) -> DirectoryResult:
    """Convert a directory tree into ``out_dir/converted`` and certify it (static checks only).

    ``branch`` and ``lob`` are labels for the certificate (for example the SCM branch the tree came from).
    ``test_only`` tests content that should already be converted: nothing is changed, every edit a rule
    would still make is a blocking finding, and the checks run on the files exactly as given.
    ``approvals`` are fixes a person approved for T2/T3 findings; they are applied on top of the rule changes
    where they still match (never in test mode), and verification proves nothing else changed.
    """
    converter = Converter(settings, routing, approvals=() if test_only else approvals)
    source = DirSource(src)
    scan, contents = scan_source(name, branch, None, source, settings.max_file_bytes)
    work = converter.work(scan, contents)
    if test_only:
        work = as_test(work)
    conv = BranchConversion(
        repo=name,
        branch=branch,
        source_commit=None,
        files=work.files,
        requirements=work.requirements,
        rule_counts=work.rule_counts,
        collections=work.collections,
        approved=work.approved,
    )
    tree = out_dir / "converted"
    if write_tree:
        if tree.exists():
            shutil.rmtree(tree)
        files, _skipped = source.list_files()
        for f in files:
            dest = tree / f.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / f.path, dest)
        for path, (_mode, data) in work.new_content.items():
            dest = tree / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        conv.output_dir = str(tree)
    new_by_blob = {blob_id(data): data for (_m, data) in work.new_content.values()}

    def read_converted(blobs: Sequence[str]) -> dict[str, bytes]:
        return {b: new_by_blob[b] for b in blobs}

    def export(dest: Path) -> None:
        shutil.copytree(tree, dest, dirs_exist_ok=True)

    files_v, checks, ready = verify_branch(
        scan=scan,
        conversion=conv,
        read_original=lambda b: source.read(b),
        read_converted=read_converted,
        export_converted=export,
        target_paths=[f.path for f in scan.files],
        routing=routing,
        options=converter.options,
        rules=converter.rules,
        settings=settings,
        runner=runner,
        templates=None,
        repo_url=None,
        context_for=lambda p, k: converter.context(scan, p, k),
    )
    ver = BranchVerification(
        repo=name, branch=conv.branch, target_commit=None, files=files_v, checks=checks, templates=ready
    )
    cert = certify(conv, ver, lob, routing.sha256)
    originals: dict[str, str] = {}
    converted: dict[str, str] = {}
    patch_parts: list[str] = []
    by_path = {f.path: f for f in scan.files}
    for path in sorted(work.new_content):
        new = work.new_content[path][1].decode("utf-8")
        old = contents[by_path[path].blob].decode("utf-8") if path in by_path else ""
        originals[path], converted[path] = old, new
        patch_parts.extend(
            difflib.unified_diff(
                old.splitlines(True), new.splitlines(True), f"a/{path}" if old else "/dev/null", f"b/{path}"
            )
        )
    return DirectoryResult(scan, conv, ver, cert, "".join(patch_parts), originals, converted)
