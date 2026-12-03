"""Custom modules and plugins (Python): B210-07, B210-08, B210-11, B210-12, C211-02, C211-03,
C211-04, C212-07, C213-05, C216-08, C216-10, C216-11, C216-13.

All report only: the code is parsed (``ast``), never imported or run. Files that do not parse
as Python 3 are reported by R7 (ENV-01) and skipped here.
"""

from __future__ import annotations

import ast
import re
import sys
from typing import Any

from ..models import FileKind, Finding, Tier
from ..yamlio import Mutator
from .base import Rule, RuleContext

MODULE_PATH = re.compile(r"(?:^|/)(?:library|plugins/modules)/")
ACTION_PATH = re.compile(r"(?:^|/)(?:action_plugins|plugins/action)/")
TEST_PATH = re.compile(r"(?:^|/)(?:test_plugins|plugins/test)/")
FILTER_LOOKUP_PATH = re.compile(r"(?:^|/)(?:filter_plugins|lookup_plugins|plugins/filter|plugins/lookup)/")
CALLBACK_PATH = re.compile(r"(?:^|/)(?:callback_plugins|plugins/callback)/")
FILE_COMMON = frozenset(
    {"src", "follow", "force", "content", "backup", "remote_src", "regexp", "delimiter", "directory_mode"}
)
PRIVATE_METHODS = frozenset(
    {
        "_check_argument_types", "_check_argument_values", "_check_arguments", "_check_mutually_exclusive",
        "_check_required_arguments", "_check_required_by", "_check_required_if", "_check_required_one_of",
        "_check_required_together", "_check_type_bits", "_check_type_bool", "_check_type_bytes",
        "_check_type_dict", "_check_type_float", "_check_type_int", "_check_type_jsonarg", "_check_type_list",
        "_check_type_path", "_check_type_raw", "_check_type_str", "_count_terms", "_get_wanted_type",
        "_handle_aliases", "_handle_no_log_values", "_handle_options", "_set_defaults", "_set_fallbacks",
    }
)  # fmt: skip
PRIVATE_PARAMETERS = frozenset({"list_no_log_values", "list_deprecations", "handle_aliases"})
PLUGIN_CLASSES = frozenset({"FilterModule", "LookupModule", "TestModule"})


def _parse(text: str | None) -> ast.Module | None:
    if not text:
        return None
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def _names(tree: ast.AST) -> set[str]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _first_line(tree: ast.AST, pred: Any) -> int:
    lines = [getattr(n, "lineno", 1) for n in ast.walk(tree) if pred(n)]
    return min(lines) if lines else 1


class _PyRule(Rule):
    applies_to = frozenset({FileKind.PLUGIN})
    path: re.Pattern[str] | None = None

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        if self.path is not None and not self.path.search(ctx.path):
            return []
        module = _parse(text)
        if module is None:
            return []
        return [self.finding(ctx, line, msg) for line, msg in self.check(module)]

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        raise NotImplementedError


def _attr_lines(tree: ast.AST, names: frozenset[str] | set[str]) -> list[tuple[int, str]]:
    out = []
    for n in ast.walk(tree):
        name = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else None
        if name in names:
            out.append((getattr(n, "lineno", 1), str(name)))
    return sorted(set(out))


class B210_07FileCommonArgs(_PyRule):
    id = "B210-07"
    title = "add_file_common_args no longer adds undocumented options"
    tier = Tier.T3
    source = "ansible-base 2.10 porting guide > Noteworthy module changes"
    covers = ("B210-07",)
    path = MODULE_PATH

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        uses = any(
            isinstance(n, ast.keyword)
            and n.arg == "add_file_common_args"
            and isinstance(n.value, ast.Constant)
            and n.value.value is True
            for n in ast.walk(tree)
        )
        if not uses:
            return []
        declared = {
            k.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Dict)
            for k in n.keys
            if isinstance(k, ast.Constant) and isinstance(k.value, str)
        }
        read: dict[str, int] = {}
        for n in ast.walk(tree):
            key = None
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Attribute) and n.value.attr == "params":
                if isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
                    key = n.slice.value
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get"
                and (isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "params")
                and n.args
                and isinstance(n.args[0], ast.Constant)
                and isinstance(n.args[0].value, str)
            ):
                key = n.args[0].value
            if key in FILE_COMMON and key not in declared:
                read.setdefault(key, getattr(n, "lineno", 1))
        return [
            (
                line,
                f"module reads '{k}' from add_file_common_args, which no longer adds it; declare it in argument_spec.",
            )
            for k, line in sorted(read.items())
        ]


