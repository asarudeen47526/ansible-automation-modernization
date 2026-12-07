"""FastAPI web application (ZIP upload or Bitbucket/GitHub URL + branch -> converted, certified repository)."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import TARGET, __version__
from ..config import load_settings
from ..log import get_logger
from ..rules.coverage import CoverageState, build_report, load_state
from ..rules.routing import RoutingTable
from ..verify.runner import LocalRunner
from . import scm
from .index import FileIndex, expand_rule, file_detail, load_results
from .jobs import JobConfig, JobManager, dir_fetcher, safe_relpath, zip_fetcher

DATA = Path(os.environ.get("AAPCONV_DATA_DIR", Path.home() / ".aapconv"))
CONFIG = os.environ.get("AAPCONV_CONFIG")
MAX_UPLOAD_MB = int(os.environ.get("AAPCONV_MAX_UPLOAD_MB", "500"))
MAX_UPLOAD_FILES = int(os.environ.get("AAPCONV_MAX_UPLOAD_FILES", "50000"))
# convert: write the converted repository · assess: findings only · test: check content that is already
# converted (nothing is changed; anything a rule would still change is reported)
MODES = ("convert", "assess", "test")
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
DEFAULT_SETTINGS = {
    "validation_level": "production",
    "auto_remediation": False,
    "syntax_validation": True,
    "install_collections": True,
}
TOOLS = ("ansible-playbook", "ansible-doc", "ansible-lint")
# Pages of the single-page UI; each serves index.html and the browser shows the page from the path.
PAGES = ("/", "/coverage", "/runs", "/test", "/rules", "/architecture", "/settings")
LOB_RE = re.compile(r"^[A-Za-z0-9 ._&/-]{1,64}$")

app = FastAPI(title="aapconv", version=__version__)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
manager = JobManager(DATA / "jobs", int(os.environ.get("AAPCONV_PARALLEL_JOBS", "2")))
store = scm.ConnectorStore(DATA)
files_index = FileIndex()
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


def _coverage_state() -> CoverageState:
    """Load and validate the porting guide coverage and rules files (at start; env vars override paths)."""
    cov, rules = os.environ.get("AAPCONV_COVERAGE_FILE"), os.environ.get("AAPCONV_RULES_FILE")
    state = load_state(
        Path(cov) if cov else None,
        Path(rules) if rules else None,
        datetime.now().astimezone().isoformat(timespec="seconds"),
    )
    for kind, ids in state.errors.items():
        get_logger().error("coverage data invalid (%s): %s", kind, ", ".join(ids))
    return state


COVERAGE = _coverage_state()


def _index() -> FileIndex:
    files_index.refresh((j.public(), j.workdir) for j in list(manager.jobs.values()))
    return files_index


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
    # install collections/requirements.yml into the temporary check tree (needs Galaxy or Automation Hub)
    settings.ee.galaxy_install = bool(ui["install_collections"])
    runner = LocalRunner() if ui["syntax_validation"] and tools_ready() else None
    return JobConfig(settings=settings, routing=routing, runner=runner, mode=mode)


class SettingsIn(BaseModel):
    validation_level: str
    auto_remediation: bool
    syntax_validation: bool
    install_collections: bool = True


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
    lob: str = ""


def _lob(value: str) -> str:
    v = value.strip()
    if not v:
        return "UNASSIGNED"
    if not LOB_RE.match(v):
        raise HTTPException(400, "LOB may contain letters, digits, spaces and . _ & / - (at most 64 characters).")
    return v


def _scm(fn: Any, *a: Any) -> Any:
    try:
        return fn(*a)
    except scm.SCMError as e:
        raise HTTPException(400, str(e)) from e


def _asset_version() -> str:
    """Changes whenever a static file changes, so browsers fetch new CSS/JS after an update."""
    newest = max((f.stat().st_mtime_ns for f in STATIC.rglob("*") if f.is_file()), default=0)
    return f"{__version__}-{newest:x}"


def index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8").replace("__ASSET_VERSION__", _asset_version())


for _page in PAGES:
    app.add_api_route(_page, index, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)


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


def _mode(mode: str) -> str:
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of: {', '.join(MODES)}")
    return mode


async def _save(upload: UploadFile, dest: Path, used: int) -> int:
    """Stream one upload to ``dest``; returns the running byte total (413 past the limit)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as fh:
        while chunk := await upload.read(1 << 20):
            used += len(chunk)
            if used > MAX_UPLOAD_MB << 20:
                raise HTTPException(413, f"Upload exceeds {MAX_UPLOAD_MB} MB.")
            fh.write(chunk)
    return used


def _upload_name(name: str, rels: list[str]) -> str:
    """Repository name for an upload of individual files: the given name, else the single top-level
    folder, else the single file's stem, else 'uploaded-files'."""
    given = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")[:64]
    if given:
        return given
    tops = {r.split("/", 1)[0] for r in rels}
    if len(tops) == 1 and all("/" in r for r in rels):
        return tops.pop()
    if len(rels) == 1:
        return PurePosixPath(rels[0]).stem or "uploaded-files"
    return "uploaded-files"


