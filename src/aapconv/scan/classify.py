"""Classify repository files by path and content.

Kinds: play, tasks, handlers, vars, meta, requirements, inventory (YAML), inventory-ini,
vault, plugin, config (ansible.cfg), script (shell/CI pipeline files), ee (execution
environment build files), ambiguous (cannot be decided with certainty), check-only, non-ansible,
error.

Only files that are certainly Ansible content are converted. A YAML mapping counts as a vars
file only when Ansible certainly loads it: it sits in group_vars/, host_vars/ or a role's
vars/ or defaults/, or a play or task names it by a literal path in ``vars_files`` or
``include_vars``. Kubernetes/OpenShift manifests, Helm charts and CloudFormation templates are
never converted. Such files, and unreferenced mappings, are ``check-only`` when they hold Jinja
(Ansible may render them through a template lookup): the rules report on them, nothing is
edited. Everything else is ``non-ansible`` and left alone.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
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
        "sonar-project.yml", "catalog-info.yaml", "kustomization.yml", "kustomization.yaml",
        "helmfile.yml", "helmfile.yaml", "chart.yaml", "chart.yml", "skaffold.yaml", "skaffold.yml",
        "devfile.yaml", "devfile.yml",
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
_ROLE_ROOT = re.compile(r"^(.*?(?:^|/)roles/[^/]+)/")
_HOST_VARS = re.compile(r"(?:^|/)(?:group_vars|host_vars)/")

# Content signatures of YAML that belongs to other tools (top-level keys at column 0).
_K8S_API = re.compile(r"^apiVersion:[ \t]*\S", re.MULTILINE)
_K8S_KIND = re.compile(r"^kind:[ \t]*\S", re.MULTILINE)
_CFN = re.compile(r"^AWSTemplateFormatVersion:", re.MULTILINE)
_JINJA = re.compile(r"\{\{|\{%")
# Go template actions (Helm, Kubernetes tooling); Jinja never writes these inside {{ }}.
_GO_TEMPLATE = re.compile(
    r"\{\{-?\s*(?:\.|\$|end\b|else\b|if\s|range\s|with\s|define\s|include\s+\"|template\s+\"|toYaml\b)"
)

_INCLUDE_VARS = frozenset({"include_vars", "ansible.builtin.include_vars", "ansible.legacy.include_vars"})
_LOOP_KEYS = ("with_first_found", "with_items", "with_list", "loop")
_ITEM = re.compile(r"^\{\{\s*item\s*\}\}$")
_KV_FILE = re.compile(r"(?:^|\s)(file|dir)=(\S+)")
_ROOTED = re.compile(r"^\{\{\s*(playbook_dir|role_path)\s*\}\}/")


@dataclass(frozen=True)
class RepoRefs:
    """What the repository's own Ansible content certainly loads, plus its Helm chart folders."""

    vars_files: frozenset[str] = frozenset()  # files named by vars_files / include_vars
    vars_dirs: frozenset[str] = frozenset()  # folders named by include_vars dir=
    chart_dirs: frozenset[str] = frozenset()  # folders that hold a Helm Chart.yaml

    def loads_vars(self, path: str) -> bool:
        return path in self.vars_files or any(path.startswith(d + "/") for d in self.vars_dirs)

    def in_chart(self, path: str) -> bool:
        return any(d == "" or path.startswith(d + "/") for d in self.chart_dirs)


def _ref_paths(value: Any, path: str, play_dirs: list[str], role_root: str | None) -> list[str]:
    """Repository paths where Ansible looks for the vars file or folder ``value`` named in ``path``.

    Templated values are skipped, except a leading {{ playbook_dir }}/ or {{ role_path }}/.
    Relative values are tried against the role's vars/ and root, the file's folder (and its
    vars/) and every playbook folder (and its vars/).
    """
    if not isinstance(value, str):
        return []
    v = value.strip()
    rooted = _ROOTED.match(v)
    if rooted:
        bases = list(play_dirs) if rooted.group(1) == "playbook_dir" else ([role_root] if role_root else [])
        v = v[rooted.end() :]
    if not v or _JINJA.search(v) or v.startswith(("/", "~", "$")):
        return []
    if not rooted:
        here = posixpath.dirname(path)
        bases = [here, posixpath.join(here, "vars")]
        if role_root:
            bases += [posixpath.join(role_root, "vars"), role_root]
        for d in play_dirs:
            bases += [d, posixpath.join(d, "vars")]
    out: list[str] = []
    for b in bases:
        c = posixpath.normpath(posixpath.join(b, v) if b else v)
        if not c.startswith("../") and c != ".." and c not in out:
            out.append(c)
    return out


