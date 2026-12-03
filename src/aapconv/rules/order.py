"""The fixed order in which rules run. Changing it changes output: bump the version.

1. Report-only rules on Python, ansible.cfg, scripts, EE files and inventories (any order).
2. R6 sees module names before R1 qualifies them.
3. R2 (include) first among the fixes: later rules then see include_tasks/import_tasks.
4. Conditionals: C216-09 removes empty ``when``; C214-01 removes ``{{ }}``; C212-06 then sees
   the bare variable and appends ``| bool``.
5. Jinja fixes, then key-level fixes (R3, C216-03, R8, R9, C212-09, C212-01, C215-03, C211-09).
6. R4 (optional), then R1 qualifies module names.
7. After R1: C216-05 and C216-04 rebuild the module/action mapping, so they write the FQCN.
8. Read-only rules last: R5 (collections), COL-03, the flags and F1.
"""

from __future__ import annotations

from .base import Rule
from .c_conditionals import (
    C211_10VirtualizationFacts,
    C212_06BareStringBooleans,
    C212_10HostnameBefore,
    C214_01ConditionalTemplates,
    C216_09EmptyWhen,
)
from .c_files import (
    B210_03GalaxyLogin,
    C211_01Jinja2Native,
    C211_05EEBuild,
    C211_06ConfigChoices,
    C211_12SharedCache,
    C215_02GalaxySearch,
    C216_02InventoryVarNames,
)
from .c_jinja import (
    B210_09LookupCase,
    C212_13SetFilters,
    C212_14PasswordHash,
    C213_01OutsideArithmetic,
    C213_02ReprUndefined,
    C213_03Finalize,
    C214_02LazyDictDefined,
    C216_06BoolOnStructured,
    C216_07FromYamlStructured,
    COL03PluginCollections,
)
from .c_python import (
    B210_07FileCommonArgs,
    B210_08ModuleImports,
    B210_11FileCommonArguments,
    B210_12ExecuteModuleFqcn,
    C211_02TypesDispatcher,
    C211_03PrivateMethods,
    C211_04PrivateParameters,
    C211_13Callbacks,
    C212_07RemoteChecksum,
    C213_05FetchUrl,
    C216_08TemplarPrivate,
    C216_10TestPlugins,
    C216_11UnknownTypes,
    C216_13RemovedInternals,
)
from .c_tasks import (
    B210_01BooleanKeywords,
    B210_05FileMode,
    B210_06GpgCheck,
    C211_08AptKey,
    C211_09MetaTags,
    C212_01AsyncDir,
    C212_08CronName,
    C212_09CronReboot,
    C212_11PipInterpreter,
    C215_01RepeatedIncludeRole,
    C215_03VarsList,
    C216_03EmptyArgs,
    C216_04ActionMapping,
    C216_05KvWithArgs,
)
from .f1_forward import F1Forward
from .r1_fqcn import R1Fqcn
from .r2_include import R2Include
from .r3_warn import R3Warn
from .r4_loop import R4Loop
from .r5_collections import R5Collections
from .r6_deprecated import R6Deprecated
from .r7_python2 import R7Python2
from .r8_become import R8Become
from .r9_always_run import R9AlwaysRun

ORDER: tuple[type[Rule], ...] = (
    # 1. other files (report only)
    R7Python2,
    B210_07FileCommonArgs,
    B210_08ModuleImports,
    B210_11FileCommonArguments,
    B210_12ExecuteModuleFqcn,
    C211_02TypesDispatcher,
    C211_03PrivateMethods,
    C211_04PrivateParameters,
    C211_13Callbacks,
    C212_07RemoteChecksum,
    C213_05FetchUrl,
    C216_08TemplarPrivate,
    C216_10TestPlugins,
    C216_11UnknownTypes,
    C216_13RemovedInternals,
    C211_01Jinja2Native,
    C211_06ConfigChoices,
    C211_12SharedCache,
    B210_03GalaxyLogin,
    C215_02GalaxySearch,
    C211_05EEBuild,
    C216_02InventoryVarNames,
    # 2.
    R6Deprecated,
    # 3.
    R2Include,
    # 4.
    C216_09EmptyWhen,
    C214_01ConditionalTemplates,
    C212_06BareStringBooleans,
    # 5.
    B210_09LookupCase,
    C213_03Finalize,
    R3Warn,
    C216_03EmptyArgs,
    R8Become,
    R9AlwaysRun,
    C212_09CronReboot,
    C212_01AsyncDir,
    C215_03VarsList,
    C211_09MetaTags,
    # 6.
    R4Loop,
    R1Fqcn,
    # 7.
    C216_05KvWithArgs,
    C216_04ActionMapping,
    # 8.
    R5Collections,
    COL03PluginCollections,
    B210_01BooleanKeywords,
    B210_05FileMode,
    B210_06GpgCheck,
    C211_08AptKey,
    C212_08CronName,
    C212_10HostnameBefore,
    C211_10VirtualizationFacts,
    C212_11PipInterpreter,
    C212_13SetFilters,
    C212_14PasswordHash,
    C213_01OutsideArithmetic,
    C213_02ReprUndefined,
    C214_02LazyDictDefined,
    C215_01RepeatedIncludeRole,
    C216_06BoolOnStructured,
    C216_07FromYamlStructured,
    F1Forward,
)


def all_rules() -> list[Rule]:
    return [cls() for cls in ORDER]


def rule_ids() -> list[str]:
    return [cls.id for cls in ORDER]


def get_rules(ids: list[str] | None = None) -> list[Rule]:
    """Rules in the fixed order, optionally restricted to ``ids``."""
    if ids is None:
        return all_rules()
    unknown = set(ids) - set(rule_ids())
    if unknown:
        raise ValueError(f"Unknown rule id(s): {', '.join(sorted(unknown))}")
    return [cls() for cls in ORDER if cls.id in ids]


def coverage() -> dict[str, list[str]]:
    """Catalogue id -> the rules implementing it (or 'platform checklist')."""
    from .catalogue import PLATFORM, load_catalogue

    out: dict[str, list[str]] = {e.id: [] for e in load_catalogue().rules}
    for cls in ORDER:
        for cid in cls.covers:
            out.setdefault(cid, []).append(cls.id)
    for cid in PLATFORM:
        out.setdefault(cid, []).append("platform checklist")
    return out
