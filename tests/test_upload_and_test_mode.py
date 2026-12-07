"""Uploads of individual files and folders, and test mode (checking content that is already converted)."""

from __future__ import annotations

import importlib
import io
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from aapconv.config import Settings
from aapconv.engine.pipeline import NOT_YET, run_directory
from aapconv.models import FileStatus, Tier
from aapconv.rules.routing import RoutingTable
from aapconv.web.jobs import safe_relpath

from conftest import SAMPLE

SAMPLE_FILES = sorted(p for p in SAMPLE.rglob("*") if p.is_file())


# ---------------------------------------------------------------- engine: test mode
def test_test_mode_reports_unconverted_content(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    res = run_directory(SAMPLE, tmp_path / "out", "legacy", settings, routing, test_only=True)
    assert res.patch == "" and res.converted == {}, "test mode never changes anything"
    assert res.conversion.rule_counts == {} and not any(f.changes for f in res.conversion.files)
    pending = [f for r in res.conversion.files for f in r.findings if f.message.startswith(NOT_YET)]
    assert pending and all(f.tier == Tier.T2 for f in pending)
    site = next(r for r in res.conversion.files if r.path == "site.yml")
    assert site.status == FileStatus.REVIEW and any(f.rule_id == "R2" for f in site.findings)
    assert res.certificate.result.value == "REVIEW"
    assert next(c for c in res.certificate.checks if c.name == "equivalence").status.value == "failed"


def test_test_mode_passes_converted_content(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    run_directory(SAMPLE, tmp_path / "conv", "legacy", settings, routing)
    converted = tmp_path / "conv" / "converted"
    res = run_directory(converted, tmp_path / "test", "legacy", settings, routing, test_only=True)
    pending = [f for r in res.conversion.files for f in r.findings if f.message.startswith(NOT_YET)]
    assert pending == [], [f"{f.file}:{f.line} {f.message}" for f in pending]
    assert next(c for c in res.certificate.checks if c.name == "equivalence").status.value == "passed"


@pytest.mark.parametrize("bad", ["", "/etc/passwd", "../x.yml", "a/../../x.yml", "C:/x.yml", "C:\\x.yml", ".."])
def test_safe_relpath_rejects_unsafe_paths(bad: str) -> None:
    with pytest.raises(ValueError):
        safe_relpath(bad)


def test_safe_relpath_normalises() -> None:
    assert safe_relpath("repo\\roles\\web\\tasks\\main.yml") == "repo/roles/web/tasks/main.yml"
    assert safe_relpath("./a//b/../c.yml") == "a/c.yml"


# ---------------------------------------------------------------- web API
@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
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


def _wait(client: Any, jid: str) -> dict[str, Any]:
    for _ in range(600):
        job: dict[str, Any] = client.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def _folder_upload(prefix: str = "legacy-repo/") -> tuple[list[tuple[str, tuple[str, bytes]]], dict[str, list[str]]]:
    files = [("files", (p.name, p.read_bytes())) for p in SAMPLE_FILES]
    return files, {"paths": [prefix + p.relative_to(SAMPLE).as_posix() for p in SAMPLE_FILES]}


def test_upload_folder_of_files(client: Any) -> None:
    files, data = _folder_upload()
    r = client.post("/api/jobs/upload", files=files, data={**data, "mode": "convert", "lob": "Cards"})
    assert r.status_code == 200, r.text
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed", client.get(f"/api/jobs/{job['id']}/log").json()
    assert job["name"] == "legacy-repo", "the folder name becomes the repository name"
    assert job["source"]["files"] == len(SAMPLE_FILES) and job["source"]["lob"] == "Cards"
    rows = client.get(f"/api/jobs/{job['id']}/files").json()
    paths = {f["path"] for f in rows}
    assert "site.yml" in paths and any(p.startswith("roles/") for p in paths), "the top folder is the root"
    assert any(f["status"] == "converted" for f in rows)
    assert client.get(f"/api/jobs/{job['id']}/artifacts/converted-repo.zip").status_code == 200


def test_upload_single_file(client: Any) -> None:
    text = b"- hosts: all\n  tasks:\n    - name: install\n      yum: name=httpd state=present\n"
    r = client.post("/api/jobs/upload", files=[("files", ("web.yml", text))], data={"mode": "convert"})
    assert r.status_code == 200, r.text
    job = _wait(client, r.json()["id"])
    assert job["status"] == "completed" and job["name"] == "web"
    row = next(f for f in client.get(f"/api/jobs/{job['id']}/files").json() if f["path"] == "web.yml")
    assert row["status"] == "converted" and {c["rule"] for c in row["changes"]} >= {"R1"}
    # the old field name still takes a single non-zip file
    r = client.post("/api/jobs/upload", files={"file": ("one.yml", text)}, data={"name": "My repo!"})
    assert r.status_code == 200 and r.json()["name"] == "My-repo"


@pytest.mark.parametrize(
    ("files", "data", "status"),
    [
        ([("files", ("a.yml", b"a: 1\n"))], {"paths": ["../a.yml"]}, 400),
        ([("files", ("a.yml", b"a: 1\n"))], {"paths": ["/etc/a.yml"]}, 400),
        ([("files", ("a.yml", b"a: 1\n")), ("files", ("b.yml", b"b: 1\n"))], {"paths": ["x.yml", "x.yml"]}, 400),
        ([("files", ("a.yml", b"a: 1\n")), ("files", ("b.yml", b"b: 1\n"))], {"paths": ["x.yml"]}, 400),
        ([("files", ("a.yml", b"a: 1\n")), ("files", ("r.zip", b"PK"))], {}, 400),
        ([("files", ("a.yml", b"a: 1\n"))], {"mode": "deploy"}, 400),
        ([], {"mode": "convert"}, 400),
    ],
)
def test_upload_rejects_bad_input(client: Any, files: list[Any], data: dict[str, Any], status: int) -> None:
    r = client.post("/api/jobs/upload", files=files or None, data=data)
    assert r.status_code == status, r.text


def test_test_mode_job(client: Any) -> None:
    # 1. convert the sample, 2. test the converted repository, 3. test the unconverted original
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in SAMPLE_FILES:
            zf.write(p, f"legacy-repo/{p.relative_to(SAMPLE).as_posix()}")
    conv = _wait(
        client, client.post("/api/jobs/upload", files={"file": ("legacy-repo.zip", buf.getvalue())}).json()["id"]
    )
    assert conv["status"] == "completed"
    converted = client.get(f"/api/jobs/{conv['id']}/artifacts/converted-repo.zip").content

    ok = client.post(
        "/api/jobs/upload", files={"file": ("legacy-repo.zip", converted)}, data={"mode": "test", "lob": "Cards"}
    )
    assert ok.status_code == 200, ok.text
    ok_job = _wait(client, ok.json()["id"])
    assert ok_job["status"] == "completed" and ok_job["mode"] == "test"
    assert ok_job["summary"]["pending_files"] == 0 and ok_job["summary"]["pending_changes"] == 0
    assert ok_job["summary"]["auto_changes"] == 0
    assert client.get(f"/api/jobs/{ok_job['id']}/artifacts/converted-repo.zip").status_code == 404

    files, data = _folder_upload()
    bad_job = _wait(client, client.post("/api/jobs/upload", files=files, data={**data, "mode": "test"}).json()["id"])
    s = bad_job["summary"]
    assert bad_job["status"] == "completed" and s["pending_files"] > 0 and s["result"] == "REVIEW"
    rows = client.get(f"/api/jobs/{bad_job['id']}/files").json()
    assert not any(r["changes"] for r in rows), "test mode changes nothing"
    assert any(f["message"].startswith(NOT_YET) for r in rows for f in r["findings"])

    # test runs never replace the conversion on the Conversions page, but stay reachable by job id
    latest = client.get("/api/files", params={"size": 200}).json()
    assert {r["job"] for r in latest["rows"]} == {conv["id"]}
    assert client.get("/api/files", params={"job": bad_job["id"]}).json()["total"] == len(rows)
    assert client.get("/test").status_code == 200


# ---------------------------------------------------------------- CLI: aapconv test
def test_cli_test_command(tmp_path: Path) -> None:
    import json

    from typer.testing import CliRunner

    from aapconv.cli import app

    from conftest import SNAPSHOT

    cfg = tmp_path / "c.yml"
    cfg.write_text(f"work_dir: {json.dumps(str(tmp_path / 'w'))}\nrouting:\n  snapshot: {json.dumps(str(SNAPSHOT))}\n")
    bad = CliRunner().invoke(app, ["test", str(SAMPLE), "--out", str(tmp_path / "t1"), "--config", str(cfg)])
    assert bad.exit_code == 1 and "NEEDS WORK" in bad.output and NOT_YET in bad.output
    assert (tmp_path / "t1" / "report.html").is_file() and not (tmp_path / "t1" / "converted").exists()
    conv = CliRunner().invoke(app, ["dir", str(SAMPLE), "--out", str(tmp_path / "c"), "--config", str(cfg)])
    assert conv.exit_code == 0, conv.output
    ok = CliRunner().invoke(
        app, ["test", str(tmp_path / "c" / "converted"), "--out", str(tmp_path / "t2"), "--config", str(cfg)]
    )
    assert "0 file(s) not yet converted" in ok.output, ok.output
