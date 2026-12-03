"""Tree edits, and the text patches that make them byte-exact.

Rules never touch text. They describe edits as operations on the tree they were given and
hand them to a ``Mutator`` as one all-or-nothing batch:

* ``RenameKey``        rename a key, keeping its value and position
* ``SetScalar``        replace a one-line scalar value
* ``RenameKeyAndSet``  both at once
* ``DeleteKey``        remove a key and its whole value
* ``InsertKey``        add a key at the end of a block mapping
* ``SetItem``          replace a one-line scalar item of a list
* ``SetBlock``         replace a key's value with a freshly rendered block (refused when the
                       old value carries comments, so nothing is silently dropped)

``PatchingMutator`` (convert) edits the ruamel tree in place *and* turns each operation into a
patch at the exact line/column ruamel recorded. The written file is the original text with only
those spans replaced. If any span cannot be located with certainty (aliases, merge keys, block
scalars, multi-line values, flow collections, ...) the whole batch is refused and the rule
reports a T2 finding instead. ``DataMutator`` (normalise) applies the same operations to plain
data, which is how the verifier rewrites an original independently of the text patches.

Every applied operation produces a ledger entry (rule, file, line, before, after); values of
``no_log`` tasks and credential-like keys are masked.
"""

from __future__ import annotations

import bisect
import datetime
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from ..models import Change

SENSITIVE_KEY = re.compile(r"(?i)(pass(word|wd)?|secret|token|api_?key|private_?key|credential)")
MASK = "****"
_PLAIN_FIRST_FORBIDDEN = set("-?:,[]{}#&*!|>'\"%@`")
_PLAIN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-/]*")


class EditError(Exception):
    """An edit that cannot be made with certainty."""


@dataclass(frozen=True, eq=False)
class RenameKey:
    mapping: Any
    old: str
    new: str


@dataclass(frozen=True, eq=False)
class SetScalar:
    mapping: Any
    key: str
    value: str | bool


@dataclass(frozen=True, eq=False)
class RenameKeyAndSet:
    mapping: Any
    old: str
    new: str
    value: str | bool


@dataclass(frozen=True, eq=False)
class DeleteKey:
    mapping: Any
    key: str


@dataclass(frozen=True, eq=False)
class InsertKey:
    mapping: Any
    key: str
    value: Any


@dataclass(frozen=True, eq=False)
class SetItem:
    seq: Any
    index: int
    value: str | bool


@dataclass(frozen=True, eq=False)
class SetBlock:
    mapping: Any
    key: str
    value: Any


Op = RenameKey | SetScalar | RenameKeyAndSet | DeleteKey | InsertKey | SetItem | SetBlock


def _op_key(op: Op) -> tuple[str, int, object]:
    """Identity of what an operation edits (two edits of one thing in a batch are refused)."""
    if isinstance(op, SetItem):
        return ("item", id(op.seq), op.index)
    if isinstance(op, InsertKey):
        return ("insert", id(op.mapping), op.key)
    key = op.old if isinstance(op, (RenameKey, RenameKeyAndSet)) else op.key
    return ("key", id(op.mapping), key)


# ---------------------------------------------------------------- tree operations
def tree_rename(m: Any, old: str, new: str) -> None:
    """Rename a key in place, keeping its position (and its recorded line/column)."""
    if isinstance(m, CommentedMap):
        keys = list(m.keys())
        pos = keys.index(old)
        value = m[old]
        lc_entry = m.lc.data.get(old)
        del m[old]
        m.insert(pos, new, value)
        if lc_entry is not None:
            m.lc.data[new] = lc_entry
        return
    items = list(m.items())
    m.clear()
    for k, v in items:
        m[new if k == old else k] = v


def _apply_tree(op: Op) -> None:
    if isinstance(op, SetItem):
        op.seq[op.index] = op.value
        return
    m = op.mapping
    if isinstance(op, RenameKey):
        tree_rename(m, op.old, op.new)
    elif isinstance(op, (SetScalar, InsertKey, SetBlock)):
        m[op.key] = op.value
    elif isinstance(op, RenameKeyAndSet):
        tree_rename(m, op.old, op.new)
        m[op.new] = op.value
    else:
        del m[op.key]