class B210_08ModuleImports(_PyRule):
    id = "B210-08"
    title = "Module Python libraries on managed nodes"
    tier = Tier.INFO
    source = "ansible-base 2.10 porting guide > Noteworthy module changes"
    covers = ("B210-08",)
    path = MODULE_PATH

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        stdlib = set(getattr(sys, "stdlib_module_names", ()))
        found: dict[str, int] = {}
        for n in ast.walk(tree):
            mods = []
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                mods = [n.module]
            for m in mods:
                top = m.split(".")[0]
                if top not in stdlib and top not in ("ansible", "__future__", "ansible_collections"):
                    found.setdefault(top, getattr(n, "lineno", 1))
        if not found:
            return []
        return [
            (
                min(found.values()),
                f"imports {', '.join(sorted(found))}: install them system-wide or on "
                "PYTHONPATH on managed nodes (modules no longer load from the working directory).",
            )
        ]


class B210_11FileCommonArguments(_PyRule):
    id = "B210-11"
    title = "FILE_COMMON_ARGUMENTS removed"
    tier = Tier.T3
    source = "ansible-base 2.10 porting guide > Noteworthy plugin changes"
    covers = ("B210-11",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return [
            (line, "uses FILE_COMMON_ARGUMENTS, whose undocumented keys were removed.")
            for line, _ in _attr_lines(tree, {"FILE_COMMON_ARGUMENTS"})
        ][:1]


class B210_12ExecuteModuleFqcn(_PyRule):
    id = "B210-12"
    title = "Action plugins should call modules by FQCN"
    tier = Tier.T2
    source = "ansible-base 2.10 porting guide > Action plugins should use FQCN"
    covers = ("B210-12",)
    path = ACTION_PATH

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        out = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_execute_module":
                values = [k.value for k in n.keywords if k.arg == "module_name"] + n.args[:1]
                for v in values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str) and "." not in v.value:
                        out.append(
                            (
                                n.lineno,
                                f"_execute_module(module_name='{v.value}'): use the FQCN "
                                f"(for example ansible.builtin.{v.value}).",
                            )
                        )
        return out