def _include_vars_targets(args: Any, task: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """("file" | "dir", value) pairs named by one include_vars task."""
    out: list[tuple[str, Any]] = []
    if isinstance(args, Mapping):
        for k in ("file", "_raw_params"):
            if k in args:
                out.append(("file", args[k]))
        if "dir" in args:
            out.append(("dir", args["dir"]))
    elif isinstance(args, str):
        kv = _KV_FILE.findall(args)
        if kv:
            out += [(k, v) for k, v in kv]
        elif "=" not in args:
            out.append(("file", args))
    expanded: list[tuple[str, Any]] = []
    for k, v in out:
        if isinstance(v, str) and _ITEM.match(v.strip()):
            items = next((task[lk] for lk in _LOOP_KEYS if lk in task), None)
            if isinstance(items, Mapping):
                items = items.get("files")
            if isinstance(items, list):
                expanded += [(k, i) for i in items]
                continue
        expanded.append((k, v))
    return expanded


def collect_refs(texts: Mapping[str, str | None], paths: Iterable[str] = ()) -> RepoRefs:
    """Vars files and folders that the repository's plays and task files load by a literal path."""
    all_paths = set(paths) | set(texts)
    chart_dirs = frozenset(posixpath.dirname(p) for p in all_paths if posixpath.basename(p).lower() == "chart.yaml")
    probe = RepoRefs(chart_dirs=chart_dirs)
    parsed: dict[str, list[Any]] = {}
    for path, text in texts.items():
        low = path.lower()
        if not text or not low.endswith(YAML_EXT) or NON_ANSIBLE_DIRS.search(path) or probe.in_chart(path):
            continue
        if posixpath.basename(low) in NON_ANSIBLE_NAMES or _foreign(text):
            continue
        try:
            data = load_data(text)
        except DataLoadError:
            continue
        if isinstance(data, list):
            parsed[path] = data
    play_dirs = sorted({posixpath.dirname(p) for p, d in parsed.items() if any(_is_play_item(i) for i in d)})
    files: set[str] = set()
    dirs: set[str] = set()

    def add(kind: str, value: Any, path: str, role_root: str | None) -> None:
        for c in _ref_paths(value, path, play_dirs, role_root):
            if kind == "dir":
                if any(p.startswith(c + "/") for p in all_paths):
                    dirs.add(c)
            elif c in all_paths:
                files.add(c)

    def walk(node: Any, path: str, role_root: str | None) -> None:
        if isinstance(node, list):
            for i in node:
                walk(i, path, role_root)
            return
        if not isinstance(node, Mapping):
            return
        vf = node.get("vars_files")
        if isinstance(vf, (list, str)):
            for entry in vf if isinstance(vf, list) else [vf]:
                for alt in entry if isinstance(entry, list) else [entry]:  # a nested list = first found
                    add("file", alt, path, role_root)
        for key in _INCLUDE_VARS & set(node):
            for kind, value in _include_vars_targets(node[key], node):
                add(kind, value, path, role_root)
        for value in node.values():
            if isinstance(value, (list, Mapping)):
                walk(value, path, role_root)

    for path, data in parsed.items():
        root = _ROLE_ROOT.match(path)
        walk(data, path, root.group(1) if root else None)
    return RepoRefs(vars_files=frozenset(files), vars_dirs=frozenset(dirs), chart_dirs=chart_dirs)


def _foreign(text: str) -> bool:
    """Kubernetes/OpenShift manifests (also multi-document) and CloudFormation templates."""
    return bool((_K8S_API.search(text) and _K8S_KIND.search(text)) or _CFN.search(text))


def _k8s_list(data: Any) -> bool:
    return (
        isinstance(data, list)
        and bool(data)
        and all(isinstance(i, dict) and "apiVersion" in i and "kind" in i for i in data)
    )


def _not_ansible(text: str) -> FileKind:
    """YAML that is not certainly Ansible: check-only when it holds Jinja Ansible could render."""
    if _JINJA.search(text) and not _GO_TEMPLATE.search(text):
        return FileKind.CHECK_ONLY
    return FileKind.OTHER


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


def classify(
    path: str, text: str, resolve: Callable[[str], str | None], refs: RepoRefs | None = None
) -> tuple[FileKind, str | None]:
    """Kind of a file, plus an error message for files that cannot be read.

    ``refs`` is what the rest of the repository loads (see ``collect_refs``); without it no
    stand-alone mapping file counts as a vars file.
    """
    refs = refs or RepoRefs()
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
    if name in NON_ANSIBLE_NAMES or NON_ANSIBLE_DIRS.search(path) or refs.in_chart(path):
        return FileKind.OTHER, None  # Helm chart content is Go-templated, never Ansible
    if name in REQUIREMENTS_NAMES:
        return FileKind.REQUIREMENTS, None
    role_part = _ROLE_PART.search(path)
    certain_vars = bool(role_part and role_part.group(1) in ("vars", "defaults")) or bool(_HOST_VARS.search(path))
    if not certain_vars and not refs.loads_vars(path) and _foreign(text):
        return _not_ansible(text), None
    try:
        data = load_data(text)
    except DataLoadError as exc:
        return FileKind.ERROR, str(exc)
    if role_part:
        part = role_part.group(1)
        if part == "meta":
            return FileKind.META, None
        if part in ("vars", "defaults"):
            return FileKind.VARS, None
        if isinstance(data, list) or data is None:
            return (FileKind.HANDLERS if part == "handlers" else FileKind.TASKS), None
        return FileKind.OTHER, None
    if _HOST_VARS.search(path):
        return FileKind.VARS, None
    if _inventory_like(data) or (re.search(r"(?:^|/)inventor(?:y|ies)/", path) and isinstance(data, dict)):
        return FileKind.INVENTORY, None
    if _k8s_list(data):
        return _not_ansible(text), None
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
        # Only a mapping Ansible certainly loads is a vars file; any other one may belong to
        # another tool (application config, Helm values, manifests) and is never edited.
        return (FileKind.VARS if refs.loads_vars(path) else _not_ansible(text)), None
    return FileKind.OTHER, None
