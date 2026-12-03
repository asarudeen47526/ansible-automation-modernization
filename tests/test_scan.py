"""Scanner: file classification and source readers (no checkout, git-compatible blob ids)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aapconv.git import GitRepo
from aapconv.models import FileKind
from aapconv.scan import DirSource, GitSource, blob_id, scan_source
from aapconv.scan.classify import classify, is_candidate

from conftest import SAMPLE, git


def _none(_: str) -> str | None:
    return None


@pytest.mark.parametrize(
    ("path", "text", "kind"),
    [
        ("site.yml", "- hosts: all\n  tasks: []\n", FileKind.PLAY),
        ("site.yml", "- import_playbook: a.yml\n", FileKind.PLAY),
        ("tasks/x.yml", "- name: t\n  command: /bin/true\n", FileKind.TASKS),
        ("roles/r/tasks/main.yml", "- debug: msg=hi\n", FileKind.TASKS),
        ("roles/r/handlers/main.yml", "- name: h\n  service: name=x state=restarted\n", FileKind.HANDLERS),
        ("roles/r/defaults/main.yml", "a: 1\n", FileKind.VARS),
        ("roles/r/meta/main.yml", "dependencies: []\n", FileKind.META),
        ("group_vars/all.yml", "a: 1\n", FileKind.VARS),
        ("requirements.yml", "- src: x\n", FileKind.REQUIREMENTS),
        ("secrets.yml", "$ANSIBLE_VAULT;1.1;AES256\n6162\n", FileKind.VAULT),
        (".github/workflows/ci.yml", "on: push\n", FileKind.OTHER),
        ("bad.yml", "a: [1\n", FileKind.ERROR),
        ("only_includes.yml", "- include: unknown.yml\n", FileKind.AMBIGUOUS),
    ],
)
def test_classify(path: str, text: str, kind: FileKind) -> None:
    assert classify(path, text, _none)[0] == kind


def test_include_only_resolves_targets() -> None:
    targets = {"web.yml": "- hosts: web\n  tasks: []\n", "steps.yml": "- debug: msg=x\n"}
    assert classify("site.yml", "- include: web.yml\n", targets.get)[0] == FileKind.PLAY
    assert classify("all.yml", "- include: steps.yml\n", targets.get)[0] == FileKind.TASKS


def test_candidates() -> None:
    assert is_candidate("a/b.yaml") and is_candidate("library/mod.py")
    assert not is_candidate("scripts/tool.py") and not is_candidate("README.md")


def test_dir_source_blob_ids_match_git(tmp_path: Path) -> None:
    files, _ = DirSource(SAMPLE).list_files()
    some = next(f for f in files if f.path == "site.yml")
    assert some.blob == blob_id((SAMPLE / "site.yml").read_bytes())
    assert some.blob == git(SAMPLE, "hash-object", "--no-filters", "site.yml")


def test_git_and_dir_sources_agree(sample_repo: Path) -> None:
    repo = GitRepo(sample_repo)
    commit = repo.rev_parse("master")
    assert commit
    g, _ = scan_source("r", "master", commit, GitSource(repo, commit), 1 << 20)
    d, _ = scan_source("r", "master", None, DirSource(SAMPLE), 1 << 20)
    assert {(f.path, f.blob, f.kind) for f in g.files} == {(f.path, f.blob, f.kind) for f in d.files}
    assert git(sample_repo, "status", "--porcelain") == ""  # reading never touches the work tree
