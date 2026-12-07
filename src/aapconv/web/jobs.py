"""Background jobs for the web app: fetch (ZIP / SCM) -> convert + verify + certify a directory."""

from __future__ import annotations

import difflib
import json
import posixpath
import re
import shutil
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import TARGET, __version__
from ..certify import check_views, write_certificate
from ..config import Settings
from ..engine.pipeline import NOT_YET, DirectoryResult, ledger_csv, run_directory
from ..engine.suggest import suggestions_for
from ..models import Approval, FileStatus, Tier
from ..rules.routing import RoutingTable
from ..verify.runner import CommandRunner
from .index import UPLOAD_BRANCH, index_rows, job_meta

STAGES = ["Queued", "Retrieving repository", "Analyzing", "Converting", "Validating", "Preparing results", "Completed"]
UI_STATUS = {
    FileStatus.CONVERTED: "converted",
    FileStatus.UNCHANGED: "unchanged",
    FileStatus.REVIEW: "review",
    FileStatus.ERROR: "failed",
}
SEVERITY = {Tier.T3: "error", Tier.T2: "warning", Tier.INFO: "info", Tier.T1: "info"}
FULL_DIFF_MAX = 1 << 20  # larger files show only the 3-line-context diff

Fetcher = Callable[[Path], tuple[Path, dict[str, Any]]]


def file_readiness(rows: list[dict[str, Any]], checks: list[Any]) -> dict[str, int]:
    """Per Ansible file: ready for 2.16 = exact, nothing for a person to review, and no blocking or migration
    finding from the 2.16 checks. Files touched only by a check-server problem count as not checked."""
    ansible = {r["path"] for r in rows if r.get("verdict")}
    content: set[str] = set()
    env: set[str] = set()
    for ch in checks:
        for i in ch.issues:
            if i.file in ansible and i.category.value in ("blocking", "migration"):
                content.add(i.file)
            elif i.file in ansible and i.category.value == "environment":
                env.add(i.file)
    review = {r["path"] for r in rows if r["status"] in ("review", "failed")}
    exact = {r["path"] for r in rows if r.get("verdict") == "CERTIFIED"}
    ready = (exact & ansible) - review - content - env
    return {
        "ready_files": len(ready),
        "check_problem_files": len(content - review),
        "not_checked_files": len(env - content - review),
    }


def check_summary(view: dict[str, Any]) -> dict[str, Any]:
    """A check as the Runs drawer shows it: parts, counts per category and the most frequent rules."""
    ch = view["check"]
    return {
        "name": ch.name,
        "title": ch.title or ch.name,
        "description": ch.description,
        "status": ch.status.value,
        "summary": ch.summary,
        "parts": [{"label": p.label, "status": p.status.value, "summary": p.summary} for p in ch.parts],
        "counts": view["counts"],
        "top_rules": view["rules"][:8],
        "rule_total": len(view["rules"]),
    }


@dataclass
class JobConfig:
    settings: Settings
    routing: RoutingTable
    runner: CommandRunner | None
    mode: str = "convert"
    approvals: list[Approval] = field(default_factory=list)  # approved fixes to apply (convert mode)


@dataclass
class Job:
    id: str
    name: str
    mode: str
    workdir: Path
    source: dict[str, Any] = field(default_factory=dict)
    status: str = "queued"
    stage: str = "Queued"
    progress: int = 0
    created: float = field(default_factory=time.time)
    finished: float | None = None
    log: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def emit(self, msg: str, stage: str | None = None) -> None:
        with self._lock:
            if stage:
                self.stage = stage
                self.progress = int(100 * STAGES.index(stage) / (len(STAGES) - 1))
            self.log.append(f"{time.strftime('%H:%M:%S')}  {msg}")

    def public(self, with_log: bool = False) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "created": self.created,
            "finished": self.finished,
            "mode": self.mode,
            "source": self.source,
            "summary": self.summary,
            "error": self.error,
        }
        if with_log:
            d["log"] = self.log
        return d


