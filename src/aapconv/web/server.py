"""FastAPI web application (ZIP upload or Bitbucket/GitHub URL + branch -> converted, certified repository)."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from .. import TARGET, __version__
from ..config import load_settings
from ..rules.routing import RoutingTable
from ..verify.runner import LocalRunner
from . import scm
from .jobs import JobConfig, JobManager, zip_fetcher

DATA = Path(os.environ.get("AAPCONV_DATA_DIR", Path.home() / ".aapconv"))
CONFIG = os.environ.get("AAPCONV_CONFIG")
MAX_UPLOAD_MB = int(os.environ.get("AAPCONV_MAX_UPLOAD_MB", "500"))
STATIC = Path(__file__).parent / "static"
ARTIFACTS = {
    "converted-repo.zip": "application/zip",
    "report.html": "text/html",
    "certificate.json": "application/json",
    "results.json": "application/json",
    "findings.csv": "text/csv",
    "migration.patch": "text/x-diff",
}
PROFILES = ("min", "basic", "moderate", "safety", "shared", "production")
DEFAULT_SETTINGS = {"validation_level": "production", "auto_remediation": False, "syntax_validation": True}
TOOLS = ("ansible-playbook", "ansible-doc", "ansible-lint")

app = FastAPI(title="aapconv", version=__version__)
manager = JobManager(DATA / "jobs", int(os.environ.get("AAPCONV_PARALLEL_JOBS", "2")))
store = scm.ConnectorStore(DATA)
_settings_lock = threading.Lock()
_cache: dict[str, Any] = {}


def _routing() -> RoutingTable:
    if "routing" not in _cache:
        settings = load_settings(Path(CONFIG) if CONFIG else None)
        r = settings.routing
        if r.snapshot:
            _cache["routing"] = RoutingTable.from_snapshot(r.snapshot)
        elif r.ansible_core_path:
            _cache["routing"] = RoutingTable.from_ansible_core(r.ansible_core_path, r.collections_paths)
        else:
            _cache["routing"] = RoutingTable.discover(r.collections_paths)
    table: RoutingTable = _cache["routing"]
    return table


def tools_ready() -> bool:
    if "tools" not in _cache:
        _cache["tools"] = all(shutil.which(t) for t in TOOLS)
    return bool(_cache["tools"])


def engine_ready() -> bool:
    try:
        _routing()
        return True
    except (FileNotFoundError, ValueError):
        return False


def load_ui_settings() -> dict[str, Any]:
    f = DATA / "settings.json"
    s = dict(DEFAULT_SETTINGS)
    if f.exists():
        s.update(json.loads(f.read_text()))
    return s


def job_config(mode: str) -> JobConfig:
    try:
        routing = _routing()
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(503, f"Conversion engine not ready: {exc}") from exc
    ui = load_ui_settings()
    settings = load_settings(Path(CONFIG) if CONFIG else None).model_copy(deep=True)
    if ui["auto_remediation"] and "R4" not in settings.optional_rules:
        settings.optional_rules.append("R4")
    settings.ee.lint_profile = ui["validation_level"]
    settings.ee.galaxy_install = False
    runner = LocalRunner() if ui["syntax_validation"] and tools_ready() else None
    return JobConfig(settings=settings, routing=routing, runner=runner, mode=mode)


class SettingsIn(BaseModel):
    validation_level: str
    auto_remediation: bool
    syntax_validation: bool


class ConnectorIn(BaseModel):
    name: str = ""
    type: str
    base_url: str = ""
    username: str = ""
    token: str = ""
    verify_tls: bool = True
    ca_bundle: str = ""


class RepoIn(BaseModel):
    connector_id: str
    repo_url: str


class ScmJobIn(RepoIn):
    branch: str
    mode: str = "convert"


def _scm(fn: Any, *a: Any) -> Any:
    try:
        return fn(*a)
    except scm.SCMError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"version": __version__, "target": TARGET, "engine_ready": engine_ready(), "load_checks": tools_ready()}


@app.get("/api/rules")
def list_rules() -> dict[str, Any]:
    """Every rule in run order, the rules.yml catalogue it implements, and tested examples."""
    from ..rules.catalogue import PLATFORM, load_catalogue
    from ..rules.examples import load_examples
    from ..rules.order import ORDER

    examples = load_examples()
    rules = [
        {
            "position": i,
            "id": cls.id,
            "title": cls.title,
            "tier": cls.tier.value,
            "source": cls.source,
            "file_kinds": sorted(k.value for k in cls.applies_to),
            "covers": list(cls.covers),
            "optional": cls.optional,
            "examples": examples.get(cls.id, []),
        }
        for i, cls in enumerate(ORDER, 1)
    ]
    return {
        "rules": rules,
        "catalogue": [e.model_dump() for e in load_catalogue().rules],
        "platform": PLATFORM,
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return {
        **load_ui_settings(),
        "target": TARGET,
        "version": __version__,
        "engine_ready": engine_ready(),
        "scm_types": {
            k: {
                "label": v["label"],
                "scm": v["scm"],
                "scm_label": scm.SCM_LABEL[v["scm"]],
                "base": v["base"],
                "default_user": v["user"],
            }
            for k, v in scm.SCM_TYPES.items()
        },
    }


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict[str, Any]:
    if body.validation_level not in PROFILES:
        raise HTTPException(400, "Unknown validation level.")
    with _settings_lock:
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "settings.json").write_text(json.dumps(body.model_dump(), indent=2))
    return get_settings()


@app.get("/api/connectors")
def list_connectors() -> list[dict[str, Any]]:
    return [c.public() for c in store.list()]


@app.post("/api/connectors")
def create_connector(body: ConnectorIn) -> dict[str, Any]:
    if not body.token:
        raise HTTPException(400, "Access token is required.")
    result: dict[str, Any] = _scm(store.upsert, body.model_dump()).public()
    return result


@app.put("/api/connectors/{cid}")
def update_connector(cid: str, body: ConnectorIn) -> dict[str, Any]:
    result: dict[str, Any] = _scm(store.upsert, body.model_dump(), cid).public()
    return result


@app.delete("/api/connectors/{cid}")
def delete_connector(cid: str) -> dict[str, str]:
    store.delete(cid)
    return {"deleted": cid}


@app.post("/api/connectors/{cid}/test")
def test_connector(cid: str) -> dict[str, Any]:
    result: dict[str, Any] = _scm(scm.test_connection, store, cid)
    return result


@app.post("/api/scm/branches")
def branches(body: RepoIn) -> dict[str, Any]:
    return {"branches": _scm(scm.list_branches, store, body.connector_id, body.repo_url)}


@app.post("/api/jobs/upload")
async def create_upload_job(file: UploadFile = File(...), mode: str = Form("convert")) -> dict[str, Any]:
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Upload a .zip of the repository.")
    if mode not in ("convert", "assess"):
        raise HTTPException(400, "mode must be convert or assess")
    cfg = job_config(mode)
    tmp = Path(tempfile.mkdtemp(prefix="aapconv-upload-"))
    dest = tmp / "repo.zip"
    size = 0
    with dest.open("wb") as fh:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD_MB << 20:
                shutil.rmtree(tmp, ignore_errors=True)
                raise HTTPException(413, f"Upload exceeds {MAX_UPLOAD_MB} MB.")
            fh.write(chunk)
    fname = Path(file.filename or "repo.zip").name
    name = re.sub(r"\.zip$", "", fname, flags=re.I)
    job = manager.submit(name, zip_fetcher(dest, fname), cfg, {"type": "upload", "filename": fname})
    return job.public()


@app.post("/api/jobs/scm")
def create_scm_job(body: ScmJobIn) -> dict[str, Any]:
    if body.mode not in ("convert", "assess"):
        raise HTTPException(400, "mode must be convert or assess")
    c = _scm(store.get, body.connector_id)
    url = _scm(scm.validate_repo_url, c, body.repo_url)
    branch = _scm(scm.validate_branch, body.branch)
    cfg = job_config(body.mode)

    def fetch(wd: Path) -> tuple[Path, dict[str, Any]]:
        dest = wd / "checkout"
        return dest, scm.clone(store, c.id, url, branch, dest)

    job = manager.submit(
        scm.repo_name(url),
        fetch,
        cfg,
        {"type": "scm", "scm": c.scm, "connector": c.name, "repo_url": url, "branch": branch},
    )
    return job.public()


@app.get("/api/jobs")
def list_jobs() -> list[dict[str, Any]]:
    return [j.public() for j in sorted(manager.jobs.values(), key=lambda j: -j.created)]


def _job(jid: str) -> Any:
    job = manager.get(jid)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


@app.get("/api/jobs/{jid}")
def get_job(jid: str) -> dict[str, Any]:
    result: dict[str, Any] = _job(jid).public()
    return result


@app.get("/api/jobs/{jid}/log")
def get_job_log(jid: str) -> dict[str, Any]:
    """Technical log for administrators/support. Not shown in the user interface."""
    return {"log": _job(jid).log}


@app.get("/api/jobs/{jid}/files")
def job_files(jid: str) -> list[dict[str, Any]]:
    res = _job(jid).workdir / "output" / "results.json"
    if not res.exists():
        return []
    files: list[dict[str, Any]] = json.loads(res.read_text())["files"]
    return files


@app.get("/api/jobs/{jid}/artifacts/{name}")
def artifact(jid: str, name: str) -> FileResponse:
    if name not in ARTIFACTS:
        raise HTTPException(404, "Unknown artifact")
    job = _job(jid)
    path = job.workdir / "output" / name
    if not path.exists():
        raise HTTPException(404, "Artifact not available for this job")
    download = f"{job.name}-{name}" if name != "report.html" else None
    return FileResponse(path, media_type=ARTIFACTS[name], filename=download)


@app.get("/api/jobs/{jid}/converted/{path:path}")
def converted_file(jid: str, path: str) -> Response:
    """One file of the converted repository (read from converted-repo.zip; convert mode only)."""
    archive = _job(jid).workdir / "output" / "converted-repo.zip"
    if not archive.exists():
        raise HTTPException(404, "This job has no converted repository (assess mode).")
    with zipfile.ZipFile(archive) as z:
        if path not in z.namelist():  # exact member names only: no path tricks
            raise HTTPException(404, "File not in the converted repository")
        data = z.read(path)
    name = PurePosixPath(path).name.replace('"', "")
    return Response(
        data, media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str) -> dict[str, str]:
    _job(jid)
    manager.delete(jid)
    return {"deleted": jid}
