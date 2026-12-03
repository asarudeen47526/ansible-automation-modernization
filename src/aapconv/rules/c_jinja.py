"""Jinja rules: B210-09, C213-03 (fixes); C213-01, C213-02, C212-13, C212-14, C214-02, C216-06,
C216-07 (flags); COL-03 (filters, tests and lookups that moved to collections).

They look at every string of a playbook, task or variable file. Conditionals (``when`` and
friends, assert ``that``) are bare expressions; everything else is a template.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from jinja2 import nodes

from ..models import TASK_FILE_KINDS, FileKind, Finding, Tier
from ..yamlio import Mutator, Op, SetItem, SetScalar
from .ansible import CONDITIONAL_KEYS, line_of
from .base import Rule, RuleContext
from .jinja import PLAIN_REF, const_arg, is_templated, kwarg_names, parse_any, plugin_uses, template_blocks
from .routing import Kind

JINJA_KINDS = TASK_FILE_KINDS | {FileKind.VARS, FileKind.INVENTORY}
COND_KEYS = frozenset(CONDITIONAL_KEYS) | {"that"}

# Python libraries that well-known collection plugins need in the EE (advisory, COL-03).
PLUGIN_PYTHON_LIBS = {
    "json_query": "jmespath",
    "ipaddr": "netaddr",
    "ipv4": "netaddr",
    "ipv6": "netaddr",
    "ipwrap": "netaddr",
    "ipsubnet": "netaddr",
    "nthhost": "netaddr",
    "next_nth_usable": "netaddr",
    "network_in_usable": "netaddr",
    "hwaddr": "netaddr",
    "macaddr": "netaddr",
    "hashi_vault": "hvac",
}


@dataclass(frozen=True)
class Slot:
    container: Any
    key: Any
    index: int | None
    value: str
    conditional: bool
    line: int

    def set(self, new: str) -> Op:
        if self.index is not None:
            return SetItem(self.container, self.index, new)
        return SetScalar(self.container, self.key, new)


def _item_line(seq: Any, i: int, fallback: int) -> int:
    lc = getattr(seq, "lc", None)
    data = getattr(lc, "data", None) if lc is not None else None
    if data and i in data:
        return int(data[i][0]) + 1
    return fallback


def string_slots(node: Any, conditional: bool = False, line: int = 0) -> Iterator[Slot]:
    if isinstance(node, dict):
        for k, v in node.items():
            cond = conditional or (isinstance(k, str) and k in COND_KEYS)
            here = line_of(node, k) or line
            if isinstance(v, str):
                yield Slot(node, k, None, v, cond, here)
            else:
                yield from string_slots(v, cond, here)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            here = _item_line(node, i, line)
            if isinstance(v, str):
                yield Slot(node, None, i, v, conditional, here)
            else:
                yield from string_slots(v, conditional, here)


def _parsed(slot: Slot) -> nodes.Template | None:
    if not slot.conditional and not is_templated(slot.value):
        return None
    return parse_any(slot.value, slot.conditional)


class _JinjaRule(Rule):
    applies_to = JINJA_KINDS

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for slot in list(string_slots(tree)):
            parsed = _parsed(slot)
            if parsed is not None:
                out.extend(self.check(slot, parsed, ctx, mut))
        return out

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        raise NotImplementedError


class B210_09LookupCase(_JinjaRule):
    id = "B210-09"
    title = "Lower-case lookup()/query() plugin names"
    tier = Tier.T1
    source = "ansible-base 2.10 porting guide > Lookup plugin names case-sensitivity"
    covers = ("B210-09",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        wrong = sorted({u.name for u in plugin_uses(tree) if u.kind == "lookup" and u.name != u.name.lower()})
        if not wrong:
            return []
        new = slot.value
        for name in wrong:
            lower = name.lower()
            if ctx.routing.resolve_plugin("lookup", lower).kind == Kind.UNKNOWN:
                return [
                    self.finding(
                        ctx,
                        slot.line,
                        f"lookup '{name}': no lookup '{lower}' in ansible-core 2.16; fix the name by hand.",
                        Tier.T2,
                    )
                ]
            pattern = re.compile(r"\b(lookup|query|q)(\(\s*)(['\"])" + re.escape(name) + r"\3")
            new, count = pattern.subn(r"\g<1>\g<2>\g<3>" + lower.replace("\\", "\\\\") + r"\g<3>", new)
            if not count:
                return [self.finding(ctx, slot.line, f"lookup '{name}' could not be located; fix by hand.", Tier.T2)]
        f = self.change(ctx, mut, [slot.set(new)], slot.line, "lower-case lookup name")
        return [f] if f else []


_FINALIZE = re.compile(r"finalize\(\s*(" + PLAIN_REF.pattern + r")\s*\)")


class C213_03Finalize(_JinjaRule):
    id = "C213-03"
    title = "Replace finalize() in templates"
    tier = Tier.T1
    source = "ansible-core 2.13 porting guide > Playbook (finalize removed from template globals)"
    covers = ("C213-03",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        if "finalize(" not in slot.value:
            return []
        blocks = template_blocks(slot.value)
        if blocks is None or slot.conditional:
            return [self.finding(ctx, slot.line, "finalize() in a statement or conditional; rewrite by hand.", Tier.T2)]
        out, pos, changed = [], 0, False
        for a, b, inner in blocks:
            if "finalize(" not in inner:
                continue
            m = _FINALIZE.fullmatch(inner)
            if not m:
                return [self.finding(ctx, slot.line, "finalize() on an expression; rewrite by hand.", Tier.T2)]
            ref = m.group(1)
            out.append(slot.value[pos:a] + "{{ " + f"{ref} if {ref} is not none" + " }}")
            pos, changed = b, True
        if not changed:
            return [self.finding(ctx, slot.line, "finalize() outside a {{ }} block; rewrite by hand.", Tier.T2)]
        out.append(slot.value[pos:])
        f = self.change(ctx, mut, [slot.set("".join(out))], slot.line, "finalize(x) -> x if x is not none")
        return [f] if f else []


# 'literal [op] {{' or '}} [op] literal' where the literal is a list/dict (concatenation) or the
# whole value is number-operator-template (arithmetic).
_OUTSIDE_CONCAT = re.compile(r"[\]\}]\s*\+\s*\{\{|\}\}\s*\+\s*[\[\{]")
_OUTSIDE_ARITH = re.compile(
    r"^\s*-?\d+(\.\d+)?\s+[+\-*/]\s+\{\{.*\}\}\s*$|^\s*\{\{.*\}\}\s+[+\-*/]\s+-?\d+(\.\d+)?\s*$"
)


class C213_01OutsideArithmetic(_JinjaRule):
    id = "C213-01"
    title = "Arithmetic or concatenation outside {{ }}"
    tier = Tier.T2
    source = "ansible-core 2.13 porting guide > Playbook"
    covers = ("C213-01",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        v = slot.value
        if slot.conditional or "{{" not in v:
            return []
        blocks = template_blocks(v)
        if blocks and len(blocks) == 1 and (_OUTSIDE_CONCAT.search(v) or _OUTSIDE_ARITH.match(v)):
            return [
                self.finding(
                    ctx,
                    slot.line,
                    f"'{v.strip()}': the operator outside {{{{ }}}} is no longer "
                    "evaluated; move the whole expression inside one block.",
                )
            ]
        if blocks and len(blocks) > 1 and _OUTSIDE_CONCAT.search(v):
            return [
                self.finding(
                    ctx,
                    slot.line,
                    f"'{v.strip()}': list/dict concatenation outside {{{{ }}}}; "
                    "move the whole expression inside one block.",
                )
            ]
        return []


class C213_02ReprUndefined(_JinjaRule):
    id = "C213-02"
    title = "repr of undefined variables changed"
    tier = Tier.INFO
    source = "ansible-core 2.13 porting guide > Playbook"
    covers = ("C213-02",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        for u in plugin_uses(tree):
            if u.kind == "filter" and u.name == "format" and isinstance(u.node, nodes.Filter):
                base = u.node.node
                if isinstance(base, nodes.Const) and isinstance(base.value, str) and "%r" in base.value:
                    return [
                        self.finding(
                            ctx, slot.line, "'%r'|format(): the repr of an undefined variable changed in 2.13."
                        )
                    ]
        return []


SET_FILTERS = frozenset({"intersect", "difference", "symmetric_difference", "union"})


class C212_13SetFilters(_JinjaRule):
    id = "C212-13"
    title = "Set-theory filters are case-sensitive"
    tier = Tier.T2
    source = "ansible-core 2.12 porting guide > Plugins"
    covers = ("C212-13",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        out = []
        for u in plugin_uses(tree):
            if u.kind == "filter" and u.name.removeprefix("ansible.builtin.") in SET_FILTERS:
                node = u.node
                if isinstance(node, nodes.Filter) and "case_sensitive" not in kwarg_names(node):
                    out.append(
                        self.finding(
                            ctx,
                            slot.line,
                            f"'{u.name}' is case-sensitive since 2.12; add "
                            "case_sensitive=False where the old result is needed.",
                        )
                    )
        return out


class C212_14PasswordHash(_JinjaRule):
    id = "C212-14"
    title = "password_hash bcrypt default format changed"
    tier = Tier.T2
    source = "ansible-core 2.12 porting guide > Plugins"
    covers = ("C212-14",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        out = []
        for u in plugin_uses(tree):
            node = u.node
            if (
                u.kind == "filter"
                and u.name.removeprefix("ansible.builtin.") == "password_hash"
                and isinstance(node, nodes.Filter)
            ):
                hashtype = const_arg(node, 0)
                if (
                    isinstance(hashtype, str)
                    and "bcrypt" in hashtype
                    and "ident" not in kwarg_names(node)
                    and (len(node.args) < 5)
                ):
                    out.append(
                        self.finding(
                            ctx,
                            slot.line,
                            f"password_hash('{hashtype}') without ident: passlib "
                            'defaults now apply ("2b"); set ident where the old format is needed.',
                        )
                    )
        return out


def _name_of(node: nodes.Node) -> str | None:
    return node.name if isinstance(node, nodes.Name) else None


class C214_02LazyDictDefined(_JinjaRule):
    id = "C214-02"
    title = "defined/undefined tests on dicts with templated values"
    tier = Tier.T3
    source = "ansible-core 2.14 porting guide > Playbook (lazy evaluation)"
    covers = ("C214-02",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        out = []
        for u in plugin_uses(tree):
            if u.kind == "test" and u.name in ("defined", "undefined") and isinstance(u.node, nodes.Test):
                name = _name_of(u.node.node)
                if name and name in ctx.facts.dict_template_vars:
                    out.append(
                        self.finding(
                            ctx,
                            slot.line,
                            f"'{name} is {u.name}': '{name}' is a dict with "
                            "templated values; since 2.14 an undefined value makes it test as "
                            "undefined. Check the intended result.",
                        )
                    )
        return out


def _structured(node: nodes.Node, ctx: RuleContext) -> bool:
    if isinstance(node, (nodes.List, nodes.Dict)):
        return True
    if isinstance(node, nodes.Const) and node.value is None:
        return True
    name = _name_of(node)
    if name:
        types = ctx.facts.types_of(name)
        return bool(types) and types <= {"list", "dict"}
    return False


class C216_06BoolOnStructured(_JinjaRule):
    id = "C216-06"
    title = "'| bool' on lists, dicts or none"
    tier = Tier.T2
    source = "ansible-core 2.16 porting guide > Deprecated > Invalid bool filter values"
    covers = ("C216-06",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        return [
            self.finding(
                ctx,
                slot.line,
                "'| bool' on a list, dict or none is deprecated; use an explicit test such as '| length > 0'.",
            )
            for u in plugin_uses(tree)
            if u.kind == "filter"
            and u.name.removeprefix("ansible.builtin.") == "bool"
            and isinstance(u.node, nodes.Filter)
            and u.node.node is not None
            and _structured(u.node.node, ctx)
        ]


class C216_07FromYamlStructured(_JinjaRule):
    id = "C216-07"
    title = "from_yaml on structured data"
    tier = Tier.T2
    source = "ansible-core 2.16 porting guide > Deprecated > from_yaml and from_yaml_all"
    covers = ("C216-07",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        return [
            self.finding(
                ctx, slot.line, f"'{u.name}' on structured data is deprecated; pass a string or drop the filter."
            )
            for u in plugin_uses(tree)
            if u.kind == "filter"
            and u.name.removeprefix("ansible.builtin.") in ("from_yaml", "from_yaml_all")
            and isinstance(u.node, nodes.Filter)
            and u.node.node is not None
            and _structured(u.node.node, ctx)
        ]


class COL03PluginCollections(_JinjaRule):
    id = "COL-03"
    title = "Filters, tests and lookups that moved to collections"
    tier = Tier.INFO
    source = "ansible-core routing table (filter, lookup and test redirects)"
    covers = ("COL-03",)

    def check(self, slot: Slot, tree: nodes.Template, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        out = []
        for u in plugin_uses(tree):
            res = ctx.routing.resolve_plugin(u.kind, u.name)
            if res.kind == Kind.REDIRECT and res.fqcn:
                coll = ".".join(res.fqcn.split(".")[:2])
                lib = PLUGIN_PYTHON_LIBS.get(u.name)
                extra = f"; the EE needs the Python library '{lib}'" if lib else ""
                out.append(
                    self.finding(
                        ctx,
                        slot.line,
                        f"{u.kind} '{u.name}' is {res.fqcn}: {coll} is added to collections/requirements.yml{extra}.",
                    )
                )
            elif res.kind == Kind.TOMBSTONE:
                out.append(self.finding(ctx, slot.line, f"{u.kind} '{u.name}' was {res.removed}.", Tier.T3))
        return out


def plugin_collections(data: Any, ctx: RuleContext) -> set[str]:
    """Collections of redirected filters, tests and lookups used in ``data`` (for R5)."""
    found: set[str] = set()
    for slot in string_slots(data):
        parsed = _parsed(slot)
        if parsed is None:
            continue
        for u in plugin_uses(parsed):
            res = ctx.routing.resolve_plugin(u.kind, u.name)
            if res.kind in (Kind.REDIRECT, Kind.COLLECTION) and res.fqcn:
                coll = ".".join(res.fqcn.split(".")[:2])
                if coll not in ("ansible.builtin", "ansible.legacy"):
                    found.add(coll)
    return found
