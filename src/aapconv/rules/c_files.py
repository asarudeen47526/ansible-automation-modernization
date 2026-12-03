"""Files other than playbooks: ansible.cfg (C211-01, C211-06, C211-12), CI scripts (B210-03, C215-02),
EE build files (C211-05, C212-04, C214-03) and inventory variable names (C216-02).

All report only.
"""

from __future__ import annotations

import configparser
import re
from typing import Any

from ..models import FileKind, Finding, Tier
from ..yamlio import Mutator
from .ansible import line_of
from .base import Rule, RuleContext
from .kv import tokens

BOOL_WORDS = frozenset({"y", "yes", "on", "1", "true", "t", "n", "no", "off", "0", "false", "f"})
CORE_SECTIONS = frozenset(
    {"defaults", "privilege_escalation", "galaxy", "inventory", "persistent_connection", "colors", "diff", "selinux"}
)


def _cfg(text: str | None) -> tuple[configparser.ConfigParser, dict[tuple[str, str], int]] | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False, inline_comment_prefixes=(";",))
    try:
        parser.read_string(text or "")
    except configparser.Error:
        return None
    lines: dict[tuple[str, str], int] = {}
    section = ""
    for i, raw in enumerate((text or "").splitlines(), 1):
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].strip()
        elif s and not s.startswith(("#", ";")) and ("=" in s or ":" in s):
            key = re.split(r"[=:]", s, maxsplit=1)[0].strip().lower()
            lines.setdefault((section, key), i)
    return parser, lines