# ---------------------------------------------------------------- scalar rendering
_SAFE = YAML(typ="safe", pure=True)


def _load_scalar(token: str) -> Any:
    try:
        loaded = _SAFE.load("v: " + token)
    except Exception:  # noqa: BLE001 - any parse problem means "not the same scalar"
        return _Unparsable
    return loaded.get("v") if isinstance(loaded, dict) else _Unparsable


def _load_scalar_11(token: str) -> Any:
    """How Ansible (PyYAML, YAML 1.1) reads a plain token."""
    try:
        loaded = yaml.safe_load("v: " + token)
    except yaml.YAMLError:
        return _Unparsable
    return loaded.get("v") if isinstance(loaded, dict) else _Unparsable


class _Unparsable:
    pass


def plain_safe(s: str) -> bool:
    """True when ``s`` can be written unquoted and still reads back as the same string under
    both YAML 1.2 (ruamel) and YAML 1.1 (Ansible): ``yes``, ``0644`` or ``1e3`` are not."""
    if not s or s != s.strip() or "\n" in s or "\r" in s or "\t" in s:
        return False
    if s[0] in _PLAIN_FIRST_FORBIDDEN or ": " in s or " #" in s or s.endswith(":"):
        return False
    return bool(_load_scalar(s) == s) and bool(_load_scalar_11(s) == s)


def render_scalar(value: Any, style: str = "") -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = repr(value)
        if _load_scalar_11(text) != value or type(_load_scalar_11(text)) is not type(value):
            raise EditError(f"number {text} cannot be written exactly")
        return text
    if not isinstance(value, str):
        raise EditError(f"a {type(value).__name__} value cannot be written exactly")
    if style == "'" and "\n" not in value:
        return "'" + value.replace("'", "''") + "'"
    if style == '"' or not plain_safe(value):
        return json.dumps(value, ensure_ascii=False)
    return value


def render_key(key: Any) -> str:
    if not isinstance(key, str):
        raise EditError("non-string mapping key")
    return key if _PLAIN_KEY.fullmatch(key) and plain_safe(key) else json.dumps(key, ensure_ascii=False)


def render_block(value: Any, indent: int) -> list[str]:
    """Block-style lines for a mapping or list, each indented by ``indent`` spaces."""
    pad = " " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        if not value:
            raise EditError("empty mapping")
        for k, v in value.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{render_key(k)}:")
                lines.extend(render_block(v, indent + 2))
            else:
                lines.append(f"{pad}{render_key(k)}: {_render_inline(v)}")
        return lines
    if isinstance(value, list):
        if not value:
            raise EditError("empty list")
        for item in value:
            if isinstance(item, dict) and item:
                sub = render_block(item, indent + 2)
                lines.append(f"{pad}- {sub[0].lstrip()}")
                lines.extend(sub[1:])
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.extend(render_block(item, indent + 2))
            else:
                lines.append(f"{pad}- {_render_inline(item)}")
        return lines
    raise EditError("not a mapping or list")


def _render_inline(v: Any) -> str:
    if isinstance(v, dict):
        return "{}"
    if isinstance(v, list):
        return "[]"
    if isinstance(v, (datetime.date, datetime.datetime)):
        raise EditError("date values cannot be written exactly")
    return render_scalar(v)


