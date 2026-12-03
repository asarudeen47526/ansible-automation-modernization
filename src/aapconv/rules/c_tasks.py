"""Task-level rules from the catalogue.

Fixes: C216-03, C212-09, C212-01, C215-03, C211-09, C216-05, C216-04.
Flags and notes: B210-01, B210-05, B210-06, C211-08, C212-08, C212-11, C215-01.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from ..models import TASK_FILE_KINDS, Finding, Tier
from ..yamlio import DeleteKey, InsertKey, Mutator, Op, RenameKey, RenameKeyAndSet, SetBlock, SetScalar
from .ansible import (
    Action,
    as_bool,
    is_templated,
    iter_role_entries,
    iter_tasks,
    line_of,
    plays,
    task_action,
)
from .base import Rule, RuleContext
from .kv import module_args, rewrite_kv, tokens

PREFIXES = ("ansible.builtin.", "ansible.legacy.")


def short(name: str) -> str:
    for p in PREFIXES:
        if name.startswith(p):
            return name[len(p) :]
    return name


def _action(task: dict[Any, Any], *names: str) -> Action | None:
    act = task_action(task)
    if isinstance(act, Action) and short(act.name) in names:
        return act
    return None


def _arg_holders(task: dict[Any, Any], act: Action) -> list[Any]:
    """The mappings that hold module arguments: the module value, the action dict, ``args``."""
    out = []
    value = task.get(act.key)
    if isinstance(value, dict):
        out.append(value)
    if isinstance(task.get("args"), dict):
        out.append(task["args"])
    return out


def _vars_nodes(tree: Any, ctx: RuleContext) -> list[Any]:
    nodes = list(plays(tree)) + list(iter_role_entries(tree))
    nodes += [t for t, _e in iter_tasks(tree, ctx.kind)]
    return nodes


# ================================================================== fixes
class C216_03EmptyArgs(Rule):
    id = "C216-03"
    title = "Remove empty 'args:'"
    tier = Tier.T1
    source = "ansible-core 2.16 porting guide > Deprecated > Empty args keyword"
    applies_to = TASK_FILE_KINDS
    covers = ("C216-03",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            if "args" in task and (task["args"] is None or task["args"] == {}):
                f = self.change(ctx, mut, [DeleteKey(task, "args")], line_of(task, "args"), "remove empty args")
                if f:
                    out.append(f)
        return out


class C212_09CronReboot(Rule):
    id = "C212-09"
    title = "cron 'reboot' -> 'special_time: reboot'"
    tier = Tier.T1
    source = "ansible-core 2.12 porting guide > Modules (cron)"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-09",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "cron")
            if act is None:
                continue
            line = line_of(task, act.key)
            args = module_args(task, act)
            if "reboot" not in args.args:
                continue
            if "special_time" in args.args:
                out.append(self.finding(ctx, line, "cron has both reboot and special_time; fix by hand.", Tier.T2))
                continue
            value = as_bool(args.args["reboot"])
            if value is None:
                out.append(
                    self.finding(ctx, line, "cron 'reboot' is templated or not a boolean; fix by hand.", Tier.T2)
                )
                continue
            ops: list[Op] = []
            for holder in _arg_holders(task, act):
                if "reboot" in holder:
                    ops.append(
                        RenameKeyAndSet(holder, "reboot", "special_time", "reboot")
                        if value
                        else DeleteKey(holder, "reboot")
                    )
            raw = task.get(act.key)
            if not ops and isinstance(raw, str):
                new = rewrite_kv(raw, {"reboot": "special_time=reboot" if value else None})
                if new is None:
                    out.append(
                        self.finding(ctx, line, "cron arguments cannot be parsed with certainty; fix by hand.", Tier.T2)
                    )
                    continue
                ops.append(SetScalar(task, act.key, new))
            f = self.change(ctx, mut, ops, line, "cron reboot -> special_time")
            if f:
                out.append(f)
        return out


class C212_01AsyncDir(Rule):
    id = "C212-01"
    title = "ANSIBLE_ASYNC_DIR in environment -> ansible_async_dir variable"
    tier = Tier.T1
    source = "ansible-core 2.12 porting guide > Playbook"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-01",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            env = task.get("environment")
            if "async" not in task or env is None:
                continue
            line = line_of(task, "environment")
            if not isinstance(env, dict):
                if isinstance(env, str) and "ANSIBLE_ASYNC_DIR" in env:
                    out.append(
                        self.finding(
                            ctx,
                            line,
                            "ANSIBLE_ASYNC_DIR set through a templated environment; "
                            "set the ansible_async_dir variable by hand.",
                            Tier.T2,
                        )
                    )
                continue
            if "ANSIBLE_ASYNC_DIR" not in env:
                continue
            value = env["ANSIBLE_ASYNC_DIR"]
            existing = task.get("vars")
            if (
                not isinstance(value, str)
                or (existing is not None and not isinstance(existing, dict))
                or (isinstance(existing, dict) and "ansible_async_dir" in existing)
            ):
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "ANSIBLE_ASYNC_DIR cannot be moved with certainty (non-string "
                        "value or vars already set); move it by hand.",
                        Tier.T2,
                    )
                )
                continue
            ops: list[Op] = [DeleteKey(task, "environment") if len(env) == 1 else DeleteKey(env, "ANSIBLE_ASYNC_DIR")]
            if isinstance(existing, dict):
                ops.append(InsertKey(existing, "ansible_async_dir", value))
            else:
                ops.append(InsertKey(task, "vars", {"ansible_async_dir": value}))
            f = self.change(ctx, mut, ops, line, "ANSIBLE_ASYNC_DIR -> vars.ansible_async_dir")
            if f:
                out.append(f)
        return out


class C215_03VarsList(Rule):
    id = "C215-03"
    title = "'vars:' as a list of mappings -> one mapping"
    tier = Tier.T1
    source = "ansible-core 2.15 porting guide > Deprecated"
    applies_to = TASK_FILE_KINDS
    covers = ("C215-03",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for node in _vars_nodes(tree, ctx):
            v = node.get("vars")
            if not isinstance(v, list) or not v:
                continue
            line = line_of(node, "vars")
            if not all(isinstance(i, dict) for i in v):
                out.append(
                    self.finding(ctx, line, "'vars' list has items that are not mappings; fix by hand.", Tier.T2)
                )
                continue
            keys = Counter(k for item in v for k in item)
            if any(n > 1 for n in keys.values()):
                dup = sorted(k for k, n in keys.items() if n > 1)
                out.append(
                    self.finding(
                        ctx,
                        line,
                        f"'vars' list defines {', '.join(map(str, dup))} more than once; "
                        "merge by hand (the later value wins).",
                        Tier.T2,
                    )
                )
                continue
            merged: dict[Any, Any] = {}
            for item in v:
                merged.update(item)
            f = self.change(ctx, mut, [SetBlock(node, "vars", merged)], line, "merge vars list into one mapping")
            if f:
                out.append(f)
        return out


META = frozenset({"meta"})


class C211_09MetaTags(Rule):
    id = "C211-09"
    title = "meta tasks honour tags: add 'tags: [always]'"
    tier = Tier.T2
    source = "ansible-core 2.11 porting guide > Modules (meta)"
    applies_to = TASK_FILE_KINDS
    covers = ("C211-09",)
    owner_test = True

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        if not ctx.facts.uses_tags:
            return out
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "meta")
            if act is None:
                continue
            line = line_of(task, act.key)
            if "tags" in task:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "meta task has tags; since 2.11 they are honoured (2.9 ignored "
                        "them). Confirm the intended runs.",
                        Tier.T2,
                    )
                )
                continue
            f = self.change(ctx, mut, [InsertKey(task, "tags", ["always"])], line, "meta: add tags [always]")
            out.append(
                f
                or self.finding(
                    ctx,
                    line,
                    "meta task given 'tags: [always]' so it runs whatever --tags "
                    "are used, as in 2.9. Test runs that use --skip-tags always.",
                    Tier.INFO,
                )
            )
        return out


FREE_FORM = frozenset(
    {
        "command",
        "shell",
        "raw",
        "script",
        "win_command",
        "win_shell",
        "include",
        "include_tasks",
        "import_tasks",
        "include_role",
        "import_role",
        "include_vars",
        "meta",
        "add_host",
        "group_by",
        "set_fact",
    }
)


FREE_FORM_OPTIONS = frozenset(
    {
        "chdir",
        "creates",
        "removes",
        "executable",
        "stdin",
        "stdin_add_newline",
        "strip_empty_ends",
        "warn",
        "argv",
        "cmd",
        "decrypt",
    }
)


def _free_form_options(raw: str) -> bool:
    return any(t.key in FREE_FORM_OPTIONS for t in tokens(raw) or [])


class C216_05KvWithArgs(Rule):
    id = "C216-05"
    title = "k=v arguments together with 'args:' -> one mapping"
    tier = Tier.T2
    source = "ansible-core 2.16 porting guide > Deprecated > Task argument merging"
    applies_to = TASK_FILE_KINDS
    covers = ("C216-05",)
    owner_test = True

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if not isinstance(act, Action) or act.form != "key":
                continue
            raw, extra = task.get(act.key), task.get("args")
            if not isinstance(raw, str) or not isinstance(extra, dict) or not raw.strip():
                continue
            line = line_of(task, act.key)
            if short(act.name) in FREE_FORM and not _free_form_options(raw):
                continue  # 'command: make' plus 'args: {chdir: ...}' is the supported form
            reason = self._why_not(act, raw, extra)
            if reason:
                out.append(self.finding(ctx, line, f"k=v arguments plus 'args:' ({reason}); merge by hand.", Tier.T2))
                continue
            merged: dict[str, Any] = {}
            for t in tokens(raw) or []:
                assert t.key is not None and t.value is not None
                merged[t.key] = t.value
            merged.update({str(k): v for k, v in extra.items()})
            ops: list[Op] = [SetBlock(task, act.key, merged), DeleteKey(task, "args")]
            f = self.change(ctx, mut, ops, line, "merge k=v and args", sensitive=env.no_log)
            out.append(
                f
                or self.finding(
                    ctx,
                    line,
                    f"'{act.name}' k=v arguments merged with 'args:' into one mapping (values kept as strings).",
                    Tier.INFO,
                )
            )
        return out

    @staticmethod
    def _why_not(act: Action, raw: str, extra: dict[Any, Any]) -> str | None:
        if short(act.name) in FREE_FORM:
            return "free-form module"
        toks = tokens(raw)
        if toks is None:
            return "unbalanced quotes or braces"
        for t in toks:
            if t.key is None or t.value is None:
                return "free-form text"
            if not t.value or any(c in t.value for c in "\"'{}") or "{{" in t.value:
                return "values with quotes or Jinja"
            if t.key in extra:
                return f"'{t.key}' is set twice"
        if len({t.key for t in toks}) != len(toks):
            return "a key is repeated"
        if any(isinstance(v, (dict, list)) for v in extra.values()):
            return "structured values in args"
        ca: Any = getattr(extra, "ca", None)
        if ca is not None and (ca.items or ca.comment):
            return "comments in args"
        return None


class C216_04ActionMapping(Rule):
    id = "C216-04"
    title = "'action:' as a mapping -> string plus 'args:'"
    tier = Tier.T1
    source = "ansible-core 2.16 porting guide > Deprecated > Using a mapping for action"
    applies_to = TASK_FILE_KINDS
    covers = ("C216-04",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if not isinstance(act, Action) or act.form != "dict":
                continue
            amap = task[act.key]
            line = line_of(task, act.key)
            if "args" in task:
                out.append(self.finding(ctx, line, f"'{act.key}' mapping plus 'args:'; merge by hand.", Tier.T2))
                continue
            module = amap["module"]
            others = [k for k in amap if k != "module"]
            if others:
                ops: list[Op] = [
                    RenameKey(task, act.key, "args"),
                    DeleteKey(amap, "module"),
                    InsertKey(task, act.key, module),
                ]
            else:
                ops = [DeleteKey(task, act.key), InsertKey(task, act.key, module)]
            f = self.change(ctx, mut, ops, line, f"{act.key} mapping -> string")
            if f:
                out.append(f)
        return out


# ================================================================== flags and notes
BOOL_KEYWORDS = (
    "become", "check_mode", "diff", "gather_facts", "ignore_errors", "ignore_unreachable", "no_log", "run_once",
    "any_errors_fatal", "delegate_facts", "force_handlers",
)  # fmt: skip
ANSIBLE_BOOLEANS = frozenset({"y", "yes", "on", "1", "true", "t", "n", "no", "off", "0", "false", "f"})


def _valid_bool(v: Any) -> bool:
    if isinstance(v, bool) or v is None:
        return True
    if isinstance(v, int):
        return v in (0, 1)
    if isinstance(v, float):
        return v in (0.0, 1.0)
    if isinstance(v, str):
        return is_templated(v) or v.strip().lower() in ANSIBLE_BOOLEANS
    return False


class B210_01BooleanKeywords(Rule):
    id = "B210-01"
    title = "Invalid boolean keyword values"
    tier = Tier.T2
    source = "ansible-base 2.10 porting guide > Playbook"
    applies_to = TASK_FILE_KINDS
    covers = ("B210-01",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for node in _vars_nodes(tree, ctx):
            for key in BOOL_KEYWORDS:
                if key in node and not _valid_bool(node[key]):
                    out.append(
                        self.finding(
                            ctx,
                            line_of(node, key),
                            f"'{key}: {node[key]}' is not a boolean; 2.9 "
                            "treated it as false, 2.10+ rejects it. Set true or false.",
                        )
                    )
        return out


FILE_MODULES = frozenset({"copy", "template", "assemble", "get_url", "unarchive", "replace"})


class B210_05FileMode(Rule):
    id = "B210-05"
    title = "File-creating tasks without 'mode'"
    tier = Tier.INFO
    source = "ansible-base 2.10 porting guide > Modules (CVE-2020-1736)"
    applies_to = TASK_FILE_KINDS
    covers = ("B210-05",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = task_action(task)
            if not isinstance(act, Action):
                continue
            name = short(act.name)
            a = module_args(task, act).args
            creates = (
                name in FILE_MODULES
                or (name == "file" and str(a.get("state", "")) in ("touch", "directory"))
                or (name in ("lineinfile", "blockinfile") and as_bool(a.get("create")) is True)
            )
            if creates and "mode" not in a:
                out.append(
                    self.finding(
                        ctx,
                        line_of(task, act.key),
                        f"'{name}' without 'mode': the default file "
                        "mode is 0666 & ~umask. Advisory only; adding a mode changes behaviour.",
                    )
                )
        return out


class B210_06GpgCheck(Rule):
    id = "B210-06"
    title = "dnf/yum validate GPG signatures"
    tier = Tier.INFO
    source = "ansible-base 2.10 porting guide > Modules (CVE-2020-14365)"
    applies_to = TASK_FILE_KINDS
    covers = ("B210-06",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        noted = False
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "dnf", "yum")
            if act is None:
                continue
            line = line_of(task, act.key)
            if as_bool(module_args(task, act).args.get("disable_gpg_check")) is True:
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "disable_gpg_check is set; import the repository key (rpm_key) instead where possible.",
                    )
                )
            elif not noted:
                noted = True
                out.append(
                    self.finding(
                        ctx,
                        line,
                        "dnf/yum now validate GPG signatures; tasks fail if repository "
                        "keys are missing (import them with rpm_key).",
                    )
                )
        return out


class C211_08AptKey(Rule):
    id = "C211-08"
    title = "apt_key 'file' is mutually exclusive"
    tier = Tier.T2
    source = "ansible-core 2.11 porting guide > Modules (apt_key)"
    applies_to = TASK_FILE_KINDS
    covers = ("C211-08",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "apt_key")
            if act is None:
                continue
            a = module_args(task, act).args
            both = sorted({"data", "keyserver", "url"} & set(a))
            if "file" in a and both:
                out.append(
                    self.finding(
                        ctx,
                        line_of(task, act.key),
                        f"apt_key 'file' with {', '.join(both)}: mutually exclusive since 2.11; keep one.",
                    )
                )
        return out


class C212_08CronName(Rule):
    id = "C212-08"
    title = "cron requires 'name'"
    tier = Tier.T2
    source = "ansible-core 2.12 porting guide > Modules (cron)"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-08",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "cron")
            if act is None:
                continue
            a = module_args(task, act)
            if not a.certain or "name" not in a.args:
                out.append(
                    self.finding(
                        ctx,
                        line_of(task, act.key),
                        "cron without 'name' (required since 2.12). "
                        "Add a unique, stable name: it identifies the crontab entry.",
                    )
                )
        return out


class C212_11PipInterpreter(Rule):
    id = "C212-11"
    title = "pip uses the module's Python interpreter"
    tier = Tier.INFO
    source = "ansible-core 2.12 porting guide > Modules (pip)"
    applies_to = TASK_FILE_KINDS
    covers = ("C212-11",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        for task, _env in iter_tasks(tree, ctx.kind):
            act = _action(task, "pip")
            if act is None:
                continue
            a = module_args(task, act).args
            if "executable" not in a and "virtualenv" not in a:
                out.append(
                    self.finding(
                        ctx,
                        line_of(task, act.key),
                        "pip without executable/virtualenv installs "
                        "for the module's Python interpreter; set executable where packages must "
                        "go to a specific Python.",
                    )
                )
        return out


class C215_01RepeatedIncludeRole(Rule):
    id = "C215-01"
    title = "Same role included more than once (handler names)"
    tier = Tier.T3
    source = "ansible-core 2.15 porting guide > Playbook > Handlers"
    applies_to = TASK_FILE_KINDS
    covers = ("C215-01",)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        out: list[Finding] = []
        groups: list[list[Any]] = []
        play_list = list(plays(tree))
        if play_list:
            for play in play_list:
                groups.append([t for t, _e in iter_tasks([play], ctx.kind)])
        else:
            groups.append([t for t, _e in iter_tasks(tree, ctx.kind)])
        for tasks in groups:
            seen: dict[str, list[int]] = {}
            for task in tasks:
                act = _action(task, "include_role")
                if act is None:
                    continue
                value = task.get(act.key)
                name = value.get("name") if isinstance(value, dict) else None
                if isinstance(name, str) and not is_templated(name):
                    seen.setdefault(name, []).append(line_of(task, act.key))
            for name, lines in sorted(seen.items()):
                if len(lines) > 1 and name in ctx.facts.roles_with_handlers:
                    out.append(
                        self.finding(
                            ctx,
                            lines[0],
                            f"role '{name}' is included {len(lines)} times and has "
                            "handlers; since 2.15 the last handler with a name wins. Use unique "
                            "handler names or listen topics.",
                        )
                    )
        return out
