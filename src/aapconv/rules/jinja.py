"""Jinja analysis for rules: parse only (nothing is ever rendered)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

import jinja2
from jinja2 import nodes

_ENV = jinja2.Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])  # noqa: S701 - parse only

# A plain variable reference: name, attributes, constant indexes. No filters, calls or operators.
PLAIN_REF = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[[0-9]+\]|\['[A-Za-z0-9_\-]+'\]|\[\"[A-Za-z0-9_\-]+\"\])*"
)
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
LOOKUP_CALLS = frozenset({"lookup", "query", "q"})


def is_templated(s: object) -> bool:
    return isinstance(s, str) and ("{{" in s or "{%" in s)


def parse_template(source: str) -> nodes.Template | None:
    try:
        return _ENV.parse(source)
    except jinja2.TemplateSyntaxError:
        return None


def parse_expression(expr: str) -> nodes.Template | None:
    return parse_template("{{ " + expr + " }}")


def parse_any(value: str, conditional: bool) -> nodes.Template | None:
    """A conditional is a bare expression (it may also embed templates); other strings are templates."""
    if conditional and not is_templated(value):
        return parse_expression(value)
    return parse_template(value)


@dataclass(frozen=True)
class PluginUse:
    kind: str  # "filter" | "test" | "lookup"
    name: str
    node: nodes.Node


def plugin_uses(tree: nodes.Node) -> Iterator[PluginUse]:
    for node in tree.find_all((nodes.Filter, nodes.Test, nodes.Call)):
        if isinstance(node, nodes.Filter) and node.name:
            yield PluginUse("filter", node.name, node)
        elif isinstance(node, nodes.Test) and node.name:
            yield PluginUse("test", node.name, node)
        elif isinstance(node, nodes.Call) and isinstance(node.node, nodes.Name) and node.node.name in LOOKUP_CALLS:
            first = node.args[0] if node.args else None
            if isinstance(first, nodes.Const) and isinstance(first.value, str):
                yield PluginUse("lookup", first.value, node)


def kwarg_names(node: nodes.Filter | nodes.Test | nodes.Call) -> set[str]:
    return {str(kw.key) for kw in node.kwargs if isinstance(kw, nodes.Keyword)}


def const_arg(node: nodes.Filter | nodes.Test | nodes.Call, index: int) -> object:
    if len(node.args) > index:
        arg = node.args[index]
        if isinstance(arg, nodes.Const):
            return arg.value
    return None


def template_blocks(s: str) -> list[tuple[int, int, str]] | None:
    """(start, end, inner) of every ``{{ ... }}`` block; None for ``{%``/``{#`` or nesting."""
    if "{%" in s or "{#" in s:
        return None
    out = []
    i = 0
    while True:
        a = s.find("{{", i)
        if a < 0:
            break
        b = s.find("}}", a + 2)
        if b < 0 or "{{" in s[a + 2 : b]:
            return None
        out.append((a, b + 2, s[a + 2 : b].strip()))
        i = b + 2
    if "}}" in s[i:]:
        return None
    return out
