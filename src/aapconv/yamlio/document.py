"""ruamel.yaml round-trip documents.

The round-trip tree keeps the line/column of every key and value. Rules edit this tree and
the edit layer (``yamlio.edit``) turns each edit into a patch anchored at those positions,
so everything a rule does not touch stays byte-identical.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class YamlLoadError(Exception):
    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line = line
        self.message = message


def rt_yaml() -> YAML:
    """A fresh round-trip loader (ruamel YAML objects are not thread-safe)."""
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.allow_duplicate_keys = True
    return y


@dataclass
class Document:
    path: str
    text: str
    tree: Any

    @classmethod
    def parse(cls, path: str, text: str) -> Document:
        try:
            tree = rt_yaml().load(text)
        except YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            line = (mark.line + 1) if mark is not None else 1
            problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
            raise YamlLoadError(line, f"YAML could not be parsed: {problem}") from exc
        return cls(path=path, text=text, tree=tree)

    @classmethod
    def text_only(cls, path: str, text: str) -> Document:
        return cls(path=path, text=text, tree=None)

    def fresh(self) -> Document:
        if self.tree is None:
            return Document.text_only(self.path, self.text)
        return Document.parse(self.path, self.text)
