"""Candidate fixes for T2/T3 findings, made by fixed rules (no AI, no heuristics in the conversion).

A suggestion is never applied on its own. It shows a person the exact replacement text and, in plain
language, how its behaviour can differ from the current code; the person approves one (or writes their
own), and only then does the next conversion apply it (see ``approvals``).

Every finding also gets an "edit by hand" option prefilled with the task that contains it.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from ..models import Suggestion
from ..rules.kv import tokens, unquote
from ..yamlio import DataLoadError, load_data
from ..yamlio.edit import EditError, render_scalar
from .approvals import _find, _lines, block_range, lines_of


def _sid(*parts: object) -> str:
    return hashlib.sha256("\x1f".join(map(str, parts)).encode()).hexdigest()[:10]


def _line(text: str, line: int) -> str:
    lines = text.splitlines(keepends=True)
    return lines[line - 1] if 1 <= line <= len(lines) else ""


def _scalar(s: str) -> str:
    try:
        return render_scalar(s)
    except EditError:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------- conditionals with a template block
_COND = re.compile(
    r"^(?P<lead>\s*(?:-\s+)?)(?P<key>when|failed_when|changed_when|until)(?P<sep>:\s*)(?P<raw>\S.*?)\s*$"
)
_NEEDS_PARENS = re.compile(r"\b(and|or|not|in|is|if)\b|==|!=|<|>")
_ONE_BLOCK = re.compile(r"^\{\{\s*(?P<expr>.+?)\s*\}\}$", re.S)


def _conditional(rule_id: str, text: str, line: int, message: str) -> list[Suggestion]:
    src = _line(text, line)
    m = _COND.match(src.rstrip("\n"))
    if not m:
        return []
    try:
        value = load_data(f"v: {m['raw']}\n")["v"]
    except (DataLoadError, KeyError, TypeError):
        return []
    if not isinstance(value, str):
        return []
    b = _ONE_BLOCK.match(value.strip())
    if not b or "{{" in b["expr"] or "}}" in b["expr"]:
        return []
    expr = b["expr"]
    nl = "\n" if src.endswith("\n") else ""
    head = f"{m['lead']}{m['key']}{m['sep']}"
    bare = f"{head}{_scalar(expr)}{nl}"
    grouped = f"({expr}) | bool" if _NEEDS_PARENS.search(expr) else f"{expr} | bool"
    as_bool = f"{head}{_scalar(grouped)}{nl}"
    return [
        Suggestion(
            id=_sid(rule_id, line, "bool", as_bool),
            rule_id=rule_id,
            title="Bare expression with | bool",
            explanation=(
                "Same result as today when the value is a boolean or the text 'true' / 'false' (any case). "
                "It also reads 'yes' / 'no', 'on' / 'off' and '1' / '0' as booleans, which today are evaluated "
                "as variable names. Choose this when the value can come from a survey, extra vars or inventory "
                "as text."
            ),
            line=line,
            original=src,
            replacement=as_bool,
        ),
        Suggestion(
            id=_sid(rule_id, line, "bare", bare),
            rule_id=rule_id,
            title="Bare expression",
            explanation=(
                "Same result as today when the value is a real boolean (true / false). Different when it is "
                "text: today '{{ }}' turns the value into text and Ansible evaluates that text again, so "
                "'false' counts as false; as a bare expression any non-empty text, including 'false', is true. "
                "Choose this only if the value is always a boolean."
            ),
            line=line,
            original=src,
            replacement=bare,
        ),
    ]


# ---------------------------------------------------------------- removed 'docker' module
# Arguments of the removed 'docker' module with a direct counterpart in community.docker.docker_container.
_DOCKER_ARGS = {
    "name": "name",
    "image": "image",
    "command": "command",
    "hostname": "hostname",
    "privileged": "privileged",
    "restart_policy": "restart_policy",
    "memory_limit": "memory",
    "net": "network_mode",
    "detach": "detach",
    "tty": "tty",
    "stdin_open": "interactive",
}
_DOCKER_LISTS = {"ports": "published_ports", "expose": "exposed_ports", "volumes": "volumes", "links": "links",
                 "dns": "dns_servers"}  # fmt: skip
_DOCKER_STATE = {"present": "present", "started": "started", "stopped": "stopped", "absent": "absent",
                 "restarted": "started"}  # fmt: skip
_MOD = re.compile(r"^(?P<lead>\s*)(?P<dash>-\s+)?(?P<mod>docker)\s*:\s*(?P<rest>.*?)\s*$")


def _docker_args(text: str, line: int, m: re.Match[str]) -> tuple[dict[str, Any], int] | None:
    """The module's arguments (k=v on the line, or a mapping below it) and the last line they use."""
    rest = m["rest"]
    if rest:
        toks = tokens(rest)
        if toks is None or any(t.key is None for t in toks):
            return None
        return {t.key: unquote(t.value or "") for t in toks if t.key}, line
    lines = text.splitlines(keepends=True)
    own = len(m["lead"]) + (len(m["dash"]) if m["dash"] else 0)
    end = line
    for j in range(line, len(lines)):
        s = lines[j]
        if s.strip() and len(s) - len(s.lstrip(" ")) <= own:
            break
        end = j + 1
    body = "".join(lines[line:end])
    try:
        data = load_data(body) if body.strip() else {}
    except DataLoadError:
        return None
    return (data, end) if isinstance(data, dict) else None


