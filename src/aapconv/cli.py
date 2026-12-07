"""Command line: ``aapconv <command>`` (or ``python -m aapconv``)."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import TARGET, __version__
from .config import Manifest, RepoSpec, Settings, load_manifest, load_settings
from .engine.pipeline import STAGES, Pipeline, ledger_csv, run_directory, stages_for
from .log import configure
from .models import BranchResult
from .rules.order import ORDER
from .rules.routing import RoutingTable
from .verify import runner_for

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help=f"aapconv {__version__}: rule-based Ansible 2.9 -> {TARGET} converter.",
)
routing_app = typer.Typer(help="Inspect or pin the ansible-core routing table.", no_args_is_help=True)
app.add_typer(routing_app, name="routing")
console = Console(stderr=True)

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Settings file (default ./aapconv.yml).")]
ManifestOpt = Annotated[Path | None, typer.Option("--manifest", "-m", help="Repository manifest (repos.yml).")]
RepoPathOpt = Annotated[Path | None, typer.Option("--repo-path", help="A single local git repository.")]
BranchOpt = Annotated[list[str] | None, typer.Option("--branch", "-b", help="Branch(es) of --repo-path.")]
OnlyOpt = Annotated[list[str] | None, typer.Option("--repo", "-r", help="Only these manifest repos.")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Re-run stages even if their inputs did not change.")]


def load_routing(settings: Settings) -> RoutingTable:
    r = settings.routing
    if r.snapshot:
        return RoutingTable.from_snapshot(r.snapshot)
    if r.ansible_core_path:
        return RoutingTable.from_ansible_core(r.ansible_core_path, r.collections_paths)
    return RoutingTable.discover(r.collections_paths)


def _setup(config: Path | None) -> tuple[Settings, RoutingTable]:
    settings = load_settings(config)
    configure(settings.work_dir / "logs" / "aapconv.jsonl", verbose=False)
    try:
        routing = load_routing(settings)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(3) from exc
    return settings, routing


def _manifest(manifest: Path | None, repo_path: Path | None, branch: list[str] | None) -> Manifest:
    if manifest:
        return load_manifest(manifest)
    if repo_path:
        return Manifest(
            repos=[
                RepoSpec(
                    name=repo_path.resolve().name.removesuffix(".git"),
                    path=repo_path.resolve(),
                    branches=branch or None,
                )
            ]
        )
    console.print("[red]Give --manifest repos.yml or --repo-path PATH.[/red]")
    raise typer.Exit(2)


def _run(
    stage: str,
    config: Path | None,
    manifest: Path | None,
    repo_path: Path | None,
    branch: list[str] | None,
    only: list[str] | None,
    force: bool,
    fail_on_review: bool = False,
) -> None:
    settings, routing = _setup(config)
    m = _manifest(manifest, repo_path, branch)
    pipeline = Pipeline(settings, routing)
    results = pipeline.run(m, stages_for([stage]), repos=only, force=force)
    table = Table(title=f"aapconv {stage}")
    for col in ("repo", "branch", "result", "detail"):
        table.add_column(col)
    worst = 0
    for r in results:
        if r.error:
            table.add_row(r.repo, r.branch, "[red]error[/red]", r.error[:120])
            worst = max(worst, 2)
            continue
        if "certify" in r.stages:
            c = r.stages["certify"]
            colour = {"CERTIFIED": "green", "INCOMPLETE": "yellow", "REVIEW": "red"}[c.result.value]
            table.add_row(
                r.repo,
                r.branch,
                f"[{colour}]{c.result.value}[/{colour}]",
                f"{c.file_counts['certified']}/{c.file_counts['ansible_files']} certified",
            )
            if c.result == BranchResult.REVIEW and fail_on_review:
                worst = max(worst, 1)
        elif "convert" in r.stages:
            c = r.stages["convert"]
            table.add_row(
                r.repo,
                r.branch,
                "converted",
                f"{c.target_branch} @ {str(c.target_commit)[:10]} ({sum(c.rule_counts.values())} changes)",
            )
        elif "plan" in r.stages:
            p = r.stages["plan"]
            table.add_row(r.repo, r.branch, "planned", " ".join(f"{k}={v}" for k, v in p.tier_counts.items()))
        else:
            s = r.stages["scan"]
            table.add_row(r.repo, r.branch, "scanned", f"{len(s.files)} files")
    console.print(table)
    stats = pipeline.converter.stats
    if stats:
        console.print(f"unique files converted: {stats['converted_unique']}, de-duplicated: {stats['dedup_hits']}")
    console.print(f"Outputs: {settings.work_dir.resolve()}")
    raise typer.Exit(worst)


@app.command()
def scan(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
) -> None:
    """List and classify files per branch (git ls-tree, no checkout)."""
    _run("scan", config, manifest, repo_path, branch, repo, force)


@app.command()
def plan(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
) -> None:
    """Run every rule in report-only mode and grade findings T1/T2/T3."""
    _run("plan", config, manifest, repo_path, branch, repo, force)


@app.command()
def convert(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
) -> None:
    """Create aap216/<branch> commits (local only; never pushes, never touches source branches)."""
    _run("convert", config, manifest, repo_path, branch, repo, force)


@app.command()
def verify(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
) -> None:
    """Static verification: equivalence, loads under 2.16, modules/arguments, template readiness."""
    _run("verify", config, manifest, repo_path, branch, repo, force)


@app.command()
def certify(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
    fail_on_review: Annotated[bool, typer.Option(help="Exit 1 if any branch needs review.")] = False,
) -> None:
    """Write one certificate (JSON + HTML) per repo + branch."""
    _run("certify", config, manifest, repo_path, branch, repo, force, fail_on_review)


@app.command()
def run(
    config: ConfigOpt = None,
    manifest: ManifestOpt = None,
    repo_path: RepoPathOpt = None,
    branch: BranchOpt = None,
    repo: OnlyOpt = None,
    force: ForceOpt = False,
    fail_on_review: Annotated[bool, typer.Option(help="Exit 1 if any branch needs review.")] = False,
) -> None:
    """All stages (scan, plan, convert, verify, certify) and then the metrics report."""
    settings, routing = _setup(config)
    m = _manifest(manifest, repo_path, branch)
    pipeline = Pipeline(settings, routing)
    results = pipeline.run(m, list(STAGES), repos=repo, force=force)
    out, metrics = pipeline.report()
    errors = [r for r in results if r.error]
    for r in errors:
        console.print(f"[red]{r.repo} {r.branch}: {r.error}[/red]")
    t = metrics["totals"]
    console.print(
        f"branches: {t['branches']}  certified: {t['branches_certified']}  incomplete: "
        f"{t['branches_incomplete']}  review: {t['branches_review']}  -> {out}"
    )
    if errors:
        raise typer.Exit(2)
    if fail_on_review and t["branches_review"]:
        raise typer.Exit(1)


@app.command()
def report(config: ConfigOpt = None) -> None:
    """Aggregate certificates into metrics.json (per LOB, repo and branch)."""
    settings, routing = _setup(config)
    out, metrics = Pipeline(settings, routing, use_configured_checks=False).report()
    console.print(json.dumps(metrics["totals"], indent=2))
    console.print(f"Wrote {out}")


@app.command(name="dir")
def convert_dir(
    source: Annotated[Path, typer.Argument(help="Directory to convert (not modified).")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Output directory.")],
    config: ConfigOpt = None,
    fail_on: Annotated[str, typer.Option(help="review | never")] = "never",
    approvals: Annotated[
        Path | None,
        typer.Option(help="JSON list of approved fixes (as exported from the web UI's approvals.json) to apply."),
    ] = None,
) -> None:
    """Convert a plain directory (no git) into OUT/converted, with ledger and certificate."""
    from .models import Approval

    settings, routing = _setup(config)
    approved = (
        [Approval.model_validate(a) for a in json.loads(approvals.read_text(encoding="utf-8"))] if approvals else []
    )
    res = run_directory(
        source.resolve(),
        out.resolve(),
        source.resolve().name,
        settings,
        routing,
        runner=runner_for(settings),
        approvals=[a for a in approved if a.path],
    )
    out.mkdir(parents=True, exist_ok=True)
    files = [*res.conversion.files, *([res.conversion.requirements] if res.conversion.requirements else [])]
    (out / "convert.json").write_text(res.conversion.model_dump_json(indent=1), encoding="utf-8")
    (out / "verify.json").write_text(res.verification.model_dump_json(indent=1), encoding="utf-8")
    (out / "ledger.csv").write_text(ledger_csv(files), encoding="utf-8")
    (out / "migration.patch").write_text(res.patch, encoding="utf-8")
    from .certify import write_certificate

    write_certificate(res.certificate, out, "certificate")
    c = res.certificate
    console.print(
        f"{c.result.value}: {c.file_counts['converted']} converted, {c.file_counts['review']} review, "
        f"{c.file_counts['certified']}/{c.file_counts['ansible_files']} certified -> {out}"
    )
    if approved:
        console.print(f"approved fixes applied: {len(c.approved_fixes)} of {len(approved)}")
    if fail_on == "review" and c.result == BranchResult.REVIEW:
        raise typer.Exit(1)


@app.command(name="test")
def test_dir(
    source: Annotated[Path, typer.Argument(help="Directory with converted content (not modified).")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Output directory for the report.")],
    config: ConfigOpt = None,
) -> None:
    """Test content that should already be converted: nothing is changed; anything a rule would still
    change is reported as 'not yet converted'. Exits 1 unless the content passes (for CI pipelines)."""
    from .certify import write_certificate
    from .engine.pipeline import NOT_YET

    settings, routing = _setup(config)
    res = run_directory(
        source.resolve(),
        out.resolve(),
        source.resolve().name,
        settings,
        routing,
        runner=runner_for(settings),
        test_only=True,
    )
    shutil.rmtree(out / "converted", ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    files = [*res.conversion.files, *([res.conversion.requirements] if res.conversion.requirements else [])]
    (out / "test.json").write_text(res.conversion.model_dump_json(indent=1), encoding="utf-8")
    (out / "verify.json").write_text(res.verification.model_dump_json(indent=1), encoding="utf-8")
    (out / "findings.csv").write_text(ledger_csv(files), encoding="utf-8")
    write_certificate(res.certificate, out, "report")
    pending = [f for r in files for f in r.findings if f.message.startswith(NOT_YET)]
    for f in pending[:20]:
        console.print(f"  {f.file}:{f.line}  {f.message}", markup=False)
    if len(pending) > 20:
        console.print(f"  ... and {len(pending) - 20} more (see findings.csv)")
    c = res.certificate
    verdict = "PASSED" if c.result != BranchResult.REVIEW else "NEEDS WORK"
    console.print(
        f"{verdict}: {c.file_counts['certified']}/{c.file_counts['ansible_files']} Ansible files pass, "
        f"{len({f.file for f in pending})} file(s) not yet converted ({len(pending)} change(s)) -> {out}"
    )
    if c.result == BranchResult.REVIEW:
        raise typer.Exit(1)


@app.command()
def rules(
    catalogue: Annotated[bool, typer.Option("--catalogue", help="Also show rules.yml coverage")] = False,
) -> None:
    """List the rules in the order they run (and, with --catalogue, which rule implements each rules.yml id)."""
    table = Table(title="aapconv rules (fixed order)")
    for col in ("id", "tier", "title", "source"):
        table.add_column(col)
    for cls in ORDER:
        table.add_row(cls.id + (" (optional)" if cls.optional else ""), cls.tier.value, cls.title, cls.source)
    Console().print(table)
    if catalogue:
        from .rules.catalogue import load_catalogue
        from .rules.order import coverage

        cov = coverage()
        cat = Table(title="rules.yml catalogue coverage")
        for col in ("id", "action", "tier", "implemented by", "change"):
            cat.add_column(col)
        for e in load_catalogue().rules:
            cat.add_row(e.id, e.action, e.tier, ", ".join(cov.get(e.id, [])) or "MISSING", e.change)
        Console().print(cat)


@routing_app.command("snapshot")
def routing_snapshot(
    out: Annotated[Path, typer.Option("--out", "-o")],
    ansible_core_path: Annotated[Path | None, typer.Option()] = None,
    collections_path: Annotated[list[Path] | None, typer.Option()] = None,
) -> None:
    """Pin the routing table of an ansible-core install (and collections) to a JSON snapshot."""
    paths = collections_path or []
    table = (
        RoutingTable.from_ansible_core(ansible_core_path, paths) if ansible_core_path else RoutingTable.discover(paths)
    )
    out.write_text(json.dumps(table.to_snapshot(), indent=1, sort_keys=True), encoding="utf-8")
    console.print(
        f"ansible-core {table.ansible_core_version}: {len(table.builtin_modules)} builtin modules, "
        f"{len(table.builtin_routing)} routing entries, {len(table.collection_routing)} collections; "
        f"sha256 {table.sha256[:16]} -> {out}"
    )


@routing_app.command("resolve")
def routing_resolve(names: list[str], config: ConfigOpt = None) -> None:
    """Show how module names resolve."""
    _settings, routing = _setup(config)
    for n in names:
        r = routing.resolve(n)
        console.print(f"{n}: {r.kind.value} {r.fqcn or ''} {r.deprecated or ''} {r.removed or ''}".rstrip())


@app.command()
def mirror(
    manifest: Annotated[Path, typer.Option("--manifest", "-m")],
    user_env: Annotated[str, typer.Option(help="Env var with the SCM username.")] = "AAPCONV_SCM_USER",
    token_env: Annotated[str, typer.Option(help="Env var with the SCM token.")] = "AAPCONV_SCM_TOKEN",  # noqa: S107 - an env var name, not a secret
    ca_bundle: Annotated[str, typer.Option()] = "",
) -> None:
    """Clone or update local mirrors (repo.path) from repo.url. Read-only towards the SCM."""
    from .git.remote import MirrorError
    from .git.remote import mirror as do_mirror

    m = load_manifest(manifest)
    token = os.environ.get(token_env, "")
    failed = 0
    for spec in m.repos:
        if not spec.url:
            continue
        try:
            do_mirror(spec.url, spec.path, username=os.environ.get(user_env, ""), token=token, ca_bundle=ca_bundle)
            console.print(f"[green]mirrored[/green] {spec.name}")
        except MirrorError as exc:
            failed += 1
            console.print(f"[red]{spec.name}: {exc}[/red]")
    raise typer.Exit(1 if failed else 0)


@app.command()
def doctor(config: ConfigOpt = None) -> None:
    """Check routing table, git and the optional 2.16 toolchain."""
    settings = load_settings(config)
    info: dict[str, object] = {
        "aapconv": __version__,
        "python": sys.version.split()[0],
        "git": shutil.which("git") is not None,
    }
    try:
        table = load_routing(settings)
        info["routing"] = {
            "source": table.source,
            "ansible_core": table.ansible_core_version,
            "builtin_modules": len(table.builtin_modules),
            "sha256": table.sha256,
        }
    except (FileNotFoundError, ValueError) as exc:
        info["routing"] = f"NOT READY: {exc}"
    info["ee_mode"] = settings.ee.mode
    for tool in ("ansible-playbook", "ansible-doc", "ansible-lint", "ansible-galaxy", settings.ee.engine):
        info[tool] = shutil.which(tool) is not None
    ready = isinstance(info["routing"], dict) and bool(info["git"])
    info["ready"] = ready
    print(json.dumps(info, indent=2))
    raise typer.Exit(0 if ready else 1)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8080) -> None:
    """Start the web application."""
    import uvicorn

    console.print(f"aapconv {__version__} -> http://{host}:{port}")
    uvicorn.run("aapconv.web.server:app", host=host, port=port)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
