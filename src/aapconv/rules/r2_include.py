"""R2 (T1/T2): ``include:`` -> ``include_tasks:`` / ``import_tasks:`` / ``import_playbook:``.

``include`` was removed in ansible-core 2.16.

* Play level: ``- include: other.yml`` was always a static playbook include -> ``import_playbook``.
* Task level, ``static: yes``                         -> ``import_tasks`` (``static`` removed)
* Task level, ``static: no``                          -> ``include_tasks`` (``static`` removed)
* Task level, a loop or a templated file name         -> ``include_tasks`` (always dynamic in 2.9)
* Task level, none of the above: ansible 2.9 made the include static
  (``playbook/helpers.py::load_list_of_tasks``: not templated, no loop, all parents static).
  ``r2_implicit_static: import`` converts it to ``import_tasks`` (T1, listed for the owner to
  test, because a parent that is itself a dynamic include makes 2.9 treat it as dynamic);
  ``review`` leaves it unchanged as T2.
  ``include_tasks`` follows catalogue C216-01 literally (dynamic), also listed for the owner.
* Free-form variables on the include line, ``static`` with a loop, or a templated ``static``
  value -> T2, unchanged.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import TASK_FILE_KINDS, FileKind, Finding, Tier
from ..yamlio import DeleteKey, Mutator, Op, RenameKey
from .ansible import Action, as_bool, is_templated, iter_tasks, line_of, play_entries, task_action
from .base import Rule, RuleContext

_FREE_FORM_VARS = re.compile(r"\s[A-Za-z_][A-Za-z0-9_]*=")


class R2Include(Rule):
    id = "R2"
    title = "include -> include_tasks / import_tasks / import_playbook"
    tier = Tier.T1
    source = "Ansible porting guide for ansible-core 2.16 (include removed); 2.9 playbook/helpers.py static rules"
    applies_to = TASK_FILE_KINDS
    covers = ("C216-01",)
    owner_test = True

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        if ctx.kind == FileKind.PLAY:
            for entry in play_entries(tree):
                if "include" not in entry:
                    continue
                line = line_of(entry, "include")
                value = entry["include"]
                if not isinstance(value, str) or _FREE_FORM_VARS.search(value) or "static" in entry:
                    out.append(
                        self.finding(
                            ctx,
                            line,
                            "Play-level include with inline variables or 'static'; "
                            "rewrite as import_playbook manually.",
                            Tier.T2,
                        )
                    )
                    continue
                f = self.change(
                    ctx, mut, [RenameKey(entry, "include", "import_playbook")], line, "include -> import_playbook"
                )
                if f:
                    out.append(f)
        for task, _env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            static = task.get("static")
            if not isinstance(act, Action) or act.name != "include":
                if "static" in task:
                    out.append(
                        self.finding(
                            ctx,
                            line_of(task, "static"),
                            "'static' is not supported in ansible-core 2.16; remove it and choose "
                            "include_* or import_* explicitly.",
                            Tier.T2,
                        )
                    )
                continue
            line = line_of(task, act.key)
            if act.form != "key":
                out.append(
                    self.finding(ctx, line, "include called through action/local_action; rewrite manually.", Tier.T2)
                )
                continue
            value = task["include"]
            if not isinstance(value, str) or _FREE_FORM_VARS.search(value):
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "include with inline variables (k=v); move them to 'vars:' and use "
                        "include_tasks or import_tasks.",
                        Tier.T2,
                    )
                )
                continue
            loopy = "loop" in task or any(isinstance(k, str) and k.startswith("with_") for k in task)
            static_val = as_bool(static) if "static" in task else None
            if "static" in task and static_val is None:
                out.append(
                    self.finding(ctx, line, "'static' value is templated or not a boolean; convert manually.", Tier.T2)
                )
                continue
            if static_val is True and loopy:
                out.append(self.finding(ctx, line, "static include with a loop; convert manually.", Tier.T2))
                continue
            implicit = False
            if static_val is True:
                target = "import_tasks"
            elif static_val is False or loopy or is_templated(value):
                target = "include_tasks"
            elif ctx.options.r2_implicit_static == "import":
                target, implicit = "import_tasks", True
            elif ctx.options.r2_implicit_static == "include_tasks":
                target, implicit = "include_tasks", True
            else:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "include without 'static': 2.9 decided static/dynamic at run time; "
                        "choose import_tasks or include_tasks.",
                        Tier.T2,
                    )
                )
                continue
            ops: list[Op] = [RenameKey(task, "include", target)]
            if "static" in task:
                ops.append(DeleteKey(task, "static"))
            f = self.change(ctx, mut, ops, line, f"include -> {target}")
            if f:
                out.append(f)
            elif implicit:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        (
                            f"include of '{value}' converted to import_tasks (2.9 treated it as static). Test tags "
                            "and 'when' on it if this file is itself loaded by include_tasks or include_role."
                        )
                        if target == "import_tasks"
                        else (
                            f"include of '{value}' converted to include_tasks (catalogue C216-01). 2.9 treated it "
                            "as static: tags and 'when' on it now apply to the include only, not to its tasks. Test."
                        ),
                        Tier.INFO,
                    )
                )
        return out
