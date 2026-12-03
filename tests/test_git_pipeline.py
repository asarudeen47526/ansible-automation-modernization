"""Git + pipeline: the source branch is never modified, aap216/<branch> is created, runs are
resumable, idempotent and deterministic, and every stage writes its JSON."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from aapconv.config import Manifest, RepoSpec, Settings
from aapconv.engine.pipeline import STAGES, Pipeline
from aapconv.git import BranchExistsError, GitError, GitRepo
from aapconv.models import BranchResult, CheckStatus, FileKind

from conftest import git


def _manifest(repo: Path, **kw: object) -> Manifest:
    return Manifest(repos=[RepoSpec(name="legacy-repo", path=repo, lob="Payments", **kw)])


def _refs(repo: Path) -> dict[str, str]:
    return GitRepo(repo).branches()


def test_convert_creates_target_branches_and_never_touches_sources(
    sample_repo: Path, settings: Settings, routing
) -> None:
    before = _refs(sample_repo)
    head_before = git(sample_repo, "rev-parse", "HEAD")
    status_before = git(sample_repo, "status", "--porcelain")
    pipeline = Pipeline(settings, routing, use_configured_checks=False)
    results = pipeline.run(_manifest(sample_repo), list(STAGES))
    assert [r.error for r in results] == [None, None]

    after = _refs(sample_repo)
    for branch, sha in before.items():
        assert after[branch] == sha, f"source branch {branch} was modified"
    assert git(sample_repo, "rev-parse", "HEAD") == head_before
    assert git(sample_repo, "status", "--porcelain") == status_before
    assert set(after) == set(before) | {"aap216/master", "aap216/release/1.0"}

    repo = GitRepo(sample_repo)
    for branch in ("master", "release/1.0"):
        target = repo.commit_info(f"aap216/{branch}")
        assert target.parents == (before[branch],)
        message = git(sample_repo, "log", "-1", "--format=%B", f"aap216/{branch}")
        assert "Rules: " in message and "R1=" in message and f"Source-Commit: {before[branch]}" in message
        paths = {e.path for e in repo.ls_tree(target.sha)}
        assert "collections/requirements.yml" in paths
        site = git(sample_repo, "show", f"aap216/{branch}:site.yml")
        assert "ansible.builtin.import_playbook: playbooks/webservers.yml" in site
        reqs = git(sample_repo, "show", f"aap216/{branch}:collections/requirements.yml")
        assert "ansible.posix" in reqs


def test_every_stage_writes_json_and_certificate(sample_repo: Path, settings: Settings, routing) -> None:
    pipeline = Pipeline(settings, routing, use_configured_checks=False)
    (result,) = pipeline.run(_manifest(sample_repo, branches=["master"]), list(STAGES))
    d = pipeline.branch_dir("legacy-repo", "master")
    for stage in ("scan", "plan", "convert", "verify", "certify"):
        raw = json.loads((d / f"{stage}.json").read_text(encoding="utf-8"))
        assert raw["fingerprint"] and raw["data"]
    assert (d / "certificate.html").is_file() and (d / "ledger.csv").is_file()
    assert json.loads((d / "certificate.json").read_text(encoding="utf-8"))["result"]
    cert = result.stages["certify"]
    equivalence = next(c for c in cert.checks if c.name == "equivalence")
    assert equivalence.status == CheckStatus.PASSED
    # EE and AAP are not configured in this test, so the certificate is INCOMPLETE or REVIEW
    # (the sample deliberately contains a removed module), never CERTIFIED.
    assert cert.result in (BranchResult.REVIEW, BranchResult.INCOMPLETE)
    assert any("docker" in item for item in cert.review_items)
    assert cert.file_counts["certified"] == cert.file_counts["ansible_files"]
    plan = result.stages["plan"]
    assert plan.tier_counts["T1"] > 0 and plan.tier_counts["T3"] >= 1
    scan = result.stages["scan"]
    kinds = {f.path: f.kind for f in scan.files}
    assert kinds["site.yml"] == FileKind.PLAY
    assert kinds["roles/webserver/tasks/main.yml"] == FileKind.TASKS
    assert kinds["roles/webserver/defaults/main.yml"] == FileKind.VARS
    assert kinds["requirements.yml"] == FileKind.REQUIREMENTS
    assert "cmdb_update" in scan.custom_modules

    out, metrics = pipeline.report()
    assert out.is_file()
    lob = metrics["lobs"][0]
    assert lob["lob"] == "Payments" and lob["repos"][0]["branches"][0]["branch"] == "master"


def test_rerun_is_resumable_idempotent_and_deterministic(
    sample_repo: Path, settings: Settings, routing, tmp_path: Path
) -> None:
    p1 = Pipeline(settings, routing, use_configured_checks=False)
    (first,) = p1.run(_manifest(sample_repo, branches=["master"]), ["convert"])
    sha = first.stages["convert"].target_commit
    assert first.stages["convert"].created

    # Same inputs: the stage is loaded from its JSON, nothing is rewritten.
    (again,) = Pipeline(settings, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["master"]), ["convert"]
    )
    assert again.stages["convert"].target_commit == sha

    # Forced: recomputed, but the branch already has exactly this content -> reused, same commit.
    (forced,) = Pipeline(settings, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["master"]), ["convert"], force=True
    )
    assert forced.stages["convert"].target_commit == sha and not forced.stages["convert"].created

    # A fresh clone elsewhere produces the identical commit id.
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--no-local", str(sample_repo), str(clone))
    git(clone, "branch", "-q", "-D", "aap216/master") if "aap216/master" in _refs(clone) else None
    other = Settings(work_dir=tmp_path / "work2", routing=settings.routing)
    (third,) = Pipeline(other, routing, use_configured_checks=False).run(
        Manifest(repos=[RepoSpec(name="legacy-repo", path=clone, branches=["master"])]), ["convert"]
    )
    assert third.stages["convert"].target_commit == sha


def test_converted_branch_converts_to_nothing(sample_repo: Path, settings: Settings, routing) -> None:
    Pipeline(settings, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["master"]), ["convert"]
    )
    git(sample_repo, "branch", "-q", "again", "aap216/master")
    s2 = Settings(work_dir=settings.work_dir / "second", routing=settings.routing)
    (res,) = Pipeline(s2, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["again"]), ["convert"]
    )
    conv = res.stages["convert"]
    assert conv.rule_counts == {}, "converting converted content must change nothing"


def test_existing_different_target_branch_is_not_overwritten(sample_repo: Path, settings: Settings, routing) -> None:
    git(sample_repo, "branch", "-q", "aap216/master", "release/1.0")  # someone else's content
    (res,) = Pipeline(settings, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["master"]), ["convert"]
    )
    assert res.error and "already exists" in res.error
    settings.update_existing_branches = True
    (res,) = Pipeline(settings, routing, use_configured_checks=False).run(
        _manifest(sample_repo, branches=["master"]), ["convert"], force=True
    )
    assert res.error is None
    info = GitRepo(sample_repo).commit_info("aap216/master")
    assert info.parents == (git(sample_repo, "rev-parse", "release/1.0"),)  # added on top, not forced


def test_write_branch_refuses_refs_outside_prefix(sample_repo: Path) -> None:
    repo = GitRepo(sample_repo)
    base = repo.rev_parse("master")
    assert base
    with pytest.raises(GitError):
        repo.write_branch(base, {}, "master", "x", ("a", "a@b"), "aap216/")
    with pytest.raises(GitError):
        repo.write_branch(base, {}, "release/1.0", "x", ("a", "a@b"), "")


def test_branch_exists_error_type(sample_repo: Path) -> None:
    repo = GitRepo(sample_repo)
    base = repo.rev_parse("master")
    assert base
    repo.write_branch(base, {"a.txt": ("100644", b"one\n")}, "aap216/x", "m", ("a", "a@b"), "aap216/")
    with pytest.raises(BranchExistsError):
        repo.write_branch(base, {"a.txt": ("100644", b"two\n")}, "aap216/x", "m", ("a", "a@b"), "aap216/")


def test_identical_files_across_branches_are_converted_once(sample_repo: Path, settings: Settings, routing) -> None:
    pipeline = Pipeline(settings, routing, use_configured_checks=False)
    pipeline.settings.workers = 1
    pipeline.run(_manifest(sample_repo), ["convert"])
    assert pipeline.converter.stats["dedup_hits"] > 0


def test_directory_mode(tmp_path: Path, settings: Settings, routing) -> None:
    from aapconv.engine.pipeline import run_directory

    from conftest import SAMPLE

    src = tmp_path / "src"
    shutil.copytree(SAMPLE, src)
    before = {p: p.read_bytes() for p in src.rglob("*") if p.is_file()}
    res = run_directory(src, tmp_path / "out", "legacy", settings, routing)
    assert {p: p.read_bytes() for p in src.rglob("*") if p.is_file()} == before, "source must not change"
    out = tmp_path / "out" / "converted"
    assert "ansible.builtin.import_playbook" in (out / "site.yml").read_text()
    assert (out / "collections" / "requirements.yml").is_file()
    assert "--- a/site.yml" in res.patch and "+++ b/collections/requirements.yml" in res.patch
    assert next(c for c in res.certificate.checks if c.name == "equivalence").status == CheckStatus.PASSED
