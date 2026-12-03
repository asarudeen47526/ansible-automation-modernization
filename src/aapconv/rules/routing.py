"""ansible-core routing table: the only source of module names.

Builtin modules are the files shipped in ``ansible/modules`` of the target ansible-core;
builtin lookups, filters and tests come from ``ansible/plugins/{lookup,filter,test}``, and the
``ansible.cfg`` setting definitions (types and choices) from ``ansible/config/base.yml``.
Redirects, deprecations and tombstones come from ``ansible/config/ansible_builtin_runtime.yml``
and, when collection paths are given, from each collection's ``meta/runtime.yml`` (so a
redirect that points at a module the collection later removed is reported, not converted).

Loading does I/O and happens once, before any rule runs. Rules only call ``resolve()``.
A snapshot (``to_snapshot``/``from_snapshot``) pins the exact table and its SHA-256,
which is recorded in every certificate.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

BUILTIN = "ansible.builtin"
LEGACY = "ansible.legacy"
PLUGIN_TYPES = ("lookup", "filter", "test")


class Kind(StrEnum):
    BUILTIN = "builtin"
    REDIRECT = "redirect"
    COLLECTION = "collection"  # FQCN in a collection whose routing is not loaded
    TOMBSTONE = "tombstone"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Resolution:
    kind: Kind
    fqcn: str | None = None
    deprecated: str | None = None
    removed: str | None = None
    chain: tuple[str, ...] = field(default_factory=tuple)


def _describe(entry: Mapping[str, Any], verb: str) -> str:
    parts = [verb]
    if entry.get("removal_version"):
        parts.append(f"in version {entry['removal_version']}")
    if entry.get("removal_date"):
        parts.append(f"on {entry['removal_date']}")
    text = " ".join(parts)
    if entry.get("warning_text"):
        text += f": {str(entry['warning_text']).strip().rstrip('.')}"
    return text


class RoutingTable:
    def __init__(
        self,
        builtin_modules: Iterable[str],
        builtin_routing: Mapping[str, Mapping[str, Any]],
        collection_routing: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
        source: str = "unknown",
        ansible_core_version: str | None = None,
        builtin_plugins: Mapping[str, Iterable[str]] | None = None,
        plugin_routing: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
        config: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.builtin_plugins = {t: frozenset((builtin_plugins or {}).get(t, ())) for t in PLUGIN_TYPES}
        self.plugin_routing = {
            t: {str(k): dict(v or {}) for k, v in ((plugin_routing or {}).get(t) or {}).items()} for t in PLUGIN_TYPES
        }
        self.config = {str(k): dict(v) for k, v in (config or {}).items()}
        self.builtin_modules = frozenset(builtin_modules)
        self.builtin_routing = {str(k): dict(v or {}) for k, v in builtin_routing.items()}
        self.collection_routing = {
            str(c): {str(k): dict(v or {}) for k, v in mods.items()} for c, mods in (collection_routing or {}).items()
        }
        self.source = source
        self.ansible_core_version = ansible_core_version
        self.sha256 = hashlib.sha256(self._canonical().encode()).hexdigest()

    # ---------------------------------------------------------------- loading
    @classmethod
    def from_ansible_core(cls, core_dir: Path, collections_paths: Iterable[Path] = ()) -> RoutingTable:
        runtime = core_dir / "config" / "ansible_builtin_runtime.yml"
        modules_dir = core_dir / "modules"
        if not runtime.is_file() or not modules_dir.is_dir():
            raise FileNotFoundError(f"{core_dir} does not look like an ansible-core package (ansible/)")
        data = yaml.safe_load(runtime.read_text(encoding="utf-8")) or {}
        routing = (data.get("plugin_routing") or {}).get("modules") or {}
        builtin = sorted(
            p.stem for p in modules_dir.iterdir() if p.suffix in (".py", ".ps1") and not p.stem.startswith("_")
        )
        plugin_routing = {t: (data.get("plugin_routing") or {}).get(t) or {} for t in PLUGIN_TYPES}
        version = None
        release = core_dir / "release.py"
        if release.is_file():
            for line in release.read_text(encoding="utf-8").splitlines():
                if line.startswith("__version__"):
                    version = line.split("=", 1)[1].strip().strip("'\"")
        return cls(
            builtin,
            routing,
            _collection_routing(collections_paths),
            str(runtime),
            version,
            {t: _builtin_plugins(core_dir / "plugins" / t, t) for t in PLUGIN_TYPES},
            plugin_routing,
            _config_definitions(core_dir / "config" / "base.yml"),
        )

    @classmethod
    def discover(cls, collections_paths: Iterable[Path] = ()) -> RoutingTable:
        spec = importlib.util.find_spec("ansible")
        if spec is None or not spec.submodule_search_locations:
            raise FileNotFoundError(
                "ansible-core is not installed. Install ansible-core 2.16, set routing.ansible_core_path, "
                "or use a snapshot (aapconv routing snapshot)."
            )
        return cls.from_ansible_core(Path(next(iter(spec.submodule_search_locations))), collections_paths)

    @classmethod
    def from_snapshot(cls, path: Path) -> RoutingTable:
        raw = json.loads(path.read_text(encoding="utf-8"))
        table = cls(
            raw["builtin_modules"],
            raw["builtin_routing"],
            raw.get("collection_routing") or {},
            raw.get("source", str(path)),
            raw.get("ansible_core_version"),
            raw.get("builtin_plugins") or {},
            raw.get("plugin_routing") or {},
            raw.get("config") or {},
        )
        expected = raw.get("sha256")
        if expected and expected != table.sha256:
            raise ValueError(f"Routing snapshot {path} is corrupt: checksum mismatch.")
        return table

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "ansible_core_version": self.ansible_core_version,
            "sha256": self.sha256,
            **json.loads(self._canonical()),
        }

    def _canonical(self) -> str:
        return json.dumps(
            {
                "builtin_modules": sorted(self.builtin_modules),
                "builtin_routing": self.builtin_routing,
                "collection_routing": self.collection_routing,
                "builtin_plugins": {t: sorted(v) for t, v in self.builtin_plugins.items()},
                "plugin_routing": self.plugin_routing,
                "config": self.config,
            },
            sort_keys=True,
        )

    # ---------------------------------------------------------------- resolving
    def resolve_plugin(self, plugin_type: str, name: str) -> Resolution:
        """A lookup, filter or test name. Builtin names are not routed; others follow the
        ``plugin_routing`` of the target ansible-core (no collection routing for plugins)."""
        if "." in name:
            parts = name.split(".")
            coll = ".".join(parts[:2])
            if coll in (BUILTIN, LEGACY) and len(parts) > 2:
                return self.resolve_plugin(plugin_type, ".".join(parts[2:]))
            return Resolution(Kind.COLLECTION, name, None, None, (name,))
        entry = self.plugin_routing.get(plugin_type, {}).get(name)
        if entry:
            if "tombstone" in entry:
                return Resolution(Kind.TOMBSTONE, None, None, _describe(entry["tombstone"], "removed"), (name,))
            deprecated = _describe(entry["deprecation"], "deprecated") if "deprecation" in entry else None
            target = str(entry.get("redirect") or "")
            if target.startswith(f"{BUILTIN}."):
                return Resolution(Kind.BUILTIN, target, deprecated, None, (name, target))
            if target:
                return Resolution(Kind.REDIRECT, target, deprecated, None, (name, target))
        if name in self.builtin_plugins.get(plugin_type, frozenset()):
            return Resolution(Kind.BUILTIN, f"{BUILTIN}.{name}", None, None, (name,))
        return Resolution(Kind.UNKNOWN, None, None, None, (name,))

    def resolve(self, name: str) -> Resolution:
        return self._resolve_short(name, None, (name,)) if "." not in name else self._follow(name, None, (name,))

    def _resolve_short(self, name: str, deprecated: str | None, chain: tuple[str, ...]) -> Resolution:
        entry = self.builtin_routing.get(name)
        if entry:
            if "tombstone" in entry:
                return Resolution(Kind.TOMBSTONE, None, deprecated, _describe(entry["tombstone"], "removed"), chain)
            if "deprecation" in entry:
                deprecated = _describe(entry["deprecation"], "deprecated")
            if entry.get("redirect"):
                target = str(entry["redirect"])
                return self._follow(target, deprecated, (*chain, target))
        if name in self.builtin_modules:
            return Resolution(Kind.BUILTIN, f"{BUILTIN}.{name}", deprecated, None, chain)
        return Resolution(Kind.UNKNOWN, None, deprecated, None, chain)

    def _follow(self, fqcn: str, deprecated: str | None, chain: tuple[str, ...]) -> Resolution:
        if len(chain) > 10:
            return Resolution(Kind.UNKNOWN, None, deprecated, "redirect loop in routing table", chain)
        parts = fqcn.split(".")
        if len(parts) < 3:
            return Resolution(Kind.UNKNOWN, None, deprecated, None, chain)
        collection, short = ".".join(parts[:2]), ".".join(parts[2:])
        if collection in (BUILTIN, LEGACY):
            res = self._resolve_short(short, deprecated, chain)
            return res
        routing = self.collection_routing.get(collection)
        if routing is None:
            return Resolution(Kind.REDIRECT if len(chain) > 1 else Kind.COLLECTION, fqcn, deprecated, None, chain)
        entry = routing.get(short) or {}
        if "tombstone" in entry:
            return Resolution(Kind.TOMBSTONE, None, deprecated, _describe(entry["tombstone"], "removed"), chain)
        if "deprecation" in entry:
            deprecated = deprecated or _describe(entry["deprecation"], "deprecated")
        if entry.get("redirect"):
            target = str(entry["redirect"])
            return self._follow(target, deprecated, (*chain, target))
        return Resolution(Kind.REDIRECT if len(chain) > 1 else Kind.COLLECTION, fqcn, deprecated, None, chain)


def _collection_routing(paths: Iterable[Path]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for base in paths:
        root = base / "ansible_collections" if (base / "ansible_collections").is_dir() else base
        if not root.is_dir():
            continue
        for ns in sorted(p for p in root.iterdir() if p.is_dir()):
            for coll in sorted(p for p in ns.iterdir() if p.is_dir()):
                runtime = coll / "meta" / "runtime.yml"
                name = f"{ns.name}.{coll.name}"
                if name in out or not runtime.is_file():
                    continue
                data = yaml.safe_load(runtime.read_text(encoding="utf-8")) or {}
                out[name] = (data.get("plugin_routing") or {}).get("modules") or {}
    return out


def _builtin_plugins(directory: Path, plugin_type: str) -> list[str]:
    """Names of the builtin plugins of one type, read from files only (nothing is imported)."""
    if not directory.is_dir():
        return []
    names: set[str] = set()
    method = "filters" if plugin_type == "filter" else "tests"
    for p in directory.iterdir():
        if p.name.startswith("_"):
            continue
        if plugin_type == "lookup":
            if p.suffix == ".py":
                names.add(p.stem)
        elif p.suffix in (".yml", ".yaml"):
            names.add(p.stem)
        elif p.suffix == ".py":
            names.update(_plugin_map_keys(p.read_text(encoding="utf-8"), method))
    return sorted(names)


def _plugin_map_keys(source: str, method: str) -> set[str]:
    """Keys of the dict literal returned by ``FilterModule.filters()`` / ``TestModule.tests()``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == method:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Dict):
                    out.update(
                        k.value for k in sub.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    )
    return out


def _config_definitions(base_yml: Path) -> dict[str, dict[str, Any]]:
    """``section.key`` -> {name, type, choices} for every ansible.cfg setting of ansible-core."""
    if not base_yml.is_file():
        return {}
    data = yaml.safe_load(base_yml.read_text(encoding="utf-8")) or {}
    out: dict[str, dict[str, Any]] = {}
    for name, entry in sorted(data.items()):
        if not isinstance(entry, dict):
            continue
        raw = entry.get("choices")
        choices = sorted(str(c) for c in raw) if isinstance(raw, (dict, list)) else None
        for ini in entry.get("ini") or []:
            if isinstance(ini, dict) and ini.get("section") and ini.get("key"):
                out[f"{ini['section']}.{ini['key']}"] = {
                    "name": str(name),
                    "type": str(entry.get("type") or "string"),
                    "choices": choices,
                }
    return out
