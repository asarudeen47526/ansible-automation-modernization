"""R5 (T1): declare every collection used in ``collections/requirements.yml``.

File level this rule changes nothing; it reports which collections a file needs. At branch
level ``requirements_update()`` writes ``collections/requirements.yml`` with plain
``name:`` entries (never source URLs), or appends missing names to an existing file without
touching what is already there.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ..models import TASK_FILE_KINDS, Change, FileKind, Finding, Tier
from ..yamlio import Document, Mutator, YamlLoadError
from .ansible import Action, iter_tasks, plays, task_action
from .base import Rule, RuleContext

REQUIREMENTS_PATH = "collections/requirements.yml"
IMPLICIT = frozenset({"ansible.builtin", "ansible.legacy"})


def _collection_of(name: str) -> str | None:
    parts = name.split(".")
    if len(parts) >= 3:
        coll = ".".join(parts[:2])
        return None if coll in IMPLICIT else coll
    return None


def collections_used(data: Any, kind: FileKind) -> set[str]:
    """Collections referenced by module FQCNs, module_defaults and 'collections' keywords."""
    found: set[str] = set()
    if kind not in TASK_FILE_KINDS:
        return found
    for task, _env in iter_tasks(data, kind):
        act = task_action(task)
        if isinstance(act, Action):
            coll = _collection_of(act.name)
            if coll:
                found.add(coll)
        defaults = task.get("module_defaults")
        if isinstance(defaults, dict):
            for key in defaults:
                coll = _collection_of(str(key).removeprefix("group/"))
                if coll:
                    found.add(coll)
    if kind == FileKind.PLAY:
        for play in plays(data):
            for coll in play.get("collections") or []:
                if isinstance(coll, str) and coll not in IMPLICIT:
                    found.add(coll)
    return found


class R5Collections(Rule):
    id = "R5"
    title = "Declare collections in collections/requirements.yml"
    tier = Tier.T1
    source = "Ansible docs: Installing collections (requirements.yml); AAP project collection install"
    applies_to = TASK_FILE_KINDS
    covers = ("COL-01", "COL-03")

    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]:
        return []


def render_requirements(names: Iterable[str], versions: Mapping[str, str]) -> str:
    lines = [
        "---",
        "# Collections required by this branch (aapconv R5). Pin versions to those in the target EE.",
        "collections:",
    ]
    for name in sorted(set(names)):
        lines.append(f"  - name: {name}")
        if name in versions:
            lines.append(f'    version: "{versions[name]}"')
    return "\n".join(lines) + "\n"


def requirements_update(
    existing: str | None, needed: set[str], versions: Mapping[str, str]
) -> tuple[str | None, list[Change], list[Finding]]:
    """New text for collections/requirements.yml (None = no change), ledger entries, findings."""
    if not needed:
        return None, [], []
    if existing is None:
        text = render_requirements(needed, versions)
        changes = [
            Change(rule_id="R5", file=REQUIREMENTS_PATH, line=1, before="", after=f"collection {n}")
            for n in sorted(needed)
        ]
        return text, changes, []
    try:
        doc = Document.parse(REQUIREMENTS_PATH, existing)
    except YamlLoadError as exc:
        return (
            None,
            [],
            [
                Finding(
                    rule_id="R5",
                    tier=Tier.T2,
                    file=REQUIREMENTS_PATH,
                    line=exc.line,
                    message=f"Existing requirements file cannot be parsed; add: {', '.join(sorted(needed))}",
                )
            ],
        )
    tree = doc.tree
    seq = tree.get("collections") if isinstance(tree, dict) else None
    if not isinstance(seq, list) or not seq or not hasattr(seq, "lc"):
        return (
            None,
            [],
            [
                Finding(
                    rule_id="R5",
                    tier=Tier.T2,
                    file=REQUIREMENTS_PATH,
                    line=1,
                    message=f"Existing requirements file has no block 'collections:' list; add: "
                    f"{', '.join(sorted(needed))}",
                )
            ],
        )
    present = set()
    for item in seq:
        if isinstance(item, str):
            present.add(item.strip())
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            present.add(str(item["name"]).strip())
    missing = sorted(needed - present)
    if not missing:
        return None, [], []
    # Append after the last line of the last item, using the indentation of the existing items.
    lines = existing.split("\n")
    first_line, first_col = seq.lc.item(0)
    dash_col = lines[first_line].find("-", 0, first_col + 1)
    if dash_col < 0:
        return (
            None,
            [],
            [
                Finding(
                    rule_id="R5",
                    tier=Tier.T2,
                    file=REQUIREMENTS_PATH,
                    line=first_line + 1,
                    message="Cannot determine list indentation; add collections manually.",
                )
            ],
        )
    last_line, _ = seq.lc.item(len(seq) - 1)
    end = last_line
    for j in range(last_line + 1, len(lines)):
        s = lines[j]
        if s.strip() and not s.strip().startswith("#") and (len(s) - len(s.lstrip(" "))) <= dash_col:
            break
        if s.strip():
            end = j
    pad = " " * dash_col
    eol = "\r" if lines[end].endswith("\r") else ""  # lines are re-joined with "\n"
    new_lines = []
    for name in missing:
        new_lines.append(f"{pad}- name: {name}{eol}")
        if name in versions:
            new_lines.append(f'{pad}  version: "{versions[name]}"{eol}')
    result = "\n".join(lines[: end + 1] + new_lines + lines[end + 1 :])
    changes = [
        Change(rule_id="R5", file=REQUIREMENTS_PATH, line=end + 2 + i, before="", after=f"collection {n}")
        for i, n in enumerate(missing)
    ]
    return result, changes, []
