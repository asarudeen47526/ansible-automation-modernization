"""R4 (T1, optional): ``with_items:`` -> ``loop:`` with ``| flatten(levels=1)``.

``with_items`` flattens one level, ``loop`` does not; adding ``flatten(levels=1)`` keeps the
same items. Converted only when that is certain:

* ``with_items: "{{ expr }}"``                    -> ``loop: "{{ expr | flatten(levels=1) }}"``
* a literal list whose items are not lists/templates -> ``loop:`` with the same list
* anything else (bare variable, mixed text, nested or templated items, existing ``loop``) -> T2
"""

from __future__ import annotations

import re
from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import Mutator, RenameKey, RenameKeyAndSet
from .ansible import is_templated, iter_tasks, line_of
from .base import Rule, RuleContext

_WHOLE_EXPR = re.compile(r"\s*\{\{\s*(.+?)\s*\}\}\s*", re.S)
_SIMPLE_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*|\[[^\[\]]+\])*")


def loop_expression(value: str) -> str | None:
    m = _WHOLE_EXPR.fullmatch(value)
    if not m:
        return None
    expr = m.group(1)
    if "{{" in expr or "}}" in expr or "{%" in expr:
        return None
    inner = expr if _SIMPLE_PATH.fullmatch(expr) else f"({expr})"
    return "{{ " + inner + " | flatten(levels=1) }}"


class R4Loop(Rule):
    id = "R4"
    title = "with_items -> loop with flatten(levels=1)"
    tier = Tier.T1
    source = "Ansible docs: Migrating from with_X to loop (with_items -> loop + flatten(levels=1))"
    applies_to = TASK_FILE_KINDS
    optional = True

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, env in iter_tasks(tree, ctx.kind):
            if "with_items" not in task:
                continue
            line = line_of(task, "with_items")
            if "loop" in task:
                out.append(self.finding(ctx, line, "Task has both with_items and loop.", Tier.T2))
                continue
            value = task["with_items"]
            if isinstance(value, str):
                expr = loop_expression(value)
                if expr is None:
                    out.append(
                        self.finding(
                            ctx,
                            line,
                            "with_items value is not a single '{{ expression }}' "
                            "(bare variables iterate as a literal string); convert manually.",
                            Tier.T2,
                        )
                    )
                    continue
                f = self.change(
                    ctx,
                    mut,
                    [RenameKeyAndSet(task, "with_items", "loop", expr)],
                    line,
                    "with_items -> loop",
                    sensitive=env.no_log,
                )
            elif isinstance(value, list) and all(not isinstance(i, list) and not is_templated(i) for i in value):
                f = self.change(ctx, mut, [RenameKey(task, "with_items", "loop")], line, "with_items -> loop")
            else:
                out.append(
                    self.finding(
                        ctx, line, "with_items list has nested lists or templated items; convert manually.", Tier.T2
                    )
                )
                continue
            if f:
                out.append(f)
        return out