class C211_01Jinja2Native(Rule):
    id = "C211-01"
    title = "jinja2_native no longer affects the template module"
    tier = Tier.T2
    source = "ansible-core 2.11 porting guide > Playbook"
    applies_to = frozenset({FileKind.CONFIG})
    covers = ("C211-01",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        parsed = _cfg(text)
        if parsed is None:
            return []
        parser, lines = parsed
        value = parser.get("defaults", "jinja2_native", fallback=None)
        if value is not None and value.strip().lower() in ("y", "yes", "on", "1", "true", "t"):
            return [
                self.finding(
                    ctx,
                    lines.get(("defaults", "jinja2_native"), 1),
                    "jinja2_native is on: the "
                    "template module now always returns strings. Where native types were relied on, "
                    "use lookup('template', ..., jinja2_native=true).",
                )
            ]
        return []


class C211_06ConfigChoices(Rule):
    id = "C211-06"
    title = "ansible.cfg values are validated"
    tier = Tier.T2
    source = "ansible-core 2.11 porting guide > Other; ansible/config/base.yml of the target ansible-core"
    applies_to = frozenset({FileKind.CONFIG})
    covers = ("C211-06",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        parsed = _cfg(text)
        if parsed is None:
            return [self.finding(ctx, 1, "ansible.cfg cannot be parsed.")]
        parser, lines = parsed
        defs = ctx.routing.config
        if not defs:
            return [
                self.finding(
                    ctx,
                    1,
                    "The routing snapshot has no ansible.cfg definitions; settings were not "
                    "validated (rebuild the snapshot with aapconv 2.1+).",
                    Tier.INFO,
                )
            ]
        out: list[Finding] = []
        for section in parser.sections():
            for key, value in parser.items(section, raw=True):
                line = lines.get((section, key), 1)
                d = defs.get(f"{section}.{key}")
                if d is None:
                    if section == "defaults":
                        out.append(
                            self.finding(
                                ctx,
                                line,
                                f"[{section}] {key} is not an ansible-core 2.16 setting "
                                "(removed, or a plugin option); check it.",
                                Tier.INFO,
                            )
                        )
                    continue
                problem = _invalid(str(d.get("type") or "string"), d.get("choices"), value.strip())
                if problem:
                    out.append(
                        self.finding(
                            ctx,
                            line,
                            f"[{section}] {key} = {value.strip()}: {problem}; 2.16 "
                            "rejects invalid values. Set a valid one.",
                        )
                    )
        return out


_TRUE = frozenset({"y", "yes", "on", "1", "true", "t"})


class C211_12SharedCache(Rule):
    id = "C211-12"
    title = "Inventory cache and fact cache share a backend"
    tier = Tier.INFO
    source = "ansible-core 2.11 porting guide > Plugins"
    applies_to = frozenset({FileKind.CONFIG})
    covers = ("C211-12",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        parsed = _cfg(text)
        if parsed is None:
            return []
        parser, lines = parsed
        facts = parser.get("defaults", "fact_caching", fallback="memory").strip()
        if parser.get("inventory", "cache", fallback="").strip().lower() not in _TRUE or facts == "memory":
            return []
        inv = parser.get("inventory", "cache_plugin", fallback=facts).strip()
        if inv.rsplit(".", 1)[-1] != facts.rsplit(".", 1)[-1]:
            return []
        same_place = parser.get("inventory", "cache_connection", fallback=None) in (
            None,
            parser.get("defaults", "fact_caching_connection", fallback=None),
        )
        if not same_place:
            return []
        return [
            self.finding(
                ctx,
                lines.get(("inventory", "cache"), 1),
                f"inventory cache and fact cache both use "
                f"'{facts}' at the same location; since 2.11 an inventory cache flush() clears the whole "
                "backend, facts included. Use separate cache backends or locations.",
            )
        ]


def _invalid(kind: str, choices: list[str] | None, value: str) -> str | None:
    if value.startswith(("$", "{{")) or not value:
        return None
    if kind in ("boolean", "bool"):
        return None if value.lower() in BOOL_WORDS else "not a boolean"
    if kind in ("integer", "int"):
        try:
            int(value)
        except ValueError:
            return "not an integer"
        return None
    if kind == "float":
        try:
            float(value)
        except ValueError:
            return "not a number"
        return None
    if choices:
        items = [v.strip() for v in value.split(",")] if kind == "list" else [value]
        bad = [v for v in items if v and v not in choices]
        if bad:
            return f"not one of {', '.join(choices)}"
    return None


class B210_03GalaxyLogin(Rule):
    id = "B210-03"
    title = "ansible-galaxy login removed"
    tier = Tier.T2
    source = "ansible-base 2.10 porting guide > Command Line"
    applies_to = frozenset({FileKind.SCRIPT})
    covers = ("B210-03",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return [
            self.finding(
                ctx, i, "'ansible-galaxy login' was removed; use a token file (~/.ansible/galaxy_token) or --token."
            )
            for i, line in enumerate((text or "").splitlines(), 1)
            if re.search(r"ansible-galaxy\s+(?:role\s+)?login\b", line)
        ]


class C215_02GalaxySearch(Rule):
    id = "C215-02"
    title = "ansible-galaxy search returns 0 when nothing is found"
    tier = Tier.T2
    source = "ansible-core 2.15 porting guide > Command Line"
    applies_to = frozenset({FileKind.SCRIPT})
    covers = ("C215-02",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return [
            self.finding(
                ctx,
                i,
                "'ansible-galaxy search' returns 0 (not 1) with empty output when nothing is "
                "found; check how the script tests the result.",
            )
            for i, line in enumerate((text or "").splitlines(), 1)
            if re.search(r"ansible-galaxy\s+(?:role\s+)?search\b", line)
        ]


class C211_05EEBuild(Rule):
    id = "C211-05"
    title = "Execution environment build requirements"
    tier = Tier.INFO
    source = "ansible-core 2.11, 2.12 and 2.14 porting guides > Command Line / Other"
    applies_to = frozenset({FileKind.EE})
    covers = ("C211-05", "C212-04", "C214-03")

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return [
            self.finding(
                ctx,
                1,
                "EE build: uninstall ansible/ansible-base before installing ansible-core with "
                "pip; ansible-galaxy now uses resolvelib.",
                cid="C211-05",
            ),
            self.finding(
                ctx,
                1,
                "EE build: ansible-vault needs the 'cryptography' library (PyCrypto support was dropped).",
                cid="C212-04",
            ),
            self.finding(
                ctx,
                1,
                "EE build: the 2.16 controller needs Python 3.10-3.12 and a UTF-8 locale (LC_ALL / LANG).",
                cid="C214-03",
            ),
        ]


_VALID_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RESERVED = frozenset({"true", "True", "false", "False", "none", "None", "not"})
_INVENTORY_VARS_PATH = re.compile(r"(?:^|/)(?:group_vars|host_vars)/")


def _bad_name(name: Any) -> bool:
    return not isinstance(name, str) or not _VALID_VAR.fullmatch(name) or name in RESERVED


class C216_02InventoryVarNames(Rule):
    id = "C216-02"
    title = "Invalid inventory variable names"
    tier = Tier.T2
    source = "ansible-core 2.16 porting guide > Deprecated > Invalid inventory variables"
    applies_to = frozenset({FileKind.VARS, FileKind.INVENTORY, FileKind.INI_INVENTORY})
    covers = ("C216-02",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        if ctx.kind == FileKind.INI_INVENTORY:
            return self._ini(ctx, text or "")
        if ctx.kind == FileKind.VARS and not _INVENTORY_VARS_PATH.search(ctx.path):
            return []
        out: list[Finding] = []
        for mapping in self._var_mappings(tree, ctx.kind):
            for k in mapping:
                if _bad_name(k):
                    out.append(
                        self.finding(
                            ctx,
                            line_of(mapping, k),
                            f"inventory variable '{k}' is not a valid name; rename it and every reference to it.",
                        )
                    )
        return out

    def _var_mappings(self, data: Any, kind: FileKind) -> list[Any]:
        if kind == FileKind.VARS:
            return [data] if isinstance(data, dict) else []
        out: list[Any] = []

        def walk(groups: Any) -> None:
            if not isinstance(groups, dict):
                return
            for g in groups.values():
                if not isinstance(g, dict):
                    continue
                if isinstance(g.get("vars"), dict):
                    out.append(g["vars"])
                if isinstance(g.get("hosts"), dict):
                    out.extend(h for h in g["hosts"].values() if isinstance(h, dict))
                walk(g.get("children"))

        walk(data)
        return out

    def _ini(self, ctx: RuleContext, text: str) -> list[Finding]:
        out: list[Finding] = []
        in_vars = False
        for i, raw in enumerate(text.splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_vars = line[1:-1].endswith(":vars")
                continue
            names: list[str] = []
            if in_vars:
                key, sep, _ = line.partition("=")
                if sep:
                    names.append(key.strip())
            else:
                for t in (tokens(line) or [])[1:]:
                    if t.key is not None:
                        names.append(t.key)
                    elif "=" in t.text:
                        names.append(t.text.split("=", 1)[0])
            for n in names:
                if _bad_name(n):
                    out.append(
                        self.finding(
                            ctx,
                            i,
                            f"inventory variable '{n}' is not a valid name; rename it and every reference to it.",
                        )
                    )
        return out
