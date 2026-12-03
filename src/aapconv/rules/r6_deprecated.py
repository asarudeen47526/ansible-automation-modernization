"""R6 (T3): modules the routing table marks deprecated or removed, and modules it does not know."""

from __future__ import annotations

from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import Mutator
from .ansible import Action, Ambiguous, iter_tasks, line_of, task_action
from .base import Rule, RuleContext
from .routing import Kind

HANDLED_ELSEWHERE = frozenset({"include"})


class R6Deprecated(Rule):
    id = "R6"
    title = "Deprecated, removed or unknown module"
    tier = Tier.T3
    source = "ansible-core routing table (deprecation/tombstone entries) and collection meta/runtime.yml"
    applies_to = TASK_FILE_KINDS
    covers = ("COL-04", "COL-05")

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if isinstance(act, Ambiguous):
                out.append(
                    self.finding(
                        ctx,
                        line_of(task),
                        f"Cannot tell which module this task calls (candidates: {', '.join(act.candidates)}).",
                        Tier.T2,
                    )
                )
                continue
            if not isinstance(act, Action) or act.name in HANDLED_ELSEWHERE:
                continue
            line = line_of(task, act.key)
            short = act.name
            if "." not in short and short in ctx.custom_modules:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        f"'{short}' is a repository-local module (library/); it keeps "
                        "working if library/ stays next to the playbooks. Check R7 for Python 3.",
                        Tier.INFO,
                    )
                )
                continue
            res = ctx.routing.resolve(act.name)
            if res.kind == Kind.TOMBSTONE:
                out.append(self.finding(ctx, line, f"Module '{act.name}' {res.removed}."))
            elif res.deprecated:
                out.append(self.finding(ctx, line, f"Module '{act.name}' is {res.deprecated}."))
            elif res.kind == Kind.UNKNOWN:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        f"Module '{act.name}' is not in the ansible-core routing table "
                        "and is not a repository-local module.",
                    )
                )
        return out
