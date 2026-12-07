"""Static checks behind wrappers: EE load checks and ansible-doc via a fake runner, template
readiness from an export, and the AAP client (GET only) via an httpx mock transport."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from aapconv.models import CheckStatus, FileKind
from aapconv.verify.aap import AapClient, AapError
from aapconv.verify.ee import load_checks
from aapconv.verify.modules import check_modules, collect_usage
from aapconv.verify.runner import CommandResult
from aapconv.verify.templates import TemplateInventory, from_aap, normalise_url, readiness


class FakeRunner:
    def __init__(self, answers: dict[str, CommandResult] | None = None) -> None:
        self.calls: list[tuple[list[str], bool]] = []
        self.answers = answers or {}

    def run(self, argv: Sequence[str], cwd: Path, timeout: int, network: bool = False) -> CommandResult:
        self.calls.append((list(argv), network))
        for prefix, result in self.answers.items():
            if " ".join(argv).startswith(prefix):
                return result
        return CommandResult(rc=0, stdout="[]" if argv[0] == "ansible-lint" else "", stderr="")


def test_load_checks_pass_and_never_target_real_hosts(tmp_path: Path) -> None:
    runner = FakeRunner()
    res = load_checks(tmp_path, ["site.yml"], runner, galaxy_install=False, lint_profile="production", timeout=10)
    assert res.status == CheckStatus.PASSED
    for argv, network in runner.calls:
        assert not network
        if argv[0] == "ansible-playbook":
            assert argv[1] in ("--syntax-check", "--list-tasks")  # never a real run or --check
            assert argv[argv.index("-i") + 1] == "localhost,"


def test_load_checks_report_failures(tmp_path: Path) -> None:
    lint = json.dumps(
        [
            {
                "check_name": "fqcn[action-core]",
                "location": {"path": "a.yml", "lines": {"begin": 3}},
                "description": "Use FQCN",
            }
        ]
    )
    runner = FakeRunner(
        {
            "ansible-playbook --syntax-check": CommandResult(4, "", "ERROR! no action detected"),
            "ansible-lint": CommandResult(2, lint, ""),
        }
    )
    res = load_checks(tmp_path, ["site.yml"], runner, galaxy_install=False, lint_profile="production", timeout=10)
    assert res.status == CheckStatus.FAILED
    assert any("syntax-check" in d for d in res.details) and any("fqcn" in d for d in res.details)


def test_check_modules_with_fake_ansible_doc(tmp_path: Path) -> None:
    text = (
        "- ansible.builtin.copy:\n    src: a\n    dest: b\n    bogus: 1\n"
        "- ansible.builtin.missing: {}\n"
        "- ansible.builtin.command: /bin/true\n"
        "- cmdb_update: ci=x\n"
        '- ansible.builtin.debug:\n    msg: "{{ x | to_nice_json | nosuch }}"\n'
    )
    docs = {
        "ansible.builtin.copy": {"doc": {"options": {"src": {}, "dest": {"aliases": ["path"]}}}},
        "ansible.builtin.command": {"doc": {"options": {"free_form": {}}}},
        "ansible.builtin.debug": {"doc": {"options": {"msg": {}}}},
    }
    runner = FakeRunner(
        {
            "ansible-doc -t module": CommandResult(0, json.dumps(docs), ""),
            "ansible-doc -t filter": CommandResult(0, json.dumps({"ansible.builtin.to_nice_json": {}}), ""),
        }
    )
    usage = collect_usage([("t.yml", text, FileKind.TASKS)])
    res = check_modules(usage, runner, tmp_path, {"cmdb_update"}, 10)
    assert res.status == CheckStatus.FAILED
    joined = "\n".join(res.details)
    assert "'ansible.builtin.copy' has no option 'bogus'" in joined
    assert "module 'ansible.builtin.missing' does not resolve" in joined
    assert "filter 'nosuch'" in joined and "to_nice_json" not in joined
    assert "cmdb_update" not in joined and "command" not in joined


def _inventory() -> TemplateInventory:
    return TemplateInventory(
        job_templates=[
            {"id": 7, "name": "Deploy web", "project": 3, "playbook": "site.yml", "scm_branch": ""},
            {"id": 8, "name": "Gone", "project": 3, "playbook": "old.yml", "scm_branch": ""},
            {"id": 9, "name": "Other repo", "project": 4, "playbook": "site.yml"},
        ],
        projects={
            "3": {
                "id": 3,
                "name": "legacy",
                "scm_url": "ssh://git@bitbucket.bank:7999/scm/ops/legacy.git",
                "scm_branch": "master",
                "allow_override": True,
            },
            "4": {"id": 4, "name": "x", "scm_url": "https://bitbucket.bank/ops/x.git", "scm_branch": "master"},
        },
        ee_names={"ee-216"},
    )


def test_template_readiness() -> None:
    rows, check = readiness(
        _inventory(),
        "legacy",
        "https://bitbucket.bank/scm/ops/legacy",
        "master",
        "aap216/master",
        ["site.yml"],
        "ee-216",
    )
    assert {r.template_id: r.ready for r in rows} == {"7": True, "8": False}
    assert check.status == CheckStatus.FAILED
    assert normalise_url("git@bitbucket.bank:ops/legacy.git") == "bitbucket.bank/ops/legacy"


def test_aap_client_is_get_only() -> None:
    assert not any(hasattr(AapClient, m) for m in ("post", "put", "patch", "delete", "request"))
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v2/job_templates/":
            page = int(request.url.params["page"])
            return httpx.Response(
                200,
                json={
                    "results": [{"id": page, "project": 3, "playbook": "site.yml"}],
                    "next": "more" if page == 1 else None,
                },
            )
        if path == "/api/v2/projects/":
            return httpx.Response(200, json={"results": [{"id": 3, "name": "legacy"}], "next": None})
        return httpx.Response(200, json={"results": [{"name": "ee-216"}]})

    client = AapClient("https://aap.example", "s3cret", transport=httpx.MockTransport(handler))
    inv = from_aap(client, "ee-216")
    assert len(inv.job_templates) == 2 and inv.ee_names == {"ee-216"}
    assert {r.method for r in seen} == {"GET"}
    assert all(r.headers["Authorization"] == "Bearer s3cret" for r in seen)


def test_aap_errors_do_not_leak_token() -> None:
    client = AapClient("https://aap.example", "s3cret", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(AapError) as exc:
        client.get("/api/v2/ping/")
    assert "s3cret" not in str(exc.value)


def test_static_env_keeps_installed_collections_and_sets_no_vault_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty ANSIBLE_VAULT_PASSWORD_FILE makes ansible run the working directory as a vault script
    (every syntax-check fails); the private HOME must not hide the server's installed collections."""
    import os

    from aapconv.verify.runner import static_env

    monkeypatch.setenv("ANSIBLE_COLLECTIONS_PATH", "/opt/collections")
    monkeypatch.setenv("ANSIBLE_VAULT_PASSWORD_FILE", "/secret/vault-pass")
    env = static_env(tmp_path / "tree", tmp_path / "home")
    assert "ANSIBLE_VAULT_PASSWORD_FILE" not in env
    paths = env["ANSIBLE_COLLECTIONS_PATH"].split(os.pathsep)
    assert paths[0] == str(tmp_path / "tree" / "collections")
    assert "/opt/collections" in paths
    assert str(Path.home() / ".ansible" / "collections") in paths
    assert env["HOME"] == str(tmp_path / "home")


def test_lint_skips_installed_collections(tmp_path: Path) -> None:
    runner = FakeRunner()
    load_checks(tmp_path, ["site.yml"], runner, galaxy_install=False, lint_profile="production", timeout=10)
    (lint,) = [argv for argv, _ in runner.calls if argv[0] == "ansible-lint"]
    assert lint[lint.index("--exclude") + 1] == "collections/ansible_collections"