# ---------------------------------------------------------------- mutators
class Mutator(ABC):
    def __init__(self) -> None:
        self.sensitive = False
        self.changes: list[Change] = []

    def apply(self, ops: Sequence[Op], rule_id: str) -> str | None:
        """Apply all operations or none. Returns None on success, otherwise the reason.

        Operations are checked in order against the keys the batch has produced so far, so a
        batch may rename ``action`` to ``args`` and then insert a new ``action``.
        """
        keys: dict[int, set[Any]] = {}
        touched: set[tuple[str, int, object]] = set()
        for op in ops:
            ident = _op_key(op)
            if ident in touched:
                return "two operations on the same key in one batch"
            touched.add(ident)
            if isinstance(op, SetItem):
                if not isinstance(op.seq, list) or not 0 <= op.index < len(op.seq):
                    return "list item not present"
                if isinstance(op.seq[op.index], (dict, list)):
                    return "list item is not a scalar"
                continue
            m = op.mapping
            if not isinstance(m, dict):
                return "target is not a mapping"
            present = keys.setdefault(id(m), set(m.keys()))
            if isinstance(op, (RenameKey, RenameKeyAndSet)):
                if op.old not in present:
                    return f"key '{op.old}' not present"
                if op.new in present:
                    return f"key '{op.new}' already present"
                present.discard(op.old)
                present.add(op.new)
            elif isinstance(op, InsertKey):
                if op.key in present:
                    return f"key '{op.key}' already present"
                present.add(op.key)
            else:
                if op.key not in present:
                    return f"key '{op.key}' not present"
                if isinstance(op, DeleteKey):
                    present.discard(op.key)
        return self._apply(ops, rule_id)

    @abstractmethod
    def _apply(self, ops: Sequence[Op], rule_id: str) -> str | None: ...


class DataMutator(Mutator):
    """Applies operations to plain data (used by normalise())."""

    def _apply(self, ops: Sequence[Op], rule_id: str) -> str | None:
        for op in ops:
            _apply_tree(op)
        return None


@dataclass(frozen=True)
class Patch:
    start: int
    end: int
    text: str


class TextIndex:
    def __init__(self, text: str) -> None:
        self.text = text
        starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                starts.append(i + 1)
        self.starts = starts

    def offset(self, line: int, col: int) -> int:
        if line < 0 or line >= len(self.starts):
            raise EditError("recorded position is outside the file")
        return self.starts[line] + col

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset) - 1

    def line_text(self, line: int) -> str:
        start = self.starts[line]
        end = self.starts[line + 1] - 1 if line + 1 < len(self.starts) else len(self.text)
        return self.text[start:end].rstrip("\r")

    def line_end(self, offset: int) -> int:
        """Offset of the end of the line containing ``offset`` (before any CR/LF)."""
        line = self.line_of(offset)
        return self.starts[line] + len(self.line_text(line))

    def lines_span(self, first: int, last: int) -> tuple[int, int]:
        start = self.starts[first]
        end = self.starts[last + 1] if last + 1 < len(self.starts) else len(self.text)
        return start, end

    def eol(self) -> str:
        return "\r\n" if "\r\n" in self.text else "\n"


def _lc(m: Any, key: Any) -> list[int]:
    lc = getattr(m, "lc", None)
    data = getattr(lc, "data", None) if lc is not None else None
    if not data or key not in data:
        raise EditError("position of the key is unknown (merge key, alias or inserted value)")
    entry = data[key]
    return [int(x) for x in entry]


def _style_of(text: str) -> str:
    return text[0] if text[:1] in ("'", '"') else ""


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


@dataclass
class _Staged:
    patches: dict[int, Patch]
    inserts: list[tuple[int, str]]


