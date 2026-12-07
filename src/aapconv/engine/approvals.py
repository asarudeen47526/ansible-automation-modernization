"""Approved fixes for T2/T3 findings: exact text replacements a person approved.

Nothing here decides anything. A fix is applied only where its ``original`` text is still present,
unchanged, in the converted file (at its recorded line, or at the one place it occurs), and only when the
result is still valid YAML. Anything else leaves the file as it was and reports why.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..models import Approval
from ..yamlio import DataLoadError, Document, YamlLoadError, load_data


@dataclass(frozen=True)
class Applied:
    approval: Approval
    line: int  # 1-based line where it was applied


@dataclass(frozen=True)
class NotApplied:
    approval: Approval
    reason: str


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _bare(lines: list[str]) -> list[str]:
    """Lines without their line ending: CRLF and LF files match the same approval (a browser sends LF)."""
    return [ln.rstrip("\r\n") for ln in lines]


def _find(lines: list[str], block: list[str], line: int) -> tuple[int | None, str]:
    n = len(block)
    if not n:
        return None, "the approved fix has no original text"
    full, want = _bare(lines), _bare(block)
    hits = [i for i in range(len(full) - n + 1) if full[i : i + n] == want]
    if line - 1 in hits:
        return line - 1, ""
    if len(hits) == 1:
        return hits[0], ""
    if not hits:
        return None, "the code it replaces has changed since it was approved"
    return None, "the code it replaces now appears more than once; approve it again on the current file"


def _with_ending(block: str, eol: str) -> list[str]:
    return [ln + eol for ln in _bare(_lines(block))]


def valid_yaml(path: str, text: str) -> str | None:
    """None when ``text`` is valid YAML the way the converter and Ansible read it, else the error."""
    try:
        Document.parse(path, text)
        load_data(text)
    except (YamlLoadError, DataLoadError) as exc:
        return str(exc)
    return None


def apply_approvals(path: str, text: str, approvals: Sequence[Approval]) -> tuple[str, list[Applied], list[NotApplied]]:
    """Apply every approval that still matches; overlapping or stale approvals are not applied."""
    lines = _lines(text)
    found: list[tuple[int, int, Approval]] = []
    skipped: list[NotApplied] = []
    for a in sorted(approvals, key=lambda a: (a.line, a.approved_at)):
        block = _lines(a.original)
        at, why = _find(lines, block, a.line)
        if at is None:
            skipped.append(NotApplied(a, why))
            continue
        end = at + len(block)
        if any(at < e and s < end for s, e, _ in found):
            skipped.append(NotApplied(a, "it overlaps another approved fix for the same lines"))
            continue
        found.append((at, end, a))
    new = list(lines)
    for at, end, a in sorted(found, key=lambda x: -x[0]):
        eol = "\r\n" if new[at].endswith("\r\n") else "\n"  # keep the file's own line ending
        last_has_eol = new[end - 1].endswith("\n")
        repl = _with_ending(a.replacement, eol) if a.replacement else []
        if repl and not last_has_eol:  # the block ended the file without a final newline
            repl[-1] = repl[-1].rstrip("\r\n")
        new[at:end] = repl
    out = "".join(new)
    applied = [Applied(a, at + 1) for at, _e, a in sorted(found)]
    if applied:
        err = valid_yaml(path, out)
        if err:
            return (
                text,
                [],
                skipped + [NotApplied(x.approval, f"the result is not valid YAML ({err})") for x in applied],
            )
    return out, applied, skipped


_ITEM = r"^(\s*)-\s"


def block_range(text: str, line: int, limit: int = 80) -> tuple[int, int]:
    """The task (sequence item) that contains ``line``, as 1-based inclusive line numbers. Only used to
    prefill a hand edit; the person edits and approves the exact text."""
    lines = text.splitlines()
    if not 1 <= line <= len(lines):
        return line, line
    t = line - 1

    def indent(s: str) -> int:
        return len(s) - len(s.lstrip(" "))

    start = None
    for i in range(t, -1, -1):
        m = re.match(_ITEM, lines[i])
        if m and (i == t or len(m.group(1)) < indent(lines[t]) or not lines[t].strip()):
            start = i
            break
        if lines[i].strip() and indent(lines[i]) == 0 and not lines[i].startswith("-"):
            break
    if start is None:
        return line, line
    base = indent(lines[start])
    end = start
    for j in range(start + 1, min(len(lines), start + limit)):
        s = lines[j]
        if not s.strip():
            continue
        if indent(s) <= base:
            break
        end = j
    return start + 1, end + 1


def lines_of(text: str, start: int, end: int) -> str:
    return "".join(_lines(text)[start - 1 : end])
