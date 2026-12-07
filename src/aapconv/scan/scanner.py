"""Scan one branch: list candidate files, read them once (by blob id) and classify them."""

from __future__ import annotations

import configparser
import posixpath
import re
from typing import Any

from ..models import TASK_FILE_KINDS, BranchScan, FileKind, ScannedFile
from ..rules.facts import facts_from_files
from ..yamlio import DataLoadError, load_data
from .classify import classify, collect_refs, is_candidate
from .sources import Source

_LIBRARY = re.compile(r"(?:^|/)(?:library|action_plugins)/([^/]+?)(?:\.py|\.ps1)?$")
_ROLE_META = re.compile(r"(?:^|/)roles/([^/]+)/meta/main\.ya?ml$")


def _library_dirs_from_cfg(text: str) -> list[str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return []
    value = parser.get("defaults", "library", fallback="") or ""
    dirs = []
    for d in re.split(r"[:,]", value):
        d = d.strip()
        if d and not d.startswith(("/", "~", "..", "$")):
            dirs.append(posixpath.normpath(d.removeprefix("./")))
    return dirs


def decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_source(
    repo: str, branch: str, commit: str | None, source: Source, max_file_bytes: int
) -> tuple[BranchScan, dict[str, bytes]]:
    """Returns the scan and the content of every candidate file, keyed by blob id."""
    files, skipped = source.list_files()
    wanted = [f for f in files if is_candidate(f.path)]
    too_big = [f for f in wanted if f.size > max_file_bytes]
    skipped.extend(f"{f.path} (larger than {max_file_bytes} bytes)" for f in too_big)
    wanted = [f for f in wanted if f.size <= max_file_bytes]
    contents = source.read({f.blob for f in wanted})
    texts = {f.path: decode(contents[f.blob]) for f in wanted}

    # Repository-local modules: library/ and action_plugins/ anywhere, plus ansible.cfg 'library'.
    custom: set[str] = set()
    lib_dirs = []
    if texts.get("ansible.cfg"):
        lib_dirs = _library_dirs_from_cfg(texts["ansible.cfg"] or "")
    for f in files:
        m = _LIBRARY.search(f.path)
        if m and not m.group(1).startswith("__"):
            custom.add(m.group(1))
        for d in lib_dirs:
            if posixpath.dirname(f.path) == d:
                custom.add(posixpath.splitext(posixpath.basename(f.path))[0])

    def resolve(path: str) -> str | None:
        return texts.get(path)

    # What the repository's plays and task files load (vars files) and its Helm chart folders:
    # a stand-alone YAML mapping is converted only when Ansible certainly loads it.
    refs = collect_refs(texts, (f.path for f in files))

    role_collections: dict[str, list[str]] = {}
    scanned: list[ScannedFile] = []
    fact_inputs: list[tuple[str, FileKind, Any, str]] = []
    for f in sorted(wanted, key=lambda x: x.path):
        text = texts[f.path]
        if text is None:
            scanned.append(
                ScannedFile(
                    path=f.path,
                    blob=f.blob,
                    mode=f.mode,
                    kind=FileKind.ERROR,
                    size=f.size,
                    error="File is not UTF-8 text.",
                )
            )
            continue
        kind, error = classify(f.path, text, resolve, refs)
        scanned.append(ScannedFile(path=f.path, blob=f.blob, mode=f.mode, kind=kind, size=f.size, error=error))
        if kind in TASK_FILE_KINDS or kind in (FileKind.VARS, FileKind.INVENTORY):
            try:
                fact_inputs.append((f.path, kind, load_data(text), text))
            except DataLoadError:
                pass
        elif kind == FileKind.INI_INVENTORY:
            fact_inputs.append((f.path, kind, None, text))
        else:
            fact_inputs.append((f.path, kind, None, ""))
        meta = _ROLE_META.search(f.path)
        if meta and kind == FileKind.META:
            try:
                data = load_data(text)
            except DataLoadError:
                continue
            colls = data.get("collections") if isinstance(data, dict) else None
            if isinstance(colls, list):
                role_collections[meta.group(1)] = [str(c) for c in colls]
    scan = BranchScan(
        repo=repo,
        branch=branch,
        commit=commit,
        files=scanned,
        custom_modules=sorted(custom),
        role_collections=role_collections,
        facts=facts_from_files(fact_inputs),
        skipped=sorted(skipped),
    )
    return scan, contents
