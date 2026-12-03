"""F1 (report only): forward checks for ansible-core 2.19 / 2.20.

* Conditionals must evaluate to a boolean: a bare variable or literal (``when: my_var``)
  may hold a string such as "false", which 2.19 rejects.
* Templates inside conditionals (``when: "{{ x }}"``) are not templated again in 2.19.
* Templates inside templates (``"{{ lookup('x', '{{ y }}') }}"``) are not evaluated.

Nothing is changed and the file status is not affected.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import Mutator
from .ansible import CONDITIONAL_KEYS, iter_strings, iter_tasks, line_of
from .base import Rule, RuleContext

_BARE = re.compile(r"(not\s+)?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
_JINJA_LITERALS = frozenset({"true", "false", "True", "False", "none", "None"})


def nested_template(value: str) -> bool:
    """True when a '{{' opens inside an expression that is already open."""
    depth = 0
    i = 0
    while i < len(value) - 1:
        two = value[i : i + 2]
        if two == "{{":
            if depth > 0:
                return True
            depth += 1
            i += 2
            continue
        if two == "}}" and depth:
            depth -= 1
            i += 2
            continue
        i += 1
    return False


class F1Forward(Rule):
    id = "F1"
    title = "Forward checks for ansible-core 2.19/2.20"
    tier = Tier.INFO
    source = "ansible-core 2.19 porting guide: data tagging, conditional result must be boolean"
    applies_to = TASK_FILE_KINDS

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            for key in CONDITIONAL_KEYS:
                if key not in task:
                    continue
                line = line_of(task, key)
                values = task[key] if isinstance(task[key], list) else [task[key]]
                for cond in values:
                    if not isinstance(cond, str):
                        continue
                    expr = cond.strip()
                    if "{{" in expr or "{%" in expr:
                        out.append(
                            self.finding(
                                ctx,
                                line,
                                f"'{key}' contains template delimiters; 2.19 does not "
                                "template conditionals again. Use a bare expression.",
                            )
                        )
                    elif _BARE.fullmatch(expr) and expr not in _JINJA_LITERALS:
                        out.append(
                            self.finding(
                                ctx,
                                line,
                                f"'{key}: {expr}' may not be boolean; 2.19 requires a "
                                "boolean result (use '| bool' or an explicit test).",
                            )
                        )
            for key, value in task.items():
                if key in CONDITIONAL_KEYS:
                    continue
                if any(nested_template(s) for s in iter_strings(value)):
                    out.append(
                        self.finding(
                            ctx,
                            line_of(task, key),
                            f"'{key}' has a template inside a template; 2.19 does not evaluate nested templates.",
                        )
                    )
        return out
