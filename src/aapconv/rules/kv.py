"""Free-form ``key=value`` module arguments, tokenised the way Ansible splits them.

Quotes and Jinja expressions keep their spaces; a string whose quotes or braces do not balance
cannot be tokenised with certainty and yields ``None``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .ansible import Action

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Token:
    start: int
    end: int
    text: str
    key: str | None  # set for key=value tokens
    value: str | None  # raw value text (quotes kept)


def tokens(s: str) -> list[Token] | None:
    spans: list[tuple[int, int]] = []
    i, n = 0, len(s)
    quote: str | None = None
    depth = 0
    start = 0
    while i < n:
        c, two = s[i], s[i : i + 2]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif two in ("{{", "{%", "{#"):
            depth += 1
            i += 2
            continue
        elif two in ("}}", "%}", "#}") and depth:
            depth -= 1
            i += 2
            continue
        elif c in "\"'" and depth == 0:
            quote = c
        elif c.isspace() and depth == 0:
            if start < i:
                spans.append((start, i))
            start = i + 1
        i += 1
    if quote or depth:
        return None
    if start < n:
        spans.append((start, n))
    out = []
    for a, b in spans:
        text = s[a:b]
        key, sep, value = text.partition("=")
        if sep and _KEY.fullmatch(key):
            out.append(Token(a, b, text, key, value))
        else:
            out.append(Token(a, b, text, None, None))
    return out


def unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


@dataclass(frozen=True)
class ModuleArgs:
    args: dict[str, Any]  # known arguments (k=v values are strings)
    free: str  # free-form part (e.g. the command of command/shell)
    certain: bool  # False when a free-form string could not be tokenised


def module_args(task: dict[Any, Any], act: Action) -> ModuleArgs:
    """Arguments of the module call, read-only: mapping form, k=v form and ``args:`` merged."""
    args: dict[str, Any] = {}
    free_parts: list[str] = []
    certain = True
    raw = task.get(act.key)
    if act.form == "dict" and isinstance(raw, dict):
        args.update({str(k): v for k, v in raw.items() if k != "module"})
    elif isinstance(raw, dict):
        args.update({str(k): v for k, v in raw.items()})
    elif isinstance(raw, str):
        s = (
            raw.split(None, 1)[1]
            if act.form == "string" and len(raw.split(None, 1)) > 1
            else (raw if act.form != "string" else "")
        )
        toks = tokens(s)
        if toks is None:
            certain = False
        else:
            for t in toks:
                if t.key is not None and t.value is not None:
                    args[t.key] = unquote(t.value)
                else:
                    free_parts.append(t.text)
    extra = task.get("args")
    if isinstance(extra, dict):
        args.update({str(k): v for k, v in extra.items()})
    return ModuleArgs(args, " ".join(free_parts), certain)


def rewrite_kv(s: str, edits: dict[str, str | None]) -> str | None:
    """Replace ``key=...`` tokens: ``edits[key]`` is the new ``k=v`` text, or None to remove it.

    Returns None when the string cannot be tokenised or a key appears more than once.
    """
    toks = tokens(s)
    if toks is None:
        return None
    seen = [t.key for t in toks if t.key in edits]
    if len(seen) != len(set(seen)):
        return None
    out, keep_from = [], 0
    for t in toks:
        if t.key not in edits:
            continue
        new = edits[t.key]
        if new is None:
            cut = t.start
            while cut > keep_from and s[cut - 1].isspace():
                cut -= 1
            out.append(s[keep_from:cut])
        else:
            out.append(s[keep_from : t.start] + new)
        keep_from = t.end
    out.append(s[keep_from:])
    return "".join(out)
