"""R7 (T3): custom modules and plugins with Python 2 syntax.

ansible-core 2.16 runs plugins on the controller's Python 3 and modules on the EE's Python 3.
A repository module or plugin that does not parse as Python 3, or imports Python 2-only
standard library modules without a fallback, is reported for manual porting. Nothing is changed.
"""

from __future__ import annotations

import ast
from typing import Any

from ..models import FileKind, Finding, Tier
from ..yamlio import Document, Mutator
from .base import Rule, RuleContext

# Standard library modules renamed or removed in Python 3 (PEP 3108).
PY2_ONLY_MODULES = frozenset(
    {
        "urllib2", "urlparse", "ConfigParser", "StringIO", "cStringIO", "cPickle", "httplib",
        "Queue", "HTMLParser", "cookielib", "Cookie", "xmlrpclib", "SimpleXMLRPCServer",
        "SocketServer", "commands", "__builtin__", "exceptions", "sets", "md5", "sha", "Tkinter",
        "anydbm", "dbhash", "dumbdbm", "gdbm", "whichdb", "copy_reg", "repr", "thread", "dummy_thread",
        "UserDict", "UserList", "UserString", "robotparser", "htmlentitydefs", "BaseHTTPServer",
        "SimpleHTTPServer", "CGIHTTPServer", "popen2", "mimetools", "rfc822", "string_escape",
    }
)  # fmt: skip
PY2_ONLY_METHODS = frozenset({"iteritems", "iterkeys", "itervalues", "has_key"})


def _guarded(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """True when the import sits in a try block that handles ImportError."""
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, ast.Try):
            for h in cur.handlers:
                names = []
                if isinstance(h.type, ast.Name):
                    names = [h.type.id]
                elif isinstance(h.type, ast.Tuple):
                    names = [e.id for e in h.type.elts if isinstance(e, ast.Name)]
                if h.type is None or {"ImportError", "ModuleNotFoundError", "Exception"} & set(names):
                    return True
        cur = parents.get(cur)
    return False


def python2_problems(source: str) -> list[tuple[int, str]]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [(exc.lineno or 1, f"does not parse as Python 3 ({exc.msg}); likely Python 2 syntax")]
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    problems: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in PY2_ONLY_MODULES and not _guarded(node, parents):
                    problems.append((node.lineno, f"imports Python 2-only module '{alias.name}'"))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top in PY2_ONLY_MODULES and not _guarded(node, parents):
                problems.append((node.lineno, f"imports from Python 2-only module '{node.module}'"))
        elif isinstance(node, ast.Attribute) and node.attr in PY2_ONLY_METHODS and isinstance(node.ctx, ast.Load):
            owner = parents.get(node)
            if isinstance(owner, ast.Call) and owner.func is node:
                problems.append((node.lineno, f"calls dict.{node.attr}(), which does not exist in Python 3"))
    return sorted(set(problems))


class R7Python2(Rule):
    id = "R7"
    title = "Custom modules or plugins with Python 2 syntax"
    tier = Tier.T3
    source = "ansible-core 2.16 requires Python 3 (controller 3.10-3.12); PEP 3108 standard library renames"
    applies_to = frozenset({FileKind.PLUGIN})
    covers = ("ENV-01",)

    def apply(self, doc: Document, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        if not self.enabled(ctx):
            return []
        return self.run(None, ctx, mut, doc.text)

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        if text is None:
            return []
        return [self.finding(ctx, line, f"Python 2 code: {msg}.") for line, msg in python2_problems(text)]