def safe_extract(zip_path: Path, dest: Path, max_files: int = 50000, max_bytes: int = 2 << 30) -> Path:
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    with zipfile.ZipFile(zip_path) as z:
        infos = z.infolist()
        if len(infos) > max_files:
            raise ValueError("Archive contains too many files.")
        for info in infos:
            target = (dest / info.filename).resolve()
            if target != dest and not target.is_relative_to(dest):
                raise ValueError(f"Unsafe path in archive: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue  # symlink
            total += info.file_size
            if total > max_bytes:
                raise ValueError("Archive expands beyond the size limit.")
            z.extract(info, dest)
    entries = [p for p in dest.iterdir() if p.name != "__MACOSX"]
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else dest


def zip_fetcher(zip_path: Path, filename: str) -> Fetcher:
    def fetch(wd: Path) -> tuple[Path, dict[str, Any]]:
        root = safe_extract(zip_path, wd / "unpacked")
        try:
            zip_path.unlink()
            zip_path.parent.rmdir()
        except OSError:
            pass
        return root, {"type": "upload", "filename": filename}

    return fetch


def safe_relpath(name: str) -> str:
    """A relative POSIX path for an uploaded file, or ValueError for absolute or escaping paths."""
    p = (name or "").replace("\\", "/").strip()
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p) or "\x00" in p:
        raise ValueError(f"Unsafe file path: {name!r}")
    norm = posixpath.normpath(p)
    if norm in (".", "..") or norm.startswith("../"):
        raise ValueError(f"Unsafe file path: {name!r}")
    return norm


def dir_fetcher(tmp: Path, label: str) -> Fetcher:
    """Individual files or a folder uploaded into ``tmp``: moved into the job and used as the repository
    (a single top-level folder becomes the root, as for a ZIP)."""

    def fetch(wd: Path) -> tuple[Path, dict[str, Any]]:
        dest = wd / "unpacked"
        shutil.rmtree(dest, ignore_errors=True)
        shutil.move(str(tmp), str(dest))
        try:
            tmp.parent.rmdir()  # the upload's temporary folder, now empty
        except OSError:
            pass
        entries = list(dest.iterdir())
        root = entries[0] if len(entries) == 1 and entries[0].is_dir() else dest
        return root, {"type": "upload", "filename": label}

    return fetch


