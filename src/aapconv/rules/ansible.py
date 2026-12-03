"""Ansible structure: task keywords, how to find the module of a task, and tree walking.

These helpers work on ruamel round-trip trees and on plain data alike, so apply() and
normalise() walk exactly the same nodes.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..models import FileKind

# Task/Block keywords of ansible-core 2.16 plus the legacy 2.9 keywords this tool rewrites.
TASK_KEYWORDS = frozenset(
    {
        "action", "any_errors_fatal", "args", "async", "become", "become_exe", "become_flags",
        "become_method", "become_user", "changed_when", "check_mode", "collections", "connection",
        "debugger", "delay", "delegate_facts", "delegate_to", "diff", "environment", "failed_when",
        "ignore_errors", "ignore_unreachable", "listen", "local_action", "loop", "loop_control",
        "module_defaults", "name", "no_log", "notify", "poll", "port", "register", "remote_user",
        "retries", "run_once", "tags", "throttle", "timeout", "until", "vars", "when",
        "block", "rescue", "always",
        # legacy keywords (2.9 and earlier)
        "sudo", "sudo_user", "su", "su_user", "always_run", "static",
    }
)  # fmt: skip
TASK_LIST_KEYS = ("pre_tasks", "tasks", "post_tasks", "handlers")
BLOCK_KEYS = ("block", "rescue", "always")
CONDITIONAL_KEYS = ("when", "failed_when", "changed_when", "until")
TRUE_WORDS = frozenset({"yes", "true", "on", "1", "y"})
FALSE_WORDS = frozenset({"no", "false", "off", "0", "n"})


def as_bool(value: Any) -> bool | None:
    """YAML 1.1 truthiness (as Ansible reads it); None when not a plain boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value) if value in (0, 1) else None
    if isinstance(value, str):
        low = value.strip().lower()
        if low in TRUE_WORDS:
            return True
        if low in FALSE_WORDS:
            return False
    return None


def is_templated(value: Any) -> bool:
    return isinstance(value, str) and ("{{" in value or "{%" in value)


@dataclass(frozen=True)
class Action:
    name: str
    key: str
    form: str  # "key" (module: args), "string" (action: mod args), "dict" (action: {module: mod})


@dataclass(frozen=True)
class Ambiguous:
    candidates: tuple[str, ...]


def task_action(task: dict[Any, Any]) -> Action | Ambiguous | None:
    """The module a task calls, or None for blocks and tasks without one."""
    if any(k in task for k in BLOCK_KEYS):
        return None
    cands = tuple(k for k in task if isinstance(k, str) and k not in TASK_KEYWORDS and not k.startswith("with_"))
    action_keys = [k for k in ("action", "local_action") if k in task]
    if action_keys:
        if cands or len(action_keys) > 1:
            return Ambiguous(cands + tuple(action_keys))
        key = action_keys[0]
        value = task[key]
        if isinstance(value, str):
            first = value.split(None, 1)[0] if value.strip() else ""
            return Action(first, key, "string") if first else Ambiguous((key,))
        if isinstance(value, dict) and isinstance(value.get("module"), str):
            return Action(str(value["module"]), key, "dict")
        return Ambiguous((key,))
    if len(cands) == 1:
        return Action(cands[0], cands[0], "key")
    if not cands:
        return None
    return Ambiguous(cands)


@dataclass(frozen=True)
class TaskEnv:
    in_handlers: bool
    collections: tuple[str, ...]
    no_log: bool


def _no_log(task: dict[Any, Any]) -> bool:
    return as_bool(task.get("no_log")) is True or is_templated(task.get("no_log"))


def is_play(item: Any) -> bool:
    return isinstance(item, dict) and "hosts" in item


def plays(tree: Any) -> Iterator[dict[Any, Any]]:
    if isinstance(tree, list):
        for item in tree:
            if is_play(item):
                yield item


def play_entries(tree: Any) -> Iterator[dict[Any, Any]]:
    """Top-level entries of a playbook that are not plays (include / import_playbook)."""
    if isinstance(tree, list):
        for item in tree:
            if isinstance(item, dict) and not is_play(item):
                yield item


def _collections_of(node: dict[Any, Any]) -> tuple[str, ...]:
    value = node.get("collections")
    if isinstance(value, list):
        return tuple(str(c) for c in value)
    return ()


def iter_tasks(tree: Any, kind: FileKind) -> Iterator[tuple[dict[Any, Any], TaskEnv]]:
    """Every task and block mapping in a play, task or handler file (blocks included)."""
    if kind == FileKind.PLAY:
        for play in plays(tree):
            env = TaskEnv(False, _collections_of(play), _no_log(play))
            for key in TASK_LIST_KEYS:
                yield from _walk(play.get(key), TaskEnv(key == "handlers", env.collections, env.no_log))
    elif kind in (FileKind.TASKS, FileKind.HANDLERS):
        yield from _walk(tree, TaskEnv(kind == FileKind.HANDLERS, (), False))


def _walk(seq: Any, env: TaskEnv) -> Iterator[tuple[dict[Any, Any], TaskEnv]]:
    if not isinstance(seq, list):
        return
    for task in seq:
        if not isinstance(task, dict):
            continue
        here = TaskEnv(env.in_handlers, env.collections, env.no_log or _no_log(task))
        yield task, here
        for key in BLOCK_KEYS:
            yield from _walk(task.get(key), here)


def iter_role_entries(tree: Any) -> Iterator[dict[Any, Any]]:
    for play in plays(tree):
        roles = play.get("roles")
        if isinstance(roles, list):
            for role in roles:
                if isinstance(role, dict):
                    yield role


def iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from iter_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from iter_strings(v)


def line_of(node: Any, key: Any = None) -> int:
    """1-based line of a node (or of one of its keys); 0 when unknown (plain data)."""
    lc = getattr(node, "lc", None)
    if lc is None:
        return 0
    try:
        if key is not None and key in getattr(lc, "data", {}):
            return int(lc.data[key][0]) + 1
        return int(lc.line) + 1
    except (AttributeError, TypeError, KeyError):
        return 0
