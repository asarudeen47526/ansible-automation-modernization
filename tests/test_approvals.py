"""Approved fixes for T2/T3 findings: deterministic suggestions, exact application, re-verification, and
the record of who approved what. Nothing is applied without an approval, and nothing beyond it."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from aapconv.config import Settings
from aapconv.engine.approvals import apply_approvals, block_range
from aapconv.engine.branch import APPROVED
from aapconv.engine.pipeline import run_directory
from aapconv.engine.suggest import suggestions
from aapconv.models import Approval, FileStatus, Tier, Verdict
from aapconv.rules.routing import RoutingTable

DOCKER = """---
- name: Docker hosts
  hosts: dockerhosts
  tasks:
    - name: Legacy container definition
      docker: name=app image=registry.example.local/app:{{ app_version }} state=started ports=80:80

    - name: Start docker
      service: name=docker state=started
"""
DB = """- name: Run schema migration script
  ansible.builtin.shell: /opt/app/bin/migrate.sh --env prod
  args:
    chdir: /opt/app
  when: "{{ run_migrations | default(false) }}"
"""


def _approve(path: str, s, who: str = "Jane Reviewer", replacement: str | None = None) -> Approval:  # type: ignore[no-untyped-def]
    return Approval(
        id=f"fix-{s.id}",
        repo="demo",
        branch="(directory)",
        path=path,
        rule_id=s.rule_id,
        finding="f",
        line=s.line,
        original=s.original,
        replacement=s.replacement if replacement is None else replacement,
        suggestion=s.id,
        title=s.title,
        approved_by=who,
        approved_at=1_765_000_000,
    )


def _repo(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    (src / "roles" / "db" / "tasks").mkdir(parents=True)
    (src / "site.yml").write_text(DOCKER, encoding="utf-8")
    (src / "roles" / "db" / "tasks" / "main.yml").write_text(DB, encoding="utf-8")
    return src


def _finding(res, path: str, rule: str):  # type: ignore[no-untyped-def]
    r = next(f for f in res.conversion.files if f.path == path)
    return r, next(f for f in r.findings if f.rule_id == rule and f.tier in (Tier.T2, Tier.T3))


def test_suggestions_are_deterministic_and_explained() -> None:
    s = suggestions("C214-01", DB, 5, "'when' has a template block")
    assert [x.title for x in s] == ["Bare expression with | bool", "Bare expression", "Edit by hand"]
    assert s[0].replacement == "  when: run_migrations | default(false) | bool\n"
    assert s[1].replacement == "  when: run_migrations | default(false)\n"
    assert "'false' counts as false" in s[1].explanation
    assert s == suggestions("C214-01", DB, 5, "'when' has a template block")  # same input, same output
    d = suggestions("R6", DOCKER, 6, "Module 'docker' is not in the ansible-core routing table")
    assert d[0].title == "Use community.docker.docker_container"
    assert d[0].replacement.splitlines() == [
        "      community.docker.docker_container:",
        "        name: app",
        "        image: registry.example.local/app:{{ app_version }}",
        "        state: started",
        "        published_ports:",
        '          - "80:80"',  # quoted: YAML 1.1 would read 80:80 as a base-60 number
    ]
    assert d[-1].kind == "edit" and d[-1].original.startswith("    - name: Legacy container definition")


def test_unknown_docker_argument_gets_only_a_hand_edit() -> None:
    text = DOCKER.replace("ports=80:80", "ports=80:80 cap_add=NET_ADMIN")
    assert [x.kind for x in suggestions("R6", text, 6, "Module 'docker' ...")] == ["edit"]


def test_block_range_is_the_task() -> None:
    assert block_range(DOCKER, 6) == (5, 6)
    assert block_range(DB, 5) == (1, 5)


def test_apply_is_exact_and_refuses_stale_or_invalid(tmp_path: Path) -> None:
    s = suggestions("C214-01", DB, 5, "x")[0]
    new, applied, skipped = apply_approvals("t.yml", DB, [_approve("t.yml", s)])
    assert [ln for ln in new.splitlines() if "when" in ln] == ["  when: run_migrations | default(false) | bool"]
    assert len(applied) == 1 and not skipped
    changed = DB.replace("default(false)", "default(true)")
    same, applied, skipped = apply_approvals("t.yml", changed, [_approve("t.yml", s)])
    assert same == changed and not applied and "has changed since it was approved" in skipped[0].reason
    bad = _approve("t.yml", s, replacement="  when: [unclosed\n")
    same, applied, skipped = apply_approvals("t.yml", DB, [bad])
    assert same == DB and not applied and "not valid YAML" in skipped[0].reason


def test_approved_fixes_convert_and_certify(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    src = _repo(tmp_path)
    first = run_directory(src, tmp_path / "one", "demo", settings, routing)
    site, docker = _finding(first, "site.yml", "R6")
    role, cond = _finding(first, "roles/db/tasks/main.yml", "C214-01")
    assert site.status == role.status == FileStatus.REVIEW

    text_site = first.converted["site.yml"]  # what the reviewer sees: rule changes already applied
    text_role = (src / "roles/db/tasks/main.yml").read_text(encoding="utf-8")
    fix_docker = suggestions("R6", text_site, docker.line, docker.message)[0]
    fix_cond = suggestions("C214-01", text_role, cond.line, cond.message)[0]
    approvals = [_approve("site.yml", fix_docker), _approve("roles/db/tasks/main.yml", fix_cond)]

    second = run_directory(src, tmp_path / "two", "demo", settings, routing, approvals=approvals)
    files = {f.path: f for f in second.conversion.files}
    for path in ("site.yml", "roles/db/tasks/main.yml"):
        assert files[path].status == FileStatus.CONVERTED, files[path].findings
        assert not any(f.tier in (Tier.T2, Tier.T3) for f in files[path].findings)
        assert any(c.rule_id == APPROVED for c in files[path].changes)
    out = (tmp_path / "two" / "converted" / "site.yml").read_text(encoding="utf-8")
    assert "community.docker.docker_container:" in out and "ansible.builtin.service" in out  # T1 still applied
    ver = {v.path: v for v in second.verification.files}
    assert ver["site.yml"].verdict == Verdict.CERTIFIED and ver["site.yml"].approved  # approved data change listed
    assert ver["roles/db/tasks/main.yml"].verdict == Verdict.CERTIFIED
    cert = second.certificate
    assert len(cert.approved_fixes) == 2 and all("approved by Jane Reviewer" in x for x in cert.approved_fixes)
    assert any("approved fixes" in x for x in cert.owner_test_items)
    assert second.conversion.rule_counts.get(APPROVED) == 2
    assert {a.id for a in second.conversion.approved} == {a.id for a in approvals}


def test_test_mode_never_applies_approvals(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    src = _repo(tmp_path)
    s = suggestions("C214-01", DB, 5, "x")[0]
    res = run_directory(
        src,
        tmp_path / "t",
        "demo",
        settings,
        routing,
        test_only=True,
        approvals=[_approve("roles/db/tasks/main.yml", s)],
    )
    assert res.conversion.approved == [] and res.converted == {}


def test_stale_approval_is_reported_not_applied(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    src = _repo(tmp_path)
    s = suggestions("C214-01", DB, 5, "x")[0]
    (src / "roles/db/tasks/main.yml").write_text(DB.replace("default(false)", "default(true)"), encoding="utf-8")
    res = run_directory(
        src, tmp_path / "s", "demo", settings, routing, approvals=[_approve("roles/db/tasks/main.yml", s)]
    )
    r = next(f for f in res.conversion.files if f.path == "roles/db/tasks/main.yml")
    assert r.status == FileStatus.REVIEW and res.conversion.approved == []
    assert any(f.rule_id == APPROVED and "was not applied" in f.message for f in r.findings)


def test_crlf_file_with_lf_approval_keeps_crlf() -> None:
    crlf = DB.replace("\n", "\r\n")
    s = suggestions("C214-01", DB, 5, "x")[0]  # made from LF text, as a browser sends it
    new, applied, skipped = apply_approvals("t.yml", crlf, [_approve("t.yml", s)])
    assert applied and not skipped
    assert new.endswith("  when: run_migrations | default(false) | bool\r\n") and "\n" not in new.replace("\r\n", "")


# ---------------------------------------------------------------- web: approve, apply, re-verify
@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from conftest import SNAPSHOT

    cfg = tmp_path / "aapconv.yml"
    cfg.write_text(f"work_dir: '{(tmp_path / 'work').as_posix()}'\nrouting:\n  snapshot: '{SNAPSHOT.as_posix()}'\n")
    monkeypatch.setenv("AAPCONV_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AAPCONV_CONFIG", str(cfg))
    import aapconv.web.server as server

    server = importlib.reload(server)
    return TestClient(server.app)


def _web_job(client, mode: str = "convert"):  # type: ignore[no-untyped-def]
    from test_upload_and_test_mode import _wait

    files = [("files", ("site.yml", DOCKER.encode())), ("files", ("main.yml", DB.encode()))]
    data = {"paths": ["demo/site.yml", "demo/roles/db/tasks/main.yml"], "mode": mode}
    r = client.post("/api/jobs/upload", files=files, data=data)
    assert r.status_code == 200, r.text
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed", client.get(f"/api/jobs/{job['id']}/log").json()
    return job


def _fix(client, job, path: str, rule: str, pick: int = 0, **over):  # type: ignore[no-untyped-def]
    d = client.get("/api/files/detail", params={"id": f"{job['id']}:{path}"}).json()
    f = next(x for x in d["file"]["findings"] if x["rule"] == rule and x["suggestions"])
    s = f["suggestions"][pick]
    body = {
        "job": job["id"], "path": path, "rule_id": rule, "finding": f["message"], "line": s["line"],
        "original": s["original"], "replacement": s["replacement"], "suggestion": s["id"], "title": s["title"],
        "approved_by": "Jane Reviewer", **over,
    }  # fmt: skip
    return client.post("/api/approvals", json=body), s


def test_web_approve_and_apply(web) -> None:  # type: ignore[no-untyped-def]
    from test_upload_and_test_mode import _wait

    client = web
    job = _web_job(client, mode="test")  # works from a test run too: the fixed version is a new conversion
    r, _ = _fix(client, job, "site.yml", "R6")
    assert r.status_code == 200, r.text
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01")
    assert r.status_code == 200, r.text
    listed = client.get("/api/approvals", params={"job": job["id"]}).json()
    assert {a["path"] for a in listed} == {"site.yml", "roles/db/tasks/main.yml"}
    assert all(a["approved_by"] == "Jane Reviewer" and a["repo"] == "demo" for a in listed)

    r = client.post(f"/api/jobs/{job['id']}/apply-approvals")
    assert r.status_code == 200, r.text
    new = _wait(client, r.json()["id"])
    assert new["status"] == "completed" and new["mode"] == "convert"
    assert new["source"]["approvals_from"] == job["id"]
    s = new["summary"]
    assert len(s["approved_fixes"]) == 2 and s["status_counts"]["review"] == 0
    assert s["certified"] == s["ansible_files"]  # still exact: rules + approved fixes, nothing else
    rows = {f["path"]: f for f in client.get(f"/api/jobs/{new['id']}/files").json()}
    assert rows["site.yml"]["status"] == "converted"
    assert any(c["rule"] == "APPROVED" for c in rows["site.yml"]["changes"])
    cert = client.get(f"/api/jobs/{new['id']}/artifacts/report.html").text
    assert "Approved fixes (2)" in cert and "approved by Jane Reviewer" in cert


def test_web_approval_is_validated(web) -> None:  # type: ignore[no-untyped-def]
    client = web
    job = _web_job(client)
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01", approved_by="  ")
    assert r.status_code == 400 and "who approves" in r.json()["detail"]
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01", pick=2)  # hand edit left as it was
    assert r.status_code == 400 and "does not change anything" in r.json()["detail"]
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01", original="  when: something else\n")
    assert r.status_code == 400 and "has changed" in r.json()["detail"]
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01", replacement="  when: [broken\n")
    assert r.status_code == 400 and "not valid YAML" in r.json()["detail"]
    assert client.post(f"/api/jobs/{job['id']}/apply-approvals").status_code == 400  # nothing approved yet
    r, _ = _fix(client, job, "roles/db/tasks/main.yml", "C214-01")
    aid = r.json()["id"]
    assert client.delete(f"/api/approvals/{aid}").status_code == 200
    assert client.get("/api/approvals", params={"job": job["id"]}).json() == []


def test_docker_suggestion_when_the_finding_points_at_the_task_name() -> None:
    text = (
        "- hosts: all\n  tasks:\n    - name: Legacy docker container\n"
        "      docker: name=app image=r/app:1.0 state=started\n"
    )
    out = suggestions("R6", text, 3, "module 'docker' was removed")
    rb = [s for s in out if s.kind == "suggested"]
    assert len(rb) == 1 and rb[0].line == 4
    assert rb[0].original == "      docker: name=app image=r/app:1.0 state=started\n"
    assert rb[0].replacement.startswith("      community.docker.docker_container:\n")


def test_suggestions_follow_lines_shifted_by_the_rule_changes() -> None:
    from aapconv.engine.suggest import map_line, suggestions_for

    source = (
        "- hosts: all\n  tasks:\n    - name: inc\n      include: x.yml\n      static: no\n\n"
        "    - name: Legacy\n      docker: name=app image=r/app:1.0\n"
    )
    current = (
        "- hosts: all\n  tasks:\n    - name: inc\n      ansible.builtin.include_tasks: x.yml\n\n"
        "    - name: Legacy\n      docker: name=app image=r/app:1.0\n"
    )
    assert map_line(source, current, 8) == 7
    out = suggestions_for("R6", source, current, 8, "module 'docker' was removed")
    rb, edit = out[0], out[-1]
    assert rb.kind == "suggested" and rb.line == 7 and rb.original == "      docker: name=app image=r/app:1.0\n"
    assert edit.kind == "edit" and edit.original.startswith("    - name: Legacy\n")
    # the approval is checked against the text the reviewer saw
    a = Approval(id="a", repo="r", branch="b", path="p.yml", rule_id="R6", finding="", line=rb.line,
                 original=rb.original, replacement=rb.replacement, approved_by="x", approved_at=0)  # fmt: skip
    _t, applied, skipped = apply_approvals("p.yml", current, [a])
    assert applied and not skipped