def _zip_dir(src: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if p.is_file() and ".git" not in p.relative_to(src).parts:
                z.write(p, p.relative_to(src).as_posix())


SOURCE_ZIP = "source.zip"  # the job's input, kept so approved fixes can be applied by a new run
REVIEW_TEXTS = "review-texts.json"  # the file text each suggestion was made from (what the reviewer saw)


def _suggest(
    rule: str, tier: Tier, source: str | None, text: str | None, line: int, message: str
) -> list[dict[str, Any]]:
    """Fixes for a T2/T3 finding, on ``text`` (what the reviewer sees); ``line`` refers to ``source``."""
    if tier not in (Tier.T2, Tier.T3) or text is None or len(text) > FULL_DIFF_MAX:
        return []
    if source is not None and len(source) > FULL_DIFF_MAX:
        source = None
    return [s.model_dump() for s in suggestions_for(rule, source, text, line, message)]


def ui_rows(res: DirectoryResult, read: Callable[[str], str] | None = None) -> list[dict[str, Any]]:
    """One row per file for the UI. ``read`` gives a file's original text (kept for files without a diff
    that have findings, so the UI can show the code a finding points at)."""
    verdicts = {v.path: v for v in res.verification.files}
    rows = []
    files = [*res.conversion.files, *([res.conversion.requirements] if res.conversion.requirements else [])]
    for r in sorted(files, key=lambda r: r.path):
        if (
            not r.changes
            and not r.findings
            and r.status == FileStatus.UNCHANGED
            and r.kind.value not in ("play", "tasks", "handlers")
        ):
            continue
        old, new = res.originals.get(r.path), res.converted.get(r.path)
        diff = (
            "".join(
                difflib.unified_diff(
                    (old or "").splitlines(True), (new or "").splitlines(True), f"a/{r.path}", f"b/{r.path}"
                )
            )
            if new is not None
            else ""
        )
        v = verdicts.get(r.path)
        # The whole file as one hunk, for the side-by-side view (the patch keeps 3 lines of context).
        full_diff = ""
        if new is not None and new != old and len(old or "") + len(new) <= FULL_DIFF_MAX:
            a, b = (old or "").splitlines(True), new.splitlines(True)
            full_diff = "".join(difflib.unified_diff(a, b, f"a/{r.path}", f"b/{r.path}", n=max(len(a), len(b))))
        current = new if new is not None else None
        if current is None and read is not None and any(f.tier in (Tier.T2, Tier.T3) for f in r.findings):
            try:
                current = read(r.path)
            except (OSError, UnicodeDecodeError):
                current = None
        source = None
        if not full_diff and r.findings and read is not None:
            try:
                text = read(r.path)
                source = text if len(text) <= FULL_DIFF_MAX else None
            except (OSError, UnicodeDecodeError):
                source = None
        rows.append(
            {
                "path": r.path,
                "kind": r.kind.value,
                "status": UI_STATUS[r.status],
                "changes": [
                    {
                        "line": c.line,
                        "rule": c.rule_id,
                        "message": f"{c.before} -> {c.after}" if c.after else f"removed: {c.before}",
                    }
                    for c in r.changes
                ],
                "findings": [
                    {
                        "line": f.line,
                        "rule": f.rule_id,
                        "tier": f.tier.value,
                        "severity": SEVERITY[f.tier],
                        "message": f.message,
                        "suggestions": _suggest(
                            f.rule_id, f.tier, old if new is not None else None, current, f.line, f.message
                        ),
                    }
                    for f in r.findings
                ],
                "verdict": v.verdict.value if v else None,
                "differences": [d.model_dump() for d in v.differences] if v else [],
                "diff": diff,
                "full_diff": full_diff,
                "source": source,
            }
        )
    return rows


def run_job(job: Job, fetch: Fetcher, cfg: JobConfig) -> None:
    job.status = "running"
    started = time.time()
    try:
        job.emit("Retrieving repository.", "Retrieving repository")
        repo, meta = fetch(job.workdir)
        job.source.update(meta)
        _zip_dir(repo, job.workdir / SOURCE_ZIP)
        job.emit("Analyzing repository.", "Analyzing")
        out = job.workdir / "output"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        test = cfg.mode == "test"
        job.emit(
            "Checking the content against every 2.16 rule (nothing is changed)."
            if test
            else "Applying conversion rules.",
            "Converting",
        )
        res = run_directory(
            repo,
            out,
            job.name,
            cfg.settings,
            cfg.routing,
            runner=cfg.runner,
            write_tree=cfg.mode in ("convert", "test"),
            branch=str(job.source.get("branch") or UPLOAD_BRANCH),
            lob=str(job.source.get("lob") or "UNASSIGNED"),
            test_only=test,
            approvals=cfg.approvals if cfg.mode == "convert" else (),
        )
        job.emit("Verification finished.", "Validating")
        job.emit("Preparing results.", "Preparing results")
        rows = ui_rows(res, lambda p: (repo / p).read_text(encoding="utf-8"))
        review_texts = {}
        for r in rows:
            if any(f["suggestions"] for f in r["findings"]):
                text = res.converted.get(r["path"])
                review_texts[r["path"]] = text if text is not None else (repo / r["path"]).read_text(encoding="utf-8")
        (out / REVIEW_TEXTS).write_text(json.dumps(review_texts), encoding="utf-8")
        files = [*res.conversion.files, *([res.conversion.requirements] if res.conversion.requirements else [])]
        (out / "findings.csv").write_text(ledger_csv(files), encoding="utf-8")
        (out / "migration.patch").write_text(res.patch, encoding="utf-8")
        write_certificate(res.certificate, out, "certificate")
        shutil.copyfile(out / "certificate.html", out / "report.html")
        if cfg.mode == "convert":
            _zip_dir(out / "converted", out / "converted-repo.zip")
        shutil.rmtree(out / "converted", ignore_errors=True)
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("converted", "review", "failed", "unchanged")}
        c = res.certificate
        job.summary.update(
            {
                "accelerator_version": __version__,
                "target": TARGET,
                "mode": cfg.mode,
                "ansible_files": c.file_counts["ansible_files"],
                "certified": c.file_counts["certified"],
                "auto_changes": sum(len(r["changes"]) for r in rows),
                "status_counts": counts,
                "collections_required": res.conversion.collections,
                "result": c.result.value,
                "checks": [check_summary(v) for v in check_views(c.checks)],
                "reasons": c.reasons,
                "rule_counts": res.conversion.rule_counts,
                "pending_changes": sum(1 for r in rows for f in r["findings"] if f["message"].startswith(NOT_YET)),
                "pending_files": sum(1 for r in rows if any(f["message"].startswith(NOT_YET) for f in r["findings"])),
                "validated": True,
                "approved_fixes": c.approved_fixes,
                "approvals_offered": len(cfg.approvals),
                **file_readiness(rows, c.checks),
            }
        )
        (out / "results.json").write_text(
            json.dumps(
                {"summary": job.summary, "source": job.source, "files": rows, "certificate": c.model_dump(mode="json")},
                indent=1,
            ),
            encoding="utf-8",
        )
        # index.json first: the file index reads it as soon as the job shows as completed
        job.finished = time.time()
        rows_meta = job_meta(job.public())
        (out / "index.json").write_text(json.dumps({"files": index_rows(rows_meta, rows)}), encoding="utf-8")
        job.status = "completed"
        if test:
            job.emit(
                f"Done: {c.file_counts['certified']} of {c.file_counts['ansible_files']} Ansible files pass; "
                f"{job.summary['pending_files']} still need conversion, {counts['review']} need review.",
                "Completed",
            )
        else:
            job.emit(
                f"Done: {counts['converted']} converted, {counts['review']} need review, {counts['failed']} failed.",
                "Completed",
            )
    except Exception as exc:  # noqa: BLE001
        job.status, job.error = "failed", str(exc)
        job.emit(f"FAILED: {type(exc).__name__}: {exc}")
    finally:
        job.finished = job.finished or time.time()
        job.summary["duration_sec"] = round(job.finished - started, 1)
        for d in ("unpacked", "checkout"):
            shutil.rmtree(job.workdir / d, ignore_errors=True)
        (job.workdir / "job.json").write_text(json.dumps(job.public(with_log=True), indent=2, default=str))