@app.post("/api/jobs/upload")
async def create_upload_job(
    file: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    paths: list[str] | None = Form(None),
    name: str = Form(""),
    mode: str = Form("convert"),
    lob: str = Form(""),
) -> dict[str, Any]:
    """One repository .zip (``file``), or individual files / a folder (``files``, with each file's relative
    path in ``paths`` when a folder is uploaded)."""
    uploads = ([file] if file else []) + list(files or [])
    if not uploads:
        raise HTTPException(400, "Upload a repository .zip, or one or more files.")
    _mode(mode)
    lob_name = _lob(lob)
    zips = [u for u in uploads if (u.filename or "").lower().endswith(".zip")]
    if zips and len(uploads) > 1:
        raise HTTPException(400, "Upload one .zip, or individual files, not both.")
    if paths and len(paths) != len(uploads):
        raise HTTPException(400, "paths must give one relative path per uploaded file.")
    if len(uploads) > MAX_UPLOAD_FILES:
        raise HTTPException(400, f"At most {MAX_UPLOAD_FILES} files per upload.")
    cfg = job_config(mode)
    tmp = Path(tempfile.mkdtemp(prefix="aapconv-upload-"))
    try:
        if zips:
            dest = tmp / "repo.zip"
            await _save(zips[0], dest, 0)
            fname = Path(zips[0].filename or "repo.zip").name
            source = {"type": "upload", "filename": fname, "lob": lob_name}
            return manager.submit(
                re.sub(r"\.zip$", "", fname, flags=re.I), zip_fetcher(dest, fname), cfg, source
            ).public()
        tree = tmp / "files"
        rels: list[str] = []
        used = 0
        for i, u in enumerate(uploads):
            try:
                rel = safe_relpath(paths[i] if paths else PurePosixPath((u.filename or "").replace("\\", "/")).name)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if rel in rels:
                raise HTTPException(400, f"The file {rel} is uploaded twice.")
            rels.append(rel)
            used = await _save(u, tree / rel, used)
        repo = _upload_name(name, rels)
        label = rels[0] if len(rels) == 1 else f"{len(rels)} files"
        files_source: dict[str, Any] = {"type": "upload", "filename": label, "files": len(rels), "lob": lob_name}
        return manager.submit(repo, dir_fetcher(tree, label), cfg, files_source).public()
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


@app.post("/api/jobs/scm")
def create_scm_job(body: ScmJobIn) -> dict[str, Any]:
    _mode(body.mode)
    c = _scm(store.get, body.connector_id)
    url = _scm(scm.validate_repo_url, c, body.repo_url)
    branch = _scm(scm.validate_branch, body.branch)
    lob_name = _lob(body.lob)
    cfg = job_config(body.mode)

    def fetch(wd: Path) -> tuple[Path, dict[str, Any]]:
        dest = wd / "checkout"
        return dest, scm.clone(store, c.id, url, branch, dest)

    job = manager.submit(
        scm.repo_name(url),
        fetch,
        cfg,
        {"type": "scm", "scm": c.scm, "connector": c.name, "repo_url": url, "branch": branch, "lob": lob_name},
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


@app.get("/api/files")
def list_files(request: Request) -> dict[str, Any]:
    """Files of the latest run of each repo + branch (or of one job: ?job=), filtered, sorted and paged.

    Query: lob, repo, branch, status (CERTIFIED|REVIEW|NOT_CONVERTED), rule, tier (T1|T2|T3|INFO), q (path),
    job, sort (repo|branch|path|status|rules|findings|last_run|lob), dir (asc|desc), page, size (max 200).
    """
    return _index().query(dict(request.query_params))


@app.get("/api/files/detail")
def get_file_detail(id: str) -> dict[str, Any]:
    """One file: diff with the rule behind each changed block, findings, checks and certificate summary."""
    jid, sep, path = id.partition(":")
    if not sep or not path:
        raise HTTPException(404, "File not found")
    job = _job(jid)
    results = load_results(job.workdir)
    detail = file_detail(job.public(), results, path) if results else None
    if detail is None:
        raise HTTPException(404, "File not found")
    return detail


@app.get("/api/coverage")
def coverage() -> dict[str, Any]:
    """Porting guide coverage: the guides' items, the rules mapped to each, statuses and file counts."""
    state = COVERAGE
    if state.coverage is None or state.catalogue is None:
        return {"errors": state.errors, "validated_at": state.validated_at, "tabs": [], "totals": None}
    idx = _index()
    found = None
    if idx.has_data():
        empty: frozenset[str] = frozenset()
        sets = {i.id: empty.union(*(expand_rule(r) for r in i.rules)) for i in state.coverage.items()}
        found = idx.rule_file_counts(sets)
    return build_report(state.coverage, state.catalogue, found, errors=state.errors, validated_at=state.validated_at)


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str) -> dict[str, str]:
    _job(jid)
    manager.delete(jid)
    return {"deleted": jid}