def _docker(rule_id: str, text: str, line: int, message: str) -> list[Suggestion]:
    if "'docker'" not in message:
        return []
    m = _MOD.match(_line(text, line).rstrip("\n"))
    if not m:  # the finding may point at the task (its "- name:" line): use the one docker key in that task
        start, end = block_range(text, line)
        hits = [(n, h) for n in range(start, end + 1) if (h := _MOD.match(_line(text, n).rstrip("\n")))]
        if len(hits) != 1:
            return []
        line, m = hits[0]
    got = _docker_args(text, line, m)
    if got is None:
        return []
    args, last = got
    unknown = sorted(
        k for k in args if k not in _DOCKER_ARGS and k not in _DOCKER_LISTS and k not in ("state", "pull", "count")
    )
    if unknown or str(args.get("count", "1")) != "1" or str(args.get("state", "started")) not in _DOCKER_STATE:
        return []  # no verified mapping for every argument: edit by hand
    pad = " " * (len(m["lead"]) + (len(m["dash"]) if m["dash"] else 0) + 2)
    out = [f"{m['lead']}{m['dash'] or ''}community.docker.docker_container:\n"]
    notes = []
    for k, v in args.items():
        if k in _DOCKER_ARGS:
            out.append(f"{pad}{_DOCKER_ARGS[k]}: {_scalar(str(v)) if not isinstance(v, bool) else str(v).lower()}\n")
        elif k in _DOCKER_LISTS:
            items = v if isinstance(v, list) else [x.strip() for x in str(v).split(",") if x.strip()]
            out.append(f"{pad}{_DOCKER_LISTS[k]}:\n")
            # always double-quoted: YAML 1.1 reads e.g. 80:80 as a base-60 number
            out.extend(f"{pad}  - {json.dumps(str(i), ensure_ascii=False)}\n" for i in items)
        elif k == "state":
            out.append(f"{pad}state: {_DOCKER_STATE[str(v)]}\n")
            if str(v) == "restarted":
                out.append(f"{pad}restart: true\n")
                notes.append("state 'restarted' becomes state 'started' with restart: true.")
        elif k == "pull" and str(v) == "always":
            out.append(f"{pad}pull: true\n")
    if "state" not in args:
        out.append(f"{pad}state: started\n")
    original = lines_of(text, line, last)
    replacement = "".join(out)
    explanation = (
        "The 'docker' module was removed; community.docker.docker_container replaces it. Every argument here "
        "has a direct counterpart (ports become published_ports). Behaviour differences to check before "
        "approving: docker_container compares the running container with the task and recreates it when the "
        "configuration differs; it needs the Docker SDK for Python on the managed host; defaults for "
        "networks and image pulls follow docker_container. " + " ".join(notes)
    ).strip()
    return [
        Suggestion(
            id=_sid(rule_id, line, "docker", replacement),
            rule_id=rule_id,
            title="Use community.docker.docker_container",
            explanation=explanation,
            line=line,
            original=original,
            replacement=replacement,
        )
    ]


GENERATORS: dict[str, Callable[[str, str, int, str], list[Suggestion]]] = {
    "C214-01": _conditional,
    "F1": _conditional,
    "R6": _docker,
}


def hand_edit(rule_id: str, text: str, line: int) -> Suggestion | None:
    start, end = block_range(text, line)
    original = lines_of(text, start, end)
    if not original:
        return None
    return Suggestion(
        id=_sid(rule_id, start, end, "edit"),
        rule_id=rule_id,
        title="Edit by hand",
        explanation="Write the fixed code yourself. Only the lines shown are replaced, exactly as you write them.",
        line=start,
        original=original,
        replacement=original,
        kind="edit",
    )


def suggestions(rule_id: str, text: str, line: int, message: str) -> list[Suggestion]:
    """Candidate fixes for one finding, most specific first, always ending with the hand edit."""
    out: list[Suggestion] = []
    gen = GENERATORS.get(rule_id)
    if gen is not None:
        out.extend(gen(rule_id, text, line, message))
    edit = hand_edit(rule_id, text, line)
    if edit is not None:
        out.append(edit)
    return out


def map_line(source: str, current: str, line: int) -> int:
    """Where ``line`` of ``source`` is in ``current`` (the text after the rule changes), by an exact line
    diff: unchanged lines map one to one, a line inside a changed region maps to that region's start."""
    a, b = _lines(source), _lines(current)
    for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if i1 <= line - 1 < i2:
            return j1 + (line - 1 - i1) + 1 if tag == "equal" else min(j1 + 1, max(1, len(b)))
    return max(1, min(line, len(b)))


def suggestions_for(rule_id: str, source: str | None, current: str, line: int, message: str) -> list[Suggestion]:
    """Suggestions for a finding whose ``line`` refers to ``source`` (the original file) when the person
    reviews ``current`` (the file after the rule changes). A rule-based fix is made on the original and kept
    only where its exact lines are found in ``current``; the hand edit is made on ``current``."""
    if source is None or source == current:
        return suggestions(rule_id, current, line, message)
    out: list[Suggestion] = []
    gen = GENERATORS.get(rule_id)
    here = map_line(source, current, line)
    cur = _lines(current)
    for sug in gen(rule_id, source, line, message) if gen is not None else []:
        at, _why = _find(cur, _lines(sug.original), map_line(source, current, sug.line))
        if at is not None:
            out.append(sug.model_copy(update={"line": at + 1, "id": _sid(sug.id, at + 1)}))
    edit = hand_edit(rule_id, current, here)
    if edit is not None:
        out.append(edit)
    return out
