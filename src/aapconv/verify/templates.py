"""Check 4, template readiness: each job template that runs this repo + branch can switch to
``aap216/<branch>`` (its playbook exists on the new branch) and the target 2.16 EE exists.

Templates come from the read-only AAP API (GET only) or from an export file
(``{"job_templates": [...], "projects": [...], "execution_environments": [...]}``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..models import CheckResult, CheckStatus, TemplateReadiness
from .aap import AapClient

NAME = "template-readiness"


@dataclass
class TemplateInventory:
    job_templates: list[dict[str, Any]] = field(default_factory=list)
    projects: dict[str, dict[str, Any]] = field(default_factory=dict)
    ee_names: set[str] | None = None


def normalise_url(url: str | None) -> str:
    if not url:
        return ""
    u = urlparse(url.strip())
    path = re.sub(r"\.git$", "", u.path.rstrip("/"))
    host = (u.hostname or "").lower()
    if u.scheme in ("ssh", "") and "@" in url and ":" in url and not u.hostname:
        host, _, path = url.split("@", 1)[1].partition(":")
        path = "/" + re.sub(r"\.git$", "", path.rstrip("/"))
    path = re.sub(r"^/scm/", "/", path)  # Bitbucket Server clone URLs
    return f"{host}{path}".lower()


def from_file(path: Path) -> TemplateInventory:
    raw = json.loads(path.read_text(encoding="utf-8"))
    projects = {str(p["id"]): p for p in raw.get("projects", [])}
    ees = raw.get("execution_environments")
    return TemplateInventory(
        job_templates=list(raw.get("job_templates", [])),
        projects=projects,
        ee_names={str(e.get("name")) for e in ees} if ees is not None else None,
    )


def from_aap(client: AapClient, target_ee: str | None) -> TemplateInventory:
    templates = client.get_all("/api/v2/job_templates/")
    projects = {str(p["id"]): p for p in client.get_all("/api/v2/projects/")}
    ee_names = None
    if target_ee:
        found = client.get("/api/v2/execution_environments/", {"name": target_ee})
        ee_names = {str(e.get("name")) for e in found.get("results") or []}
    return TemplateInventory(templates, projects, ee_names)


def readiness(
    inv: TemplateInventory,
    repo_name: str,
    repo_url: str | None,
    branch: str,
    target_branch: str,
    target_paths: Iterable[str],
    target_ee: str | None,
) -> tuple[list[TemplateReadiness], CheckResult]:
    paths = set(target_paths)
    wanted_url = normalise_url(repo_url)
    out: list[TemplateReadiness] = []
    for jt in inv.job_templates:
        project = inv.projects.get(str(jt.get("project")))
        if project is None:
            continue
        same_repo = (
            (normalise_url(project.get("scm_url")) == wanted_url) if wanted_url else (project.get("name") == repo_name)
        )
        effective_branch = jt.get("scm_branch") or project.get("scm_branch") or ""
        if not same_repo or effective_branch != branch:
            continue
        reasons = []
        playbook = str(jt.get("playbook") or "")
        if playbook not in paths:
            reasons.append(f"playbook '{playbook}' not found on {target_branch}")
        if target_ee and inv.ee_names is not None and target_ee not in inv.ee_names:
            reasons.append(f"execution environment '{target_ee}' does not exist")
        if not project.get("allow_override"):
            reasons.append(
                "project does not allow branch override on templates; enable 'Allow Branch Override' "
                "or switch the project's branch"
            )
        out.append(
            TemplateReadiness(
                template_id=str(jt.get("id")),
                name=str(jt.get("name")),
                playbook=playbook,
                ready=not reasons,
                reasons=reasons,
            )
        )
    if not out:
        check = CheckResult(name=NAME, status=CheckStatus.PASSED, summary="No job templates use this branch.")
    elif all(t.ready for t in out):
        check = CheckResult(name=NAME, status=CheckStatus.PASSED, summary=f"{len(out)} template(s) ready to switch.")
    else:
        bad = [t for t in out if not t.ready]
        check = CheckResult(
            name=NAME,
            status=CheckStatus.FAILED,
            summary=f"{len(bad)} of {len(out)} template(s) not ready.",
            details=[f"{t.name} (id {t.template_id}): {'; '.join(t.reasons)}" for t in bad],
        )
    return out, check
