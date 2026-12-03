"""Branch-wide facts: where variables are defined and with what type, registered names,
whether tags are used, which roles have handlers.

Collected once by the scanner from every file of a branch (pure functions of the file
contents), then handed to every rule through ``RuleContext.facts``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..models import TASK_FILE_KINDS, FileKind, RepoFacts
from ..yamlio import Tagged
from .ansible import Action, iter_role_entries, iter_tasks, plays, task_action
from .jinja import is_templated
from .kv import tokens, unquote

STRING_BOOLEANS = frozenset({"true", "false", "yes", "no"})
_ROLE_HANDLERS = re.compile(r"(?:^|/)roles/([^/]+)/handlers/[^/]+\.ya?ml$")
SET_FACT = frozenset({"set_fact", "ansible.builtin.set_fact", "ansible.legacy.set_fact"})


def type_label(v: Any) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if v is None:
        return "none"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "dict"
    if isinstance(v, Tagged):
        return "vault" if v.tag == "!vault" else "tagged"
    if isinstance(v, str):
        if is_templated(v):
            return "template"
        return "strbool" if v.strip().lower() in STRING_BOOLEANS else "str"
    return "other"


def _has_template(v: Any) -> bool:
    if isinstance(v, str):
        return is_templated(v)
    if isinstance(v, dict):
        return any(_has_template(x) for x in v.values())
    if isinstance(v, list):
        return any(_has_template(x) for x in v)
    return False


@dataclass
class FactsBuilder:
    var_types: dict[str, set[str]] = field(default_factory=dict)
    registered: set[str] = field(default_factory=set)
    dict_template_vars: set[str] = field(default_factory=set)
    roles_with_handlers: set[str] = field(default_factory=set)
    uses_tags: bool = False

    def define(self, name: Any, value: Any) -> None:
        if not isinstance(name, str):
            return
        self.var_types.setdefault(name, set()).add(type_label(value))
        if isinstance(value, dict) and _has_template(value):
            self.dict_template_vars.add(name)

    def define_all(self, mapping: Any) -> None:
        if isinstance(mapping, dict):
            for k, v in mapping.items():
                self.define(k, v)
        elif isinstance(mapping, list):  # vars: as a list of mappings (deprecated form)
            for item in mapping:
                self.define_all(item)

    # ---- per kind
    def add_path(self, path: str) -> None:
        m = _ROLE_HANDLERS.search(path)
        if m:
            self.roles_with_handlers.add(m.group(1))

    def add_data(self, path: str, kind: FileKind, data: Any) -> None:
        if kind == FileKind.VARS:
            self.define_all(data)
        elif kind == FileKind.INVENTORY:
            self._inventory(data)
        elif kind in TASK_FILE_KINDS:
            self._tasks(kind, data)

    def add_ini_inventory(self, text: str) -> None:
        section_vars = False
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                section_vars = line[1:-1].endswith(":vars")
                continue
            if section_vars:
                key, sep, value = line.partition("=")
                if sep:
                    self.define(key.strip(), value.strip())  # :vars values are always strings
                continue
            toks = tokens(line)
            for t in (toks or [])[1:]:
                if t.key is not None and t.value is not None:
                    self.define(t.key, _ini_host_value(unquote(t.value)))

    def _inventory(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        for group in data.values():
            if not isinstance(group, dict):
                continue
            self.define_all(group.get("vars"))
            hosts = group.get("hosts")
            if isinstance(hosts, dict):
                for hv in hosts.values():
                    self.define_all(hv)
            children = group.get("children")
            if isinstance(children, dict):
                self._inventory(children)

    def _tasks(self, kind: FileKind, data: Any) -> None:
        for play in plays(data):
            self.define_all(play.get("vars"))
            if "tags" in play:
                self.uses_tags = True
        for role in iter_role_entries(data):
            self.define_all(role.get("vars"))
            if "tags" in role:
                self.uses_tags = True
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and "tags" in entry:
                    self.uses_tags = True
        for task, _env in iter_tasks(data, kind):
            if "tags" in task:
                self.uses_tags = True
            self.define_all(task.get("vars"))
            reg = task.get("register")
            if isinstance(reg, str):
                self.registered.add(reg)
            act = task_action(task)
            if isinstance(act, Action) and act.name in SET_FACT:
                value = task.get(act.key)
                if isinstance(value, dict):
                    for k, v in value.items():
                        if k != "cacheable":
                            self.define(k, v)
                elif isinstance(value, str):
                    for t in tokens(value) or []:
                        if t.key and t.value is not None and t.key != "cacheable":
                            self.define(t.key, unquote(t.value))

    def build(self) -> RepoFacts:
        return RepoFacts(
            var_types={k: sorted(v) for k, v in sorted(self.var_types.items())},
            registered=sorted(self.registered),
            dict_template_vars=sorted(self.dict_template_vars),
            roles_with_handlers=sorted(self.roles_with_handlers),
            uses_tags=self.uses_tags,
        )


def _ini_host_value(value: str) -> Any:
    """Host-line INI variables are read as Python literals when they are one (Ansible does this)."""
    try:
        return ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return value


@dataclass(frozen=True)
class Facts:
    """Immutable view of ``RepoFacts`` for rules."""

    var_types: Mapping[str, frozenset[str]] = field(default_factory=dict)
    registered: frozenset[str] = frozenset()
    dict_template_vars: frozenset[str] = frozenset()
    roles_with_handlers: frozenset[str] = frozenset()
    uses_tags: bool = False
    key: str = ""

    @classmethod
    def of(cls, facts: RepoFacts | None) -> Facts:
        if facts is None:
            return cls()
        raw = facts.model_dump(mode="json")
        return cls(
            var_types={k: frozenset(v) for k, v in facts.var_types.items()},
            registered=frozenset(facts.registered),
            dict_template_vars=frozenset(facts.dict_template_vars),
            roles_with_handlers=frozenset(facts.roles_with_handlers),
            uses_tags=facts.uses_tags,
            key=hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16],
        )

    def types_of(self, name: str) -> frozenset[str]:
        if name in self.registered:
            return self.var_types.get(name, frozenset()) | {"registered"}
        return self.var_types.get(name, frozenset())


def facts_from_files(files: Iterable[tuple[str, FileKind, Any, str]]) -> RepoFacts:
    """(path, kind, data, text) of every file -> facts. ``data`` may be None for text files."""
    b = FactsBuilder()
    for path, kind, data, text in files:
        b.add_path(path)
        if kind == FileKind.INI_INVENTORY:
            b.add_ini_inventory(text)
        elif data is not None:
            b.add_data(path, kind, data)
    return b.build()
