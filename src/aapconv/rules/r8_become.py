"""R8 (T1): legacy ``sudo``/``sudo_user`` -> ``become``/``become_user``.

``sudo: yes`` is exactly ``become: yes`` with the default become_method (sudo), and
``sudo_user`` is ``become_user``. ``su``/``su_user`` also need ``become_method: su``, which
means adding a key: reported as T2 instead.
"""

from __future__ import annotations

from typing import Any

from ..models import TASK_FILE_KINDS, FileKind, Finding, Tier
from ..yamlio import Mutator, RenameKey
from .ansible import iter_role_entries, iter_tasks, line_of, plays
from .base import Rule, RuleContext

RENAMES = (("sudo", "become"), ("sudo_user", "become_user"))


class R8Become(Rule):
    id = "R8"
    title = "sudo/sudo_user -> become/become_user"
    tier = Tier.T1
    source = "Ansible docs: Understanding privilege escalation (become replaces sudo/su keywords)"
    applies_to = TASK_FILE_KINDS

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        nodes: list[dict[Any, Any]] = []
        if ctx.kind == FileKind.PLAY:
            nodes.extend(plays(tree))
            nodes.extend(iter_role_entries(tree))
        nodes.extend(task for task, _env in iter_tasks(tree, ctx.kind))
        for node in nodes:
            for old, new in RENAMES:
                if old not in node:
                    continue
                line = line_of(node, old)
                if new in node:
                    out.append(
                        self.finding(ctx, line, f"Both '{old}' and '{new}' are set; remove '{old}' manually.", Tier.T2)
                    )
                    continue
                f = self.change(ctx, mut, [RenameKey(node, old, new)], line, f"{old} -> {new}")
                if f:
                    out.append(f)
            for legacy in ("su", "su_user"):
                if legacy in node:
                    out.append(
                        self.finding(
                            ctx,
                            line_of(node, legacy),
                            f"'{legacy}' is not supported: use become: true, become_method: su and become_user.",
                            Tier.T2,
                        )
                    )
        return out
