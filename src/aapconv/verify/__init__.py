"""Verify (no execution): equivalence, loads under 2.16, modules and arguments, template readiness."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ..config import Settings
from ..models import (
    TASK_FILE_KINDS,
    BranchConversion,
    BranchScan,
    CheckResult,
    CheckStatus,
    FileKind,
    FileVerification,
    TemplateReadiness,
    Verdict,
)
from ..rules.base import Rule, RuleContext, RuleOptions
from ..rules.r5_collections import REQUIREMENTS_PATH
from ..rules.routing import RoutingTable
from ..yamlio import DataLoadError, load_data
from .aap import AapClient, AapError
from .ee import load_checks
from .equivalence import verify_file
from .modules import check_modules, collect_usage
from .runner import CommandRunner, ContainerRunner, LocalRunner
from .templates import TemplateInventory, from_aap, from_file, readiness

EQUIVALENCE = "equivalence"


def runner_for(settings: Settings) -> CommandRunner | None:
    if settings.ee.mode == "local":
        return LocalRunner()
    if settings.ee.mode == "container":
        if not settings.ee.image:
            raise ValueError("ee.mode is 'container' but ee.image is not set")
        return ContainerRunner(settings.ee.engine, settings.ee.image)
    return None


def template_inventory(settings: Settings) -> TemplateInventory | None:
    if settings.aap.templates_file:
        return from_file(settings.aap.templates_file)
    if settings.aap.url:
        token = os.environ.get(settings.aap.token_env, "")
        if not token:
            raise AapError(f"AAP url is set but {settings.aap.token_env} is empty")
        verify: bool | str = settings.aap.ca_bundle or settings.aap.verify_tls
        client = AapClient(settings.aap.url, token, verify)
        try:
            return from_aap(client, settings.aap.target_ee)
        finally:
            client.close()
    return None


def _skipped(name: str, why: str) -> CheckResult:
    return CheckResult(name=name, status=CheckStatus.SKIPPED, summary=why)


def verify_branch(
    *,
    scan: BranchScan,
    conversion: BranchConversion,
    read_original: Callable[[Sequence[str]], Mapping[str, bytes]],
    read_converted: Callable[[Sequence[str]], Mapping[str, bytes]],
    export_converted: Callable[[Path], None],
    target_paths: Sequence[str],
    routing: RoutingTable,
    options: RuleOptions,
    rules: Sequence[Rule],
    settings: Settings,
    runner: CommandRunner | None,
    templates: TemplateInventory | None,
    repo_url: str | None,
    context_for: Callable[[str, FileKind], RuleContext],
) -> tuple[list[FileVerification], list[CheckResult], list[TemplateReadiness]]:
    # ---- 1. equivalence (every Ansible file, changed or not)
    results = {r.path: r for r in conversion.files}
    task_files = [f for f in scan.files if f.kind in TASK_FILE_KINDS]
    originals = read_original([f.blob for f in task_files])
    new_blobs = [results[f.path].new_blob for f in task_files if f.path in results and results[f.path].new_blob]
    converted = read_converted([b for b in new_blobs if b])
    verifications: list[FileVerification] = []
    for f in task_files:
        res = results.get(f.path)
        if res is None or res.kind == FileKind.ERROR:
            continue
        orig = originals[f.blob].decode("utf-8")
        conv = converted[res.new_blob].decode("utf-8") if res.new_blob else orig
        ctx = context_for(f.path, f.kind)
        verifications.append(verify_file(f.path, orig, conv, ctx, rules))
    req_problem = None
    if conversion.collections:
        req = conversion.requirements
        req_blob = req.new_blob if req and req.new_blob else None
        if req_blob is None:
            existing = next((f for f in scan.files if f.path == REQUIREMENTS_PATH), None)
            req_blob = existing.blob if existing else None
        if req_blob is None:
            req_problem = "collections/requirements.yml is missing"
        else:
            reader = read_converted if (req and req.new_blob) else read_original
            try:
                data = load_data(reader([req_blob])[req_blob].decode("utf-8"))
            except DataLoadError as exc:
                req_problem = f"collections/requirements.yml does not parse: {exc}"
            else:
                entries = data.get("collections") if isinstance(data, dict) else None
                listed = set()
                for item in entries if isinstance(entries, list) else []:
                    listed.add(item if isinstance(item, str) else str((item or {}).get("name")))
                missing = sorted(set(conversion.collections) - listed)
                if missing:
                    req_problem = f"collections/requirements.yml does not list: {', '.join(missing)}"
    review = [v for v in verifications if v.verdict == Verdict.REVIEW]
    details = [
        f"{v.path}: {d.path} original={d.original} converted={d.converted}" for v in review for d in v.differences
    ]
    if req_problem:
        details.append(req_problem)
    checks = [
        CheckResult(
            name=EQUIVALENCE,
            status=CheckStatus.FAILED if details else CheckStatus.PASSED,
            summary=(
                f"{len(verifications)} file(s) equal to normalise(original) as data."
                if not details
                else f"{len(review)} of {len(verifications)} file(s) differ from normalise(original)."
            ),
            details=details[:500],
        )
    ]

    # ---- 2 + 3. static checks inside the 2.16 EE
    if runner is None:
        checks.append(_skipped("loads-under-2.16", "Not run: no execution environment configured (ee.mode: off)."))
        checks.append(_skipped("modules-and-arguments", "Not run: no execution environment configured."))
    else:
        tmp = Path(tempfile.mkdtemp(prefix="aapconv-verify-"))
        try:
            tree = tmp / "tree"
            tree.mkdir()
            export_converted(tree)
            playbooks = sorted(f.path for f in scan.files if f.kind == FileKind.PLAY)
            checks.append(
                load_checks(
                    tree,
                    playbooks,
                    runner,
                    galaxy_install=settings.ee.galaxy_install,
                    lint_profile=settings.ee.lint_profile,
                    timeout=settings.ee.timeout,
                )
            )
            files = []
            for f in task_files:
                p = tree / f.path
                if p.is_file():
                    files.append((f.path, p.read_text(encoding="utf-8"), f.kind))
            checks.append(check_modules(collect_usage(files), runner, tree, scan.custom_modules, settings.ee.timeout))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---- 4. template readiness (read-only AAP API or export)
    ready: list[TemplateReadiness] = []
    if templates is None:
        checks.append(_skipped("template-readiness", "Not run: no AAP url or templates export configured."))
    elif conversion.target_branch is None:
        checks.append(_skipped("template-readiness", "Not run: directory conversion has no target branch."))
    else:
        ready, check = readiness(
            templates, scan.repo, repo_url, scan.branch, conversion.target_branch, target_paths, settings.aap.target_ee
        )
        checks.append(check)
    return verifications, checks, ready
