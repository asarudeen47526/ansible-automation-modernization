"""Conditionals: C216-09, C214-01, C212-06 (fixes), C212-10 (flag) and C211-10 (note).

Conditionals are ``when``, ``until``, ``changed_when`` and ``failed_when`` on tasks, blocks
and role entries, plus the ``that`` items of ``assert``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import DeleteKey, Mutator, Op, SetItem, SetScalar
from .ansible import CONDITIONAL_KEYS, Action, iter_role_entries, iter_tasks, line_of, task_action
from .base import Rule, RuleContext
from .jinja import PLAIN_REF, template_blocks

ASSERT = frozenset({"assert", "ansible.builtin.assert", "ansible.legacy.assert"})
JINJA_LITERALS = frozenset({"true", "false", "True", "False", "none", "None", "omit"})
# Magic variables and facts with a known non-string type.
MAGIC = frozenset(
    {
        "ansible_check_mode", "ansible_diff_mode", "ansible_play_batch", "ansible_play_hosts",
        "groups", "group_names", "hostvars", "play_hosts", "inventory_hostname",
        "inventory_hostname_short", "ansible_loop", "ansible_facts",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Cond:
    container: Any  # the mapping (value) or list (item) holding the string
    key: str | None
    index: int | None
    value: str
    label: str  # "when", "that", ...
    owner: Any  # the task/role entry mapping
    line: int

    def set(self, new: str) -> Op:
        if self.index is not None:
            return SetItem(self.container, self.index, new)
        assert self.key is not None
        return SetScalar(self.container, self.key, new)


def _from(node: Any, key: str, owner: Any) -> Iterator[Cond]:
    v = node.get(key)
    if isinstance(v, str):
        yield Cond(node, key, None, v, key, owner, line_of(node, key))
    elif isinstance(v, list):
        for i, item in enumerate(v):
            if isinstance(item, str):
                lc: Any = getattr(v, "lc", None)
                data = getattr(lc, "data", None) or {}
                line = int(data[i][0]) + 1 if i in data else line_of(node, key)
                yield Cond(v, None, i, item, key, owner, line)


def conditionals(tree: Any, ctx: RuleContext, keys: tuple[str, ...] = CONDITIONAL_KEYS) -> Iterator[Cond]:
    owners: list[Any] = [t for t, _e in iter_tasks(tree, ctx.kind)]
    owners += list(iter_role_entries(tree))
    for owner in owners:
        for key in keys:
            yield from _from(owner, key, owner)
        act = task_action(owner)
        if isinstance(act, Action) and act.name in ASSERT:
            for holder in (owner.get(act.key), owner.get("args")):
                if isinstance(holder, dict):
                    yield from _from(holder, "that", owner)


def _inside_quotes(expr: str, blocks: list[tuple[int, int, str]]) -> bool:
    """True when any {{ }} block sits inside a quoted string of the surrounding expression."""
    quote: str | None = None
    i = 0
    starts = {a: b for a, b, _ in blocks}
    while i < len(expr):
        if i in starts:
            if quote:
                return True
            i = starts[i]
            continue
        c = expr[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        i += 1
    return False


def strip_braces(expr: str) -> tuple[str | None, str | None]:
    """(new expression, None) | (None, None) when nothing to do | (None, reason) when unsure."""
    blocks = template_blocks(expr)
    if blocks is None:
        return None, "statement, comment or nested template block"
    if not blocks:
        return None, None
    if any(not PLAIN_REF.fullmatch(inner) for _a, _b, inner in blocks):
        return None, "filters, quotes or expressions inside {{ }}"
    stripped = expr.strip()
    if (
        len(blocks) == 1
        and stripped.startswith("{{")
        and stripped.endswith("}}")
        and (expr[blocks[0][0] : blocks[0][1]].strip() == stripped)
    ):
        return blocks[0][2], None
    if _inside_quotes(expr, blocks):
        return None, "{{ }} inside a quoted string"
    out, pos = [], 0
    for a, b, inner in blocks:
        out.append(expr[pos:a] + inner)
        pos = b
    out.append(expr[pos:])
    return "".join(out), None


class C216_09EmptyWhen(Rule):
    id = "C216-09"
    title = "Remove empty 'when'"
    tier = Tier.T1
    source = "ansible-core 2.16 porting guide > Deprecated > Empty conditional expressions"
    applies_to = TASK_FILE_KINDS
    covers = ("C216-09",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        owners = [t for t, _e in iter_tasks(tree, ctx.kind)] + list(iter_role_entries(tree))
        for owner in owners:
            if "when" in owner:
                v = owner["when"]
                line = line_of(owner, "when")
                if v is None or (isinstance(v, str) and not v.strip()):
                    f = self.change(ctx, mut, [DeleteKey(owner, "when")], line, "remove empty when")
                    if f:
                        out.append(f)
                elif isinstance(v, list) and any(x is None or (isinstance(x, str) and not x.strip()) for x in v):
                    out.append(self.finding(ctx, line, "'when' list has an empty item; remove it by hand.", Tier.T2))
        for c in conditionals(tree, ctx, ()):
            if not c.value.strip():
                out.append(self.finding(ctx, c.line, "assert 'that' has an empty item; remove it by hand.", Tier.T2))
        return out


class C214_01ConditionalTemplates(Rule):
    id = "C214-01"
    title = "Remove {{ }} around variables in conditionals"
    tier = Tier.T1
    source = "ansible-core 2.14 porting guide > Playbook (CVE-2023-5764)"
    applies_to = TASK_FILE_KINDS
    covers = ("C214-01",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for c in list(conditionals(tree, ctx)):
            new, reason = strip_braces(c.value)
            if reason:
                out.append(
                    self.finding(
                        ctx,
                        c.line,
                        f"'{c.label}' has a template block ({reason}); rewrite as a bare expression by hand.",
                        Tier.T2,
                    )
                )
            elif new is not None and new != c.value:
                f = self.change(ctx, mut, [c.set(new)], c.line, f"{c.label}: remove {{{{ }}}}")
                if f:
                    out.append(f)
        return out


_BARE = re.compile(r"(not\s+)?([A-Za-z_][A-Za-z0-9_]*)")
_NOOP_TYPES = frozenset({"bool", "int", "float", "list", "dict", "registered", "none"})


class C212_06BareStringBooleans(Rule):
    id = "C212-06"
    title = "Append '| bool' to bare string-boolean conditionals"
    tier = Tier.T1
    source = "ansible-core 2.12 porting guide > Deprecated (bare variables in conditionals)"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-06",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for c in list(conditionals(tree, ctx)):
            m = _BARE.fullmatch(c.value.strip())
            if not m:
                continue
            neg, name = m.group(1) or "", m.group(2)
            if name in JINJA_LITERALS or name in MAGIC or name.startswith("ansible_"):
                continue
            types = ctx.facts.types_of(name)
            if not types:
                out.append(
                    self.finding(
                        ctx,
                        c.line,
                        f"'{c.label}: {c.value.strip()}': the type of '{name}' is not defined "
                        "in this repository; a string 'false' is true since 2.12. Use '| bool' or an "
                        "explicit test.",
                        Tier.T2,
                    )
                )
            elif types <= _NOOP_TYPES:
                continue
            elif "strbool" in types and types <= {"strbool", "bool"}:
                new = f"{neg}{name} | bool"
                f = self.change(ctx, mut, [c.set(new)], c.line, f"{c.label}: append | bool")
                if f:
                    out.append(f)
            else:
                out.append(
                    self.finding(
                        ctx,
                        c.line,
                        f"'{c.label}: {c.value.strip()}': '{name}' is defined as "
                        f"{', '.join(sorted(types))}; decide the intended test by hand.",
                        Tier.T2,
                    )
                )
        return out


_HOSTNAME_BEFORE = re.compile(r"\.before\b.*\b(temporarystub|UNKNOWN)\b|\b(temporarystub|UNKNOWN)\b.*\.before\b")


class C212_10HostnameBefore(Rule):
    id = "C212-10"
    title = "hostname 'before' result changed"
    tier = Tier.T2
    source = "ansible-core 2.12 porting guide > Modules (hostname)"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-10",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return [
            self.finding(
                ctx,
                c.line,
                f"'{c.label}' compares a hostname 'before' result with \"temporarystub\" or "
                '"UNKNOWN"; since 2.12 it is "" when no hostname file exists.',
            )
            for c in conditionals(tree, ctx)
            if _HOSTNAME_BEFORE.search(c.value)
        ]


class C211_10VirtualizationFacts(Rule):
    id = "C211-10"
    title = "Virtualization facts changed"
    tier = Tier.INFO
    source = "ansible-core 2.11 porting guide > Noteworthy module changes"
    applies_to = TASK_FILE_KINDS
    covers = ("C211-10",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return [
            self.finding(
                ctx,
                c.line,
                f"'{c.label}' tests ansible_virtualization_type; on NetBSD the value is more "
                "accurate since 2.11, and virtualization_tech_guest/_host are new. Check NetBSD hosts.",
            )
            for c in conditionals(tree, ctx)
            if "ansible_virtualization_type" in c.value or "virtualization_type" in c.value
        ]