class JobManager:
    def __init__(self, root: Path, max_parallel: int = 2) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.pool = ThreadPoolExecutor(max_workers=max_parallel)
        self._load_existing()

    def _load_existing(self) -> None:
        for jf in self.root.glob("*/job.json"):
            try:
                d = json.loads(jf.read_text())
                job = Job(
                    d["id"],
                    d["name"],
                    d.get("mode", "convert"),
                    jf.parent,
                    source=d.get("source", {}),
                    status=d["status"],
                    stage=d["stage"],
                    progress=d["progress"],
                    created=d["created"],
                    finished=d["finished"],
                    log=d.get("log", []),
                    summary=d["summary"],
                    error=d["error"],
                )
                if job.status in ("queued", "running"):
                    job.status, job.error = "failed", "Interrupted by a server restart."
                self.jobs[job.id] = job
            except (OSError, KeyError, ValueError):
                continue

    def submit(self, name: str, fetch: Fetcher, cfg: JobConfig, source: dict[str, Any]) -> Job:
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        wd = self.root / jid
        wd.mkdir(parents=True)
        job = Job(jid, name, cfg.mode, wd, source=dict(source))
        job.emit(f"Job queued ({cfg.mode} mode).")
        self.jobs[jid] = job
        self.pool.submit(run_job, job, fetch, cfg)
        return job

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)

    def delete(self, jid: str) -> None:
        job = self.jobs.pop(jid, None)
        if job:
            shutil.rmtree(job.workdir, ignore_errors=True)
