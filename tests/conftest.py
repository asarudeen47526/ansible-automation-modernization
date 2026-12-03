from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from aapconv.config import Settings
from aapconv.engine.convert import FileOutcome, build_context, convert_text
from aapconv.models import FileKind
from aapconv.rules.base import RuleContext, RuleOptions
from aapconv.rules.facts import facts_from_files
from aapconv.rules.order import get_rules
from aapconv.rules.routing import RoutingTable
from aapconv.yamlio import DataLoadError, load_data

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
SNAPSHOT = FIXTURES / "routing" / "snapshot.json"
SAMPLE = ROOT / "samples" / "legacy-repo"

os.environ["AAPCONV_ALLOW_FILE_REPOS"] = "1"


@pytest.fixture(scope="session")
def routing() -> RoutingTable:
    return RoutingTable.from_snapshot(SNAPSHOT)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(work_dir=tmp_path / "work", workers=2, routing={"snapshot": SNAPSHOT})


@dataclass
class Case:
    path: Path
    text: str
    kind: FileKind
    custom: frozenset[str]
    optional: frozenset[str]
    needed: frozenset[str]
    rel: str = "roles/demo/tasks/main.yml"  # repository path the file is converted as
    handlers: frozenset[str] = frozenset()  # roles that have handlers (C215-01)


def load_case(path: Path) -> Case:
    text = path.read_bytes().decode("utf-8")
    header = text.splitlines()[0]
    assert header.startswith("# aapconv-test:"), f"{path} needs an '# aapconv-test:' header"
    meta = dict(item.split("=", 1) for item in header.split(":", 1)[1].split())

    def items(key: str) -> frozenset[str]:
        return frozenset(x for x in meta.get(key, "").split(",") if x)

    return Case(
        path,
        text,
        FileKind(meta["kind"]),
        items("custom"),
        items("optional"),
        items("needed"),
        meta.get("path", "roles/demo/tasks/main.yml"),
        items("handlers"),
    )


def case_facts(case: Case):  # type: ignore[no-untyped-def]
    """Branch facts as if the fixture were the only file of the branch (plus header extras)."""
    try:
        data = load_data(case.text)
    except DataLoadError:
        data = None
    facts = facts_from_files([(case.rel, case.kind, data, case.text)])
    facts.roles_with_handlers = sorted(set(facts.roles_with_handlers) | case.handlers)
    return facts


def context(case: Case, routing: RoutingTable, path: str | None = None) -> RuleContext:
    options = RuleOptions(optional_rules=case.optional)
    return build_context(path or case.rel, case.kind, routing, options, case.custom, None, case_facts(case))


def run_rules(case: Case, routing: RoutingTable, rule_ids: list[str] | None, text: str | None = None) -> FileOutcome:
    ctx = context(case, routing)
    return convert_text(str(case.path.name), case.text if text is None else text, ctx, get_rules(rule_ids))


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_AUTHOR_DATE": "2024-01-02T03:04:05+00:00",
        "GIT_COMMITTER_DATE": "2024-01-02T03:04:05+00:00",
    }
    out = subprocess.run(
        ["git", "-c", "init.defaultBranch=master", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """A real git repository with the sample on 'master' and a changed copy on 'release/1.0'."""
    repo = tmp_path / "legacy-repo"
    shutil.copytree(SAMPLE, repo)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "legacy 2.9 content")
    git(repo, "checkout", "-q", "-b", "release/1.0")
    p = repo / "roles" / "webserver" / "handlers" / "main.yml"
    p.write_text(p.read_text() + "\n- name: reload httpd\n  service: name=httpd state=reloaded\n")
    git(repo, "commit", "-q", "-am", "add reload handler")
    git(repo, "checkout", "-q", "master")
    return repo
