"""R1 (T1): short module name -> FQCN, from the ansible-core routing table."""

from __future__ import annotations

from typing import Any

from ..models import TASK_FILE_KINDS, FileKind, Finding, Tier
from ..yamlio import Mutator, Op, RenameKey, SetScalar
from .ansible import Action, iter_tasks, line_of, play_entries, task_action
from .base import Rule, RuleContext
from .routing import Kind

SKIP = frozenset({"include"})  # handled by R2 first


class R1Fqcn(Rule):
    id = "R1"
    title = "Short module name to fully qualified collection name"
    tier = Tier.T1
    source = "ansible-core routing table: lib/ansible/config/ansible_builtin_runtime.yml and lib/ansible/modules/"
    applies_to = TASK_FILE_KINDS
    covers = ("COL-01", "COL-02")

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        if ctx.kind == FileKind.PLAY:
            for entry in play_entries(tree):
                if "import_playbook" in entry:
                    fqcn = "ansible.builtin.import_playbook"
                    f = self.change(
                        ctx, mut, [RenameKey(entry, "import_playbook", fqcn)], line_of(entry, "import_playbook"), "FQCN"
                    )
                    if f:
                        out.append(f)
        for task, env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if not isinstance(act, Action) or "." in act.name or act.name in SKIP:
                continue
            res = ctx.routing.resolve(act.name)
            if res.kind not in (Kind.BUILTIN, Kind.REDIRECT) or not res.fqcn:
                continue  # unknown / removed modules are reported by R6
            line = line_of(task, act.key)
            if act.name in ctx.custom_modules:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        f"'{act.name}' exists both in the repository (library/) and as {res.fqcn}; short-name "
                        "resolution prefers the repository module, so it was not qualified.",
                        Tier.T2,
                    )
                )
                continue
            search = env.collections or ctx.search_collections
            if search:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        f"'{act.name}' is resolved through the 'collections' keyword ({', '.join(search)}); "
                        f"qualify it manually (routing table says {res.fqcn}).",
                        Tier.T2,
                    )
                )
                continue
            ops: list[Op]
            if act.form == "key":
                ops = [RenameKey(task, act.name, res.fqcn)]
            elif act.form == "string":
                value = str(task[act.key])
                ops = [SetScalar(task, act.key, value.replace(act.name, res.fqcn, 1))]
            else:
                ops = [SetScalar(task[act.key], "module", res.fqcn)]
            f = self.change(ctx, mut, ops, line, f"{act.name} -> {res.fqcn}")
            if f:
                out.append(f)
        return out
