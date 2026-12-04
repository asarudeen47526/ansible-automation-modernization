"""Porting guide coverage (``coverage.yml``, a copy of the project's ``data/porting_guide_coverage.yaml``).

Every item of the Ansible 2.10-2.16 porting guides, in the guides' own structure, with the rules of the
catalogue (``catalogue.yml``) mapped to it. :func:`build_report` merges the two files for the web UI and
computes each item's status:

* ``auto_fix``  "Covered: auto-fix"  at least one mapped rule has action AUTO_FIX
* ``review``    "Covered: review"    otherwise, at least one mapped rule has action FLAG_REVIEW
* ``info``      "Info only"          every mapped rule is INFO
* ``not_mapped`` "Not mapped"        the item has no rules
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .catalogue import Catalogue, Entry, load_catalogue

STATUS_LABEL = {
    "auto_fix": "Covered: auto-fix",
    "review": "Covered: review",
    "info": "Info only",
    "not_mapped": "Not mapped",
}
OTHER_TAB = "other"


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    text: str
    rules: list[str] = Field(default_factory=list)


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    no_notable_changes: bool = False
    items: list[Item] = Field(default_factory=list)


class Guide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    title: str
    url: str
    sections: list[Section]


class ExtraGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    items: list[Item]


class Coverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int
    target: str
    guides: list[Guide]
    extra_groups: list[ExtraGroup] = Field(default_factory=list)

    def items(self) -> list[Item]:
        out = [i for g in self.guides for s in g.sections for i in s.items]
        return out + [i for g in self.extra_groups for i in g.items]


def parse_coverage(text: str) -> Coverage:
    return Coverage.model_validate(yaml.safe_load(text))


@cache
def load_coverage() -> Coverage:
    return parse_coverage(files("aapconv.rules").joinpath("coverage.yml").read_text(encoding="utf-8"))


def item_status(actions: Iterable[str]) -> str:
    """Status of an item from the actions of its mapped rules (see the module docstring)."""
    acts = set(actions)
    if not acts:
        return "not_mapped"
    if "AUTO_FIX" in acts:
        return "auto_fix"
    if "FLAG_REVIEW" in acts:
        return "review"
    return "info"


def coverage_percent(statuses: Iterable[str]) -> float:
    """Items with at least one rule, as a percentage of all items (one decimal)."""
    st = list(statuses)
    if not st:
        return 0.0
    return round(100 * sum(1 for s in st if s != "not_mapped") / len(st), 1)


def missing_rule_ids(cov: Coverage, cat: Catalogue) -> list[str]:
    """Rule ids referenced in the coverage file that are not in the rules file (sorted, unique)."""
    known = set(cat.by_id())
    return sorted({r for i in cov.items() for r in i.rules if r not in known})


def duplicate_item_ids(cov: Coverage) -> list[str]:
    seen: set[str] = set()
    dup: set[str] = set()
    for i in cov.items():
        (dup if i.id in seen else seen).add(i.id)
    return sorted(dup)


def _rule(e: Entry) -> dict[str, Any]:
    return e.model_dump()


def _item(item: Item, rules: Mapping[str, Entry], found: Mapping[str, int] | None) -> dict[str, Any]:
    entries = [rules[r] for r in item.rules if r in rules]
    status = item_status(e.action for e in entries)
    return {
        "id": item.id,
        "text": item.text,
        "rules": list(item.rules),
        "actions": sorted({e.action for e in entries}),
        "tiers": sorted({e.tier for e in entries}),
        "scopes": sorted({e.scope for e in entries}),
        "status": status,
        "status_label": STATUS_LABEL[status],
        "found_in": None if found is None else found.get(item.id, 0),
    }


def _section(name: str, no_notable: bool, items: list[dict[str, Any]], description: str = "") -> dict[str, Any]:
    parent, _, child = name.rpartition(" > ")
    return {
        "name": name,
        "title": child,
        "parent": parent or None,
        "level": name.count(" > "),
        "no_notable_changes": no_notable,
        "description": description,
        "items": items,
    }


def build_report(
    cov: Coverage,
    cat: Catalogue,
    found: Mapping[str, int] | None = None,
    *,
    errors: Mapping[str, list[str]] | None = None,
    validated_at: str | None = None,
) -> dict[str, Any]:
    """The coverage report for the UI: tabs per guide plus "Other changes", statuses, totals and rules."""
    rules = cat.by_id()
    tabs: list[dict[str, Any]] = []
    for g in cov.guides:
        tabs.append(
            {
                "key": g.version,
                "label": g.version,
                "title": g.title,
                "url": g.url,
                "sections": [
                    _section(s.name, s.no_notable_changes, [_item(i, rules, found) for i in s.items])
                    for s in g.sections
                ],
            }
        )
    tabs.append(
        {
            "key": OTHER_TAB,
            "label": "Other changes",
            "title": "Other changes (not in the porting guides)",
            "url": None,
            "sections": [
                _section(x.name, False, [_item(i, rules, found) for i in x.items], x.description)
                for x in cov.extra_groups
            ],
        }
    )
    all_items = [i for t in tabs for s in t["sections"] for i in s["items"]]
    by_status = {k: sum(1 for i in all_items if i["status"] == k) for k in STATUS_LABEL}
    guide_items = sum(len(s["items"]) for t in tabs[:-1] for s in t["sections"])
    return {
        "target": cov.target,
        "validated_at": validated_at,
        "errors": dict(errors or {}),
        "has_scan_data": found is not None,
        "totals": {
            "items": len(all_items),
            "guide_items": guide_items,
            "extra_items": len(all_items) - guide_items,
            "mapped": len(all_items) - by_status["not_mapped"],
            "percent": coverage_percent(i["status"] for i in all_items),
            "by_status": by_status,
        },
        "status_labels": STATUS_LABEL,
        "tabs": tabs,
        "rules": {rid: _rule(e) for rid, e in rules.items()},
    }


class CoverageState(BaseModel):
    """The two data files as loaded and validated at server start."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    coverage: Coverage | None
    catalogue: Catalogue | None
    errors: dict[str, list[str]]
    validated_at: str


def load_state(coverage_file: Path | None, rules_file: Path | None, validated_at: str) -> CoverageState:
    """Load both files (packaged copies unless a path is given) and validate the rule ids referenced."""
    errors: dict[str, list[str]] = {}
    cov: Coverage | None = None
    cat: Catalogue | None = None
    try:
        cov = parse_coverage(coverage_file.read_text(encoding="utf-8")) if coverage_file else load_coverage()
    except (OSError, ValueError) as exc:
        errors["coverage_file"] = [str(exc)]
    try:
        cat = (
            Catalogue.model_validate(yaml.safe_load(rules_file.read_text(encoding="utf-8")))
            if rules_file
            else load_catalogue()
        )
    except (OSError, ValueError) as exc:
        errors["rules_file"] = [str(exc)]
    if cov and cat:
        if missing := missing_rule_ids(cov, cat):
            errors["missing_rules"] = missing
        if dup := duplicate_item_ids(cov):
            errors["duplicate_items"] = dup
    return CoverageState(coverage=cov, catalogue=cat, errors=errors, validated_at=validated_at)
