"""R9 (T1): legacy ``always_run`` -> ``check_mode``.

``always_run: yes`` (run for real even in check mode) is exactly ``check_mode: false``.
``always_run: no`` was the default (no override), so it is removed rather than mapped to
``check_mode: true``, which would change behaviour.
"""

from __future__ import annotations

from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import DeleteKey, Mutator, RenameKeyAndSet
from .ansible import as_bool, iter_tasks, line_of
from .base import Rule, RuleContext


class R9AlwaysRun(Rule):
    id = "R9"
    title = "always_run -> check_mode"
    tier = Tier.T1
    source = "Ansible 2.2 porting notes: always_run replaced by check_mode (always_run: yes == check_mode: no)"
    applies_to = TASK_FILE_KINDS

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            if "always_run" not in task:
                continue
            line = line_of(task, "always_run")
            value = as_bool(task["always_run"])
            if value is None or "check_mode" in task:
                out.append(
                    self.finding(
                        ctx, line, "always_run is templated or check_mode is already set; convert manually.", Tier.T2
                    )
                )
                continue
            if value:
                f = self.change(
                    ctx,
                    mut,
                    [RenameKeyAndSet(task, "always_run", "check_mode", False)],
                    line,
                    "always_run -> check_mode",
                )
            else:
                f = self.change(ctx, mut, [DeleteKey(task, "always_run")], line, "remove always_run: no")
            if f:
                out.append(f)
        return out
