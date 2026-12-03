"""CLI (typer) and web API smoke tests."""

from __future__ import annotations

import importlib
import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aapconv.cli import app

from conftest import SAMPLE, SNAPSHOT, git


@pytest.fixture
def config(tmp_path: Path) -> Path:
    p = tmp_path / "aapconv.yml"
    p.write_text(
        f"work_dir: {json.dumps(str(tmp_path / 'work'))}\nrouting:\n  snapshot: {json.dumps(str(SNAPSHOT))}\n",
        encoding="utf-8",
    )
    return p


def test_cli_rules_lists_every_rule() -> None:
    out = CliRunner().invoke(app, ["rules"])
    assert out.exit_code == 0
    for rid in ("R1", "R2", "R5", "R7", "F1"):
        assert rid in out.output


def test_cli_dir(tmp_path: Path, config: Path) -> None:
    out_dir = tmp_path / "out"
    res = CliRunner().invoke(app, ["dir", str(SAMPLE), "--out", str(out_dir), "--config", str(config)])
    assert res.exit_code == 0, res.output
    for name in ("certificate.json", "certificate.html", "ledger.csv", "migration.patch"):
        assert (out_dir / name).is_file()
    assert (out_dir / "converted" / "site.yml").is_file()


def test_cli_run_repo_path(sample_repo: Path, config: Path, tmp_path: Path) -> None:
    before = git(sample_repo, "rev-parse", "master")
    res = CliRunner().invoke(
        app, ["run", "--repo-path", str(sample_repo), "--branch", "master", "--config", str(config)]
    )
    assert res.exit_code == 0, res.output
    assert git(sample_repo, "rev-parse", "master") == before
    assert git(sample_repo, "rev-parse", "--verify", "aap216/master")
    assert (tmp_path / "work" / "metrics.json").is_file()


def test_cli_missing_routing_exits_3(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yml"
    cfg.write_text(
        f"work_dir: {json.dumps(str(tmp_path / 'w'))}\nrouting:\n  snapshot: "
        f"{json.dumps(str(tmp_path / 'none.json'))}\n",
        encoding="utf-8",
    )
    res = CliRunner().invoke(app, ["routing", "resolve", "yum", "--config", str(cfg)])
    assert res.exit_code == 3


def test_web_upload_job(tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("AAPCONV_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AAPCONV_CONFIG", str(config))
    import aapconv.web.server as server

    server = importlib.reload(server)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in SAMPLE.rglob("*"):
            if p.is_file():
                zf.write(p, f"legacy-repo/{p.relative_to(SAMPLE).as_posix()}")
    client = TestClient(server.app)
    assert client.get("/api/health").status_code == 200
    r = client.post(
        "/api/jobs/upload",
        files={"file": ("legacy-repo.zip", buf.getvalue(), "application/zip")},
        data={"mode": "convert"},
    )
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    for _ in range(300):
        job = client.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.1)
    assert job["status"] == "completed", client.get(f"/api/jobs/{jid}/log").json()
    files = client.get(f"/api/jobs/{jid}/files").json()
    assert any(f["status"] == "converted" for f in files)
    assert client.get(f"/api/jobs/{jid}/artifacts/migration.patch").status_code == 200
    assert client.get(f"/api/jobs/{jid}/artifacts/../../etc/passwd").status_code == 404

    # side-by-side view: the whole file as one hunk; download of one converted file
    conv = next(f for f in files if f["status"] == "converted")
    assert conv["full_diff"].count("\n@@ ") == 1 and conv["full_diff"].count("@@") == 2
    got = client.get(f"/api/jobs/{jid}/converted/{conv['path']}")
    assert got.status_code == 200 and "attachment" in got.headers["content-disposition"]
    body = conv["full_diff"].split("\n@@", 1)[1].split("\n", 1)[1].splitlines(True)
    assert "".join(line[1:] for line in body if line[:1] in (" ", "+")) == got.content.decode()
    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{jid}/artifacts/converted-repo.zip").content)) as z:
        assert z.read(conv["path"]) == got.content
    assert client.get(f"/api/jobs/{jid}/converted/../../etc/passwd").status_code == 404
    assert client.get(f"/api/jobs/{jid}/converted/no/such/file.yml").status_code == 404
