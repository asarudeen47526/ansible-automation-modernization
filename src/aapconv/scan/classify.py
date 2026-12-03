"""Classify repository files by path and content.

Kinds: play, tasks, handlers, vars, meta, requirements, inventory (YAML), inventory-ini,
vault, plugin, config (ansible.cfg), script (shell/CI pipeline files), ee (execution
environment build files), ambiguous (cannot be decided with certainty), non-ansible, error.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from typing import Any

from ..models import FileKind
from ..rules.ansible import TASK_KEYWORDS
from ..yamlio import DataLoadError, load_data

YAML_EXT = (".yml", ".yaml")
PLUGIN_DIR = re.compile(r"(?:^|/)(?:library|module_utils|[a-z_]+_plugins|plugins)/")
NON_ANSIBLE_NAMES = frozenset(
    {
        ".ansible-lint", ".yamllint", ".yamllint.yml", ".yamllint.yaml", ".pre-commit-config.yaml",
        ".gitlab-ci.yml", "bitbucket-pipelines.yml", "azure-pipelines.yml", "mkdocs.yml",
        "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
        "molecule.yml", "galaxy.yml", "galaxy.yaml", "execution-environment.yml",
        "execution-environment.yaml", "openapi.yml", "openapi.yaml", "codecov.yml", "renovate.yml",
        "sonar-project.yml", "catalog-info.yaml",
    }
)  # fmt: skip
NON_ANSIBLE_DIRS = re.compile(r"(?:^|/)(?:\.github|\.gitlab|\.circleci|\.config|\.vscode|node_modules)/")
REQUIREMENTS_NAMES = frozenset({"requirements.yml", "requirements.yaml"})
EE_NAMES = frozenset({"execution-environment.yml", "execution-environment.yaml", "bindep.txt"})
SCRIPT_NAMES = frozenset(
    {".gitlab-ci.yml", "bitbucket-pipelines.yml", "azure-pipelines.yml", "jenkinsfile", "makefile", ".travis.yml"}
)
SCRIPT_EXT = (".sh", ".bash", ".groovy", ".mk")
WORKFLOWS = re.compile(r"(?:^|/)\.github/workflows/[^/]+\.ya?ml$")
INVENTORY_DIR = re.compile(r"(?:^|/)inventor(?:y|ies)/")
INI_NAMES = frozenset({"hosts", "inventory", "hosts.ini", "inventory.ini"})
INCLUDE_ONLY_KEYS = frozenset({"include", "vars", "tags", "when", "name"})
_ROLE_PART = re.compile(r"(?:^|/)roles/[^/]+/(tasks|handlers|vars|defaults|meta)/")


def is_candidate(path: str) -> bool:
    low = path.lower()
    name = posixpath.basename(low)
    if low.endswith(YAML_EXT) or name in ("ansible.cfg", *EE_NAMES, *SCRIPT_NAMES) or low.endswith(SCRIPT_EXT):
        return True
    if _ini_candidate(low):
        return True
    return low.endswith(".py") and bool(PLUGIN_DIR.search(path))


def _ini_candidate(low: str) -> bool:
    name = posixpath.basename(low)
    if name in INI_NAMES or name.endswith(".ini"):
        return True
    return (
        bool(INVENTORY_DIR.search(low)) and "." not in name and "/group_vars/" not in low and ("/host_vars/" not in low)
    )


def _is_play_item(item: Any) -> bool:
    return isinstance(item, dict) and (
        "hosts" in item or "import_playbook" in item or "ansible.builtin.import_playbook" in item
    )


def _include_only(data: Any) -> bool:
    return (
        isinstance(data, list)
        and bool(data)
        and all(isinstance(i, dict) and "include" in i and set(i) <= INCLUDE_ONLY_KEYS for i in data)
    )


def _looks_like_playbook(path: str, data: Any, resolve: Callable[[str], str | None], depth: int) -> bool | None:
    """True/False when certain, None when an include target cannot be resolved."""
    if not isinstance(data, list):
        return False
    if any(_is_play_item(i) for i in data):
        return True
    if not _include_only(data) or depth > 4:
        return False
    answers: list[bool | None] = []
    for item in data:
        target = item["include"]
        if not isinstance(target, str) or "{{" in target or " " in target.strip():
            answers.append(None)
            continue
        target_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), target.strip()))
        text = resolve(target_path)
        if text is None:
            answers.append(None)
            continue
        try:
            target_data = load_data(text)
        except DataLoadError:
            answers.append(None)
            continue
        answers.append(_looks_like_playbook(target_path, target_data, resolve, depth + 1))
    if any(a is True for a in answers):
        return True
    if all(a is False for a in answers):
        return False
    return None


def _task_like(data: Any) -> bool:
    if not isinstance(data, list) or not data:
        return False
    if not all(isinstance(i, dict) for i in data):
        return False
    return any(
        "block" in i or "name" in i or any(isinstance(k, str) and k not in TASK_KEYWORDS for k in i) for i in data
    )


def _inventory_like(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    group = data.get("all")
    return isinstance(group, dict) and bool({"hosts", "children", "vars"} & set(group))


def classify(path: str, text: str, resolve: Callable[[str], str | None]) -> tuple[FileKind, str | None]:
    """Kind of a file, plus an error message for files that cannot be read."""
    low = path.lower()
    name = posixpath.basename(low)
    if low.endswith(".py"):
        return (FileKind.PLUGIN if PLUGIN_DIR.search(path) else FileKind.OTHER), None
    if text.lstrip().startswith("$ANSIBLE_VAULT"):
        return FileKind.VAULT, None
    if name == "ansible.cfg":
        return FileKind.CONFIG, None
    if name in EE_NAMES:
        return FileKind.EE, None
    if name in SCRIPT_NAMES or low.endswith(SCRIPT_EXT) or WORKFLOWS.search(low):
        # Only CI files and scripts that drive ansible-galaxy are checked (B210-03, C215-02).
        if "ansible-galaxy" in (text or ""):
            return FileKind.SCRIPT, None
        if not low.endswith(YAML_EXT) or WORKFLOWS.search(low) or name in SCRIPT_NAMES:
            return FileKind.OTHER, None
    if not low.endswith(YAML_EXT) and _ini_candidate(low):
        try:
            data = load_data(text)
        except DataLoadError:
            data = None
        return (FileKind.INVENTORY if _inventory_like(data) else FileKind.INI_INVENTORY), None
    if name in NON_ANSIBLE_NAMES or NON_ANSIBLE_DIRS.search(path):
        return FileKind.OTHER, None
    if name in REQUIREMENTS_NAMES:
        return FileKind.REQUIREMENTS, None
    try:
        data = load_data(text)
    except DataLoadError as exc:
        return FileKind.ERROR, str(exc)
    role_part = _ROLE_PART.search(path)
    if role_part:
        part = role_part.group(1)
        if part == "meta":
            return FileKind.META, None
        if part in ("vars", "defaults"):
            return FileKind.VARS, None
        if isinstance(data, list) or data is None:
            return (FileKind.HANDLERS if part == "handlers" else FileKind.TASKS), None
        return FileKind.OTHER, None
    if re.search(r"(?:^|/)(?:group_vars|host_vars)/", path):
        return FileKind.VARS, None
    if _inventory_like(data) or (re.search(r"(?:^|/)inventor(?:y|ies)/", path) and isinstance(data, dict)):
        return FileKind.INVENTORY, None
    if isinstance(data, list):
        verdict = _looks_like_playbook(path, data, resolve, 0)
        if verdict is True:
            return FileKind.PLAY, None
        if verdict is None:
            return FileKind.AMBIGUOUS, None
        if _include_only(data) or _task_like(data):
            if re.search(r"(?:^|/)handlers/", path):
                return FileKind.HANDLERS, None
            return FileKind.TASKS, None
        return FileKind.OTHER, None
    if isinstance(data, dict):
        return FileKind.VARS, None
    return FileKind.OTHER, None