class PatchingMutator(Mutator):
    """Edits the round-trip tree and records byte-exact text patches."""

    def __init__(self, path: str, text: str) -> None:
        super().__init__()
        self.path = path
        self.idx = TextIndex(text)
        self.patches: dict[int, Patch] = {}
        self.inserts: list[tuple[int, str]] = []

    # ---- public
    @property
    def changed(self) -> bool:
        return bool(self.patches or self.inserts)

    def render(self) -> str:
        text = self.idx.text
        # Applied right to left. At one offset the replacement goes first and inserts follow in
        # reverse order, so the result reads: insert 0, insert 1, ..., replaced text.
        edits = [(p.start, 1 << 30, p.end, p.text) for p in self.patches.values()]
        edits += [(off, i, off, t) for i, (off, t) in enumerate(self.inserts)]
        for start, _order, end, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            text = text[:start] + new + text[end:]
        return text

    def _apply(self, ops: Sequence[Op], rule_id: str) -> str | None:
        staged = _Staged(dict(self.patches), list(self.inserts))
        planned: list[Change] = []
        try:
            for op in ops:
                for patch, change, supersede in self._plan(op, staged, rule_id):
                    self._stage(staged, patch, supersede)
                    planned.append(change)
        except EditError as exc:
            return str(exc)
        self.patches = staged.patches
        self.inserts = staged.inserts
        for op in ops:
            _apply_tree(op)
        self.changes.extend(planned)
        return None

    # ---- planning
    def _plan(self, op: Op, staged: _Staged, rule_id: str) -> list[tuple[Patch, Change, bool]]:
        if isinstance(op, SetItem):
            return [(*self._set_item(op.seq, op.index, op.value, staged, rule_id), False)]
        m = op.mapping
        if isinstance(op, RenameKey):
            return [(*self._rename(m, op.old, op.new, staged, rule_id), False)]
        if isinstance(op, SetScalar):
            return [(*self._set(m, op.key, op.key, op.value, staged, rule_id), False)]
        if isinstance(op, RenameKeyAndSet):
            return [
                (*self._rename(m, op.old, op.new, staged, rule_id), False),
                (*self._set(m, op.old, op.new, op.value, staged, rule_id), False),
            ]
        if isinstance(op, InsertKey):
            return [(*self._insert(m, op.key, op.value, rule_id), False)]
        if isinstance(op, SetBlock):
            return [(*self._set_block(m, op.key, op.value, rule_id), True)]
        return [(*self._delete(m, op.key, staged, rule_id), True)]

    @staticmethod
    def _stage(staged: _Staged, patch: Patch, supersede: bool) -> None:
        if patch.start == patch.end:  # an insertion
            for p in staged.patches.values():
                if p.start < patch.start < p.end:
                    raise EditError("insertion inside an earlier edit")
            staged.inserts.append((patch.start, patch.text))
            return
        existing = staged.patches.get(patch.start)
        if existing is not None and existing.end == patch.end:
            staged.patches[patch.start] = patch  # a later rule rewrites the same span again
            return
        for start, p in list(staged.patches.items()):
            if p.start < patch.end and patch.start < p.end:
                if supersede and patch.start <= p.start and p.end <= patch.end:
                    del staged.patches[start]  # the whole earlier edit is removed with this span
                    continue
                raise EditError("edit overlaps an earlier edit")
        for off, _t in staged.inserts:
            if patch.start < off < patch.end:
                raise EditError("edit would remove text inserted by an earlier edit")
        staged.patches[patch.start] = patch

    def _change(self, rule_id: str, offset: int, before: str, after: str) -> Change:
        return Change(rule_id=rule_id, file=self.path, line=self.idx.line_of(offset) + 1, before=before, after=after)

    def _mask(self, key: str, text: str) -> str:
        if self.sensitive or SENSITIVE_KEY.search(key):
            return MASK
        return text

    def _key_span(self, m: Any, key: str, staged: _Staged) -> tuple[int, int, str]:
        pos = _lc(m, key)
        start = self.idx.offset(pos[0], pos[1])
        current = staged.patches.get(start)
        text = self.idx.text
        for quote in ("", '"', "'"):
            literal = f"{quote}{key}{quote}"
            if current is not None:
                if current.text == literal:
                    return start, current.end, quote
                continue
            if text.startswith(literal, start):
                after = start + len(literal)
                rest = text[after : self.idx.line_end(start)]
                if rest.lstrip(" \t").startswith(":"):
                    return start, after, quote
        raise EditError(f"key '{key}' was not found at its recorded position")

    def _scalar_span(self, start: int, value: Any, what: str, staged: _Staged) -> tuple[int, int, str]:
        current = staged.patches.get(start)
        if current is not None:
            return start, current.end, _style_of(current.text)
        if isinstance(value, (dict, list)) or value is None:
            raise EditError(f"{what} is not a single scalar")
        text = self.idx.text
        line_end = self.idx.line_end(start)
        c = text[start] if start < len(text) else ""
        if c == '"':
            end, style = self._scan_double(start, line_end), '"'
        elif c == "'":
            end, style = self._scan_single(start, line_end), "'"
        elif c in ("|", ">"):
            raise EditError(f"{what} is a block scalar")
        elif c in ("[", "{", "&", "*", "!"):
            raise EditError(f"{what} is a flow collection, anchor, alias or tagged value")
        elif c in ("", "\n", "\r", "#"):
            raise EditError(f"{what} is empty")
        else:
            segment = text[start:line_end]
            hit = re.search(r"[ \t]#", segment)
            if hit:
                segment = segment[: hit.start()]
            end, style = start + len(segment.rstrip(" \t")), ""
            if style == "" and segment.rstrip(" \t").endswith((",", "]", "}")) and self._in_flow(start):
                raise EditError(f"{what} is inside a flow collection")
        token = text[start:end]
        if str(_load_scalar(token)) != str(value):
            raise EditError(f"{what} spans several lines or does not match its recorded text")
        return start, end, style

    def _in_flow(self, start: int) -> bool:
        line = self.idx.line_of(start)
        before = self.idx.text[self.idx.starts[line] : start]
        return "[" in before or "{" in before

    def _value_span(self, m: Any, key: str, staged: _Staged) -> tuple[int, int, str]:
        pos = _lc(m, key)
        start = self.idx.offset(pos[2], pos[3])
        return self._scalar_span(start, m[key], f"value of '{key}'", staged)

    def _scan_double(self, start: int, line_end: int) -> int:
        text, i = self.idx.text, start + 1
        while i < line_end:
            ch = text[i]
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i + 1
            i += 1
        raise EditError("quoted value continues on another line")

    def _scan_single(self, start: int, line_end: int) -> int:
        text, i = self.idx.text, start + 1
        while i < line_end:
            if text[i] == "'":
                if text[i + 1 : i + 2] == "'":
                    i += 2
                    continue
                return i + 1
            i += 1
        raise EditError("quoted value continues on another line")

    def _rename(self, m: Any, old: str, new: str, staged: _Staged, rule_id: str) -> tuple[Patch, Change]:
        start, end, quote = self._key_span(m, old, staged)
        return Patch(start, end, f"{quote}{new}{quote}"), self._change(rule_id, start, old, new)

    def _set(
        self, m: Any, key: str, label: str, value: str | bool, staged: _Staged, rule_id: str
    ) -> tuple[Patch, Change]:
        start, end, style = self._value_span(m, key, staged)
        current = staged.patches.get(start)
        before = current.text if current is not None else self.idx.text[start:end]
        after = render_scalar(value, style)
        return Patch(start, end, after), self._change(
            rule_id, start, self._mask(label, before), self._mask(label, after)
        )

    def _set_item(self, seq: Any, index: int, value: str | bool, staged: _Staged, rule_id: str) -> tuple[Patch, Change]:
        pos = _lc(seq, index)
        start = self.idx.offset(pos[0], pos[1])
        start, end, style = self._scalar_span(start, seq[index], f"list item {index}", staged)
        current = staged.patches.get(start)
        before = current.text if current is not None else self.idx.text[start:end]
        after = render_scalar(value, style)
        label = "x"
        return Patch(start, end, after), self._change(
            rule_id, start, self._mask(label, before), self._mask(label, after)
        )

    # ---- block-level edits
    def _block_end(self, m: Any, key: str) -> tuple[int, int, int]:
        """(key line, key column, last line) of a key and its whole value."""
        pos = _lc(m, key)
        key_line, key_col = pos[0], pos[1]
        value = m[key]
        last = key_line
        n_lines = len(self.idx.starts)
        for j in range(key_line + 1, n_lines):
            text_j = self.idx.line_text(j)
            stripped = text_j.strip()
            if not stripped or stripped.startswith("#"):
                continue
            ind = _indent(text_j)
            if ind > key_col or (ind == key_col and isinstance(value, list) and stripped.startswith("-")):
                last = j
                continue
            break
        return key_line, key_col, last

    def _mapping_layout(self, m: Any) -> tuple[int, int]:
        """(column of the keys, last line of the mapping) for a block mapping."""
        if not isinstance(m, CommentedMap) or not m:
            raise EditError("mapping position is unknown")
        cols, lasts = set(), []
        for k in m:
            pos = _lc(m, k)
            line = self.idx.line_text(pos[0])
            before = line[: pos[1]].rstrip()
            if before.endswith(("{", ",")):
                raise EditError("mapping is a flow mapping")
            cols.add(pos[1])
            lasts.append(self._block_end(m, k)[2])
        if len(cols) != 1:
            raise EditError("mapping keys are not aligned")
        return cols.pop(), max(lasts)

    def _insert(self, m: Any, key: str, value: Any, rule_id: str) -> tuple[Patch, Change]:
        col, last = self._mapping_layout(m)
        eol = self.idx.eol()
        if isinstance(value, (dict, list)):
            lines = [f"{' ' * col}{render_key(key)}:", *render_block(value, col + 2)]
        else:
            lines = [f"{' ' * col}{render_key(key)}: {render_scalar(value)}"]
        body = eol.join(lines)
        if last + 1 < len(self.idx.starts):
            offset = self.idx.starts[last + 1]
            new = body + eol
        else:  # last line of the file
            offset = len(self.idx.text)
            new = (body + eol) if self.idx.text.endswith("\n") else (eol + body)
        shown = self._mask(key, " ".join(x.strip() for x in lines))
        return Patch(offset, offset, new), self._change(rule_id, min(offset, len(self.idx.text) - 1), "", shown)

    def _set_block(self, m: Any, key: str, value: Any, rule_id: str) -> tuple[Patch, Change]:
        key_line, key_col, last = self._block_end(m, key)
        start = self.idx.offset(key_line, key_col)
        _, end = self.idx.lines_span(key_line, last)
        old = self.idx.text[start:end]
        if "#" in old:
            raise EditError(f"value of '{key}' contains comments that would be lost")
        eol = self.idx.eol()
        # the key as it is now (an earlier rule may have renamed it), in its original quoting
        quote = self.idx.text[start] if self.idx.text[start] in "\"'" else ""
        key_text = f"{quote}{key}{quote}" if quote else render_key(key)
        lines = render_block(value, key_col + 2)
        trailing = eol if old.endswith("\n") else ""
        new = f"{key_text}:{eol}" + eol.join(lines) + trailing
        before = " ".join(x.strip() for x in old.splitlines())
        after = " ".join(x.strip() for x in new.splitlines())
        return Patch(start, end, new), self._change(rule_id, start, self._mask(key, before), self._mask(key, after))

    def _delete(self, m: Any, key: str, staged: _Staged, rule_id: str) -> tuple[Patch, Change]:
        key_line, key_col, last = self._block_end(m, key)
        line = self.idx.line_text(key_line)
        if line[:key_col].strip():
            raise EditError(f"'{key}' shares its line with a list marker or another key")
        value = m[key]
        if value is None:
            rest = line[key_col:].split(":", 1)[1] if ":" in line[key_col:] else ""
            if rest.strip() and not rest.strip().startswith(("#", "~", "null", "Null", "NULL")):
                raise EditError(f"value of '{key}' is not where it was recorded")
        elif not isinstance(value, (dict, list)):
            self._value_span(m, key, staged)  # proves the scalar is on one line
        start, end = self.idx.lines_span(key_line, last)
        if end == len(self.idx.text) and start > 0 and not self.idx.text.endswith("\n"):
            start -= 1  # deleting the final line: also drop the newline before it
            if start > 0 and self.idx.text[start - 1] == "\r":
                start -= 1
        before = self.idx.text[start:end].strip("\r\n")
        change = self._change(rule_id, self.idx.starts[key_line], self._mask(key, before), "")
        return Patch(start, end, ""), change