class C211_02TypesDispatcher(_PyRule):
    id = "C211-02"
    title = "_CHECK_ARGUMENT_TYPES_DISPATCHER deprecated"
    tier = Tier.T2
    source = "ansible-core 2.11 porting guide > Deprecated"
    covers = ("C211-02",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return [
            (
                line,
                "uses _CHECK_ARGUMENT_TYPES_DISPATCHER; use ansible.module_utils.common.parameters."
                "DEFAULT_TYPE_VALIDATORS.",
            )
            for line, _ in _attr_lines(tree, {"_CHECK_ARGUMENT_TYPES_DISPATCHER"})
        ]


class C211_03PrivateMethods(_PyRule):
    id = "C211-03"
    title = "Private AnsibleModule methods removed"
    tier = Tier.T3
    source = "ansible-core 2.11 porting guide > Breaking Changes > AnsibleModule"
    covers = ("C211-03",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return [
            (
                n.lineno,
                f"calls {n.func.attr}(), removed from AnsibleModule; use "
                "ansible.module_utils.common.validation or ArgumentSpecValidator.",
            )
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in PRIVATE_METHODS
        ]


class C211_04PrivateParameters(_PyRule):
    id = "C211-04"
    title = "common.parameters helpers are private"
    tier = Tier.T3
    source = "ansible-core 2.11 porting guide > Breaking Changes > common.parameters"
    covers = ("C211-04",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        out = []
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("module_utils.common.parameters"):
                for a in n.names:
                    if a.name in PRIVATE_PARAMETERS:
                        out.append((n.lineno, f"imports {a.name}, now private; use ArgumentSpecValidator.validate()."))
        return out


class C212_07RemoteChecksum(_PyRule):
    id = "C212-07"
    title = "ActionBase._remote_checksum() removed"
    tier = Tier.T3
    source = "ansible-core 2.12 porting guide > Deprecated; AAP 2.5 removed features"
    covers = ("C212-07",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return [
            (line, "calls _remote_checksum(); use _execute_remote_stat().")
            for line, _ in _attr_lines(tree, {"_remote_checksum"})
        ]


class C213_05FetchUrl(_PyRule):
    id = "C213-05"
    title = "fetch_url returns the HTTPError as the response"
    tier = Tier.T3
    source = "ansible-core 2.13 porting guide > Breaking Changes"
    covers = ("C213-05",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        responses: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                f = n.value.func
                fname = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                if fname == "fetch_url":
                    for t in n.targets:
                        if isinstance(t, ast.Tuple) and t.elts and isinstance(t.elts[0], ast.Name):
                            responses.add(t.elts[0].id)
                        elif isinstance(t, ast.Name):
                            responses.add(t.id)
        if not responses:
            return []
        out = []
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Compare)
                and isinstance(n.left, ast.Name)
                and n.left.id in responses
                and any(isinstance(op, (ast.Is, ast.IsNot)) for op in n.ops)
                and any(isinstance(c, ast.Constant) and c.value is None for c in n.comparators)
            ):
                out.append(
                    (
                        n.lineno,
                        f"'{n.left.id} is None' after fetch_url: since 2.13 the HTTPError is "
                        "returned as the response; check info['status'] >= 400.",
                    )
                )
            elif isinstance(n, ast.ExceptHandler) and isinstance(n.type, ast.Name) and n.type.id == "AttributeError":
                out.append(
                    (
                        n.lineno,
                        "AttributeError handling around a fetch_url response; since 2.13 check info['status'] >= 400.",
                    )
                )
        return out


class C216_08TemplarPrivate(_PyRule):
    id = "C216-08"
    title = "Templar private attributes deprecated"
    tier = Tier.T3
    source = "ansible-core 2.16 porting guide > Deprecated > Templar"
    covers = ("C216-08",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        out = []
        for n in ast.walk(tree):
            if not isinstance(n, ast.Attribute):
                continue
            owner = ast.unparse(n.value).lower()
            if n.attr == "_available_variables" or (n.attr in ("_loader", "environment") and "templar" in owner):
                out.append(
                    (
                        n.lineno,
                        f"uses {ast.unparse(n)}; use available_variables, copy_with_new_env() or "
                        "template(..., overrides=...).",
                    )
                )
        return out


class C216_10TestPlugins(_PyRule):
    id = "C216-10"
    title = "Test plugins must return booleans"
    tier = Tier.T3
    source = "ansible-core 2.16 porting guide > Deprecated > Non-boolean test plugin results"
    covers = ("C216-10",)
    path = TEST_PATH

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return [(1, "custom test plugin: every test must return a bool (an error from 2.23); wrap results in bool().")]


class C216_11UnknownTypes(_PyRule):
    id = "C216-11"
    title = "Filters/lookups returning custom classes"
    tier = Tier.T3
    source = "ansible-core 2.16 porting guide > Deprecated > Templating of unknown types"
    covers = ("C216-11",)
    path = FILTER_LOOKUP_PATH

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        out = []
        for n in tree.body:
            if isinstance(n, ast.ClassDef) and n.name not in PLUGIN_CLASSES:
                bases = " ".join(ast.unparse(b) for b in n.bases)
                if not re.search(r"Error|Exception|Warning", bases):
                    out.append(
                        (
                            n.lineno,
                            f"defines class {n.name}: if a filter or lookup returns it, 2.16 warns "
                            "about templating an unknown type. Return built-in types.",
                        )
                    )
        return out


class C216_13RemovedInternals(_PyRule):
    id = "C216-13"
    title = "shared_loader_obj and FileLock removed"
    tier = Tier.T3
    source = "Red Hat AAP 2.5 removed features (ansible-core)"
    covers = ("C216-13",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        out = [
            (n.value.lineno if hasattr(n.value, "lineno") else 1, "passes shared_loader_obj=, removed from Templar.")
            for n in ast.walk(tree)
            if isinstance(n, ast.keyword) and n.arg == "shared_loader_obj"
        ]
        out += [(line, "uses FileLock, removed from ansible-core.") for line, _ in _attr_lines(tree, {"FileLock"})][:1]
        return out


class C211_13Callbacks(_PyRule):
    id = "C211-13"
    title = "Callback plugins and plugin option choices"
    tier = Tier.T3
    source = "ansible-core 2.11 porting guide > Plugins"
    covers = ("C211-13",)

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        return []

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        module = _parse(text)
        if module is None:
            return []
        out = []
        if MODULE_PATH.search(ctx.path):
            return []
        if CALLBACK_PATH.search(ctx.path):
            out.append(
                self.finding(
                    ctx,
                    1,
                    "custom callback plugin: since 2.11 meta tasks reach "
                    "v2_playbook_on_task_start; check it handles them.",
                )
            )
        if text and re.search(r"^\s*choices\s*:", text, re.M) and re.search(r"DOCUMENTATION\s*=", text):
            out.append(
                self.finding(
                    ctx,
                    _first_line(module, lambda n: False),
                    "plugin options declare 'choices', "
                    "which are validated since 2.11; check configured values are allowed.",
                )
            )
        return out
