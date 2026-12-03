"""R3 (T1): remove the ``warn`` option from command/shell (removed in ansible-core 2.14)."""

from __future__ import annotations

from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import DeleteKey, Mutator, Op, SetScalar
from .ansible import Action, iter_tasks, line_of, task_action
from .base import Rule, RuleContext

MODULES = frozenset(
    f"{prefix}{name}" for prefix in ("", "ansible.builtin.", "ansible.legacy.") for name in ("command", "shell")
)


def strip_warn_token(command: str) -> tuple[str, bool] | None:
    """Remove ``warn=...`` k=v tokens from a free-form command string.

    Tokens inside quotes or Jinja expressions are not parameters and are kept. Returns None
    when the string cannot be tokenised safely (unbalanced quotes or braces).
    """
    out: list[str] = []
    i, n = 0, len(command)
    quote: str | None = None
    depth = 0
    removed = False
    token_start = 0
    pieces: list[tuple[int, int]] = []
    while i < n:
        c, two = command[i], command[i : i + 2]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif two in ("{{", "{%"):
            depth += 1
            i += 2
            continue
        elif two in ("}}", "%}"):
            depth = max(0, depth - 1)
            i += 2
            continue
        elif c in "\"'":
            quote = c
        elif c.isspace() and depth == 0:
            if token_start < i:
                pieces.append((token_start, i))
            token_start = i + 1
        i += 1
    if quote or depth:
        return None
    if token_start < n:
        pieces.append((token_start, n))
    keep_from = 0
    for start, end in pieces:
        if command[start:end].startswith("warn="):
            # drop the token and the whitespace before it
            cut = start
            while cut > keep_from and command[cut - 1].isspace():
                cut -= 1
            out.append(command[keep_from:cut])
            keep_from = end
            removed = True
    out.append(command[keep_from:])
    result = "".join(out)
    if removed and not result.strip():
        return None
    return result, removed


class R3Warn(Rule):
    id = "R3"
    title = "Remove 'warn' from command/shell"
    tier = Tier.T1
    source = "Ansible porting guide for ansible-core 2.14: 'warn' parameter removed from command and shell"
    applies_to = TASK_FILE_KINDS
    covers = ("C214-04",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if not isinstance(act, Action) or act.name not in MODULES:
                continue
            batches: list[tuple[list[Op], int]] = []
            args = task.get("args")
            if isinstance(args, dict) and "warn" in args:
                op: Op = DeleteKey(task, "args") if len(args) == 1 else DeleteKey(args, "warn")
                batches.append(([op], line_of(args, "warn")))
            holder = task[act.key]
            if act.form == "key" and isinstance(holder, dict) and "warn" in holder:
                batches.append(([DeleteKey(holder, "warn")], line_of(holder, "warn")))
            if isinstance(holder, str) and "warn=" in holder:
                stripped = strip_warn_token(holder)
                line = line_of(task, act.key)
                if stripped is None:
                    out.append(self.finding(ctx, line, "Cannot safely remove 'warn=' from this command line.", Tier.T2))
                elif stripped[1]:
                    batches.append(([SetScalar(task, act.key, stripped[0])], line))
            for ops, line in batches:
                f = self.change(ctx, mut, ops, line or line_of(task), "remove warn", sensitive=env.no_log)
                if f:
                    out.append(f)
        return out
