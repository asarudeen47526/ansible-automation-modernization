"""The rule catalogue (``catalogue.yml``, a copy of the project's ``data/ansible_2.9_to_2.16_rules.yaml``).

Every catalogue entry is implemented in one of two ways:

* by a rule class whose ``covers`` lists the entry's id (it detects, fixes or flags it in the
  repository's files), or
* as a **platform checklist** item, for entries that cannot be decided from repository files
  (target hosts, the EE image, collection changelogs) or that need no detection at all. Those
  are printed on every certificate for the platform team.

``tests/test_catalogue.py`` fails if an entry is covered by neither.
"""

from __future__ import annotations

from functools import cache
from importlib.resources import files
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

# Entries that are decided outside the repository. Each has a reason, printed with the item.
PLATFORM: dict[str, str] = {
    "B210-02": "new fact only; nothing to change",
    "B210-04": "target operating systems are known to the platform team, not the repository",
    "B210-10": "behaviour note; nothing to change",
    "C211-07": "behaviour note; nothing to change",
    "C212-02": "new feature; nothing to change",
    "C212-03": "which hosts have both Python 2 and 3 is only known on the hosts",
    "C212-04": "EE image requirement (also noted on EE build files in the repository)",
    "C212-05": "target Python versions are only known on the hosts",
    "C212-12": "the 2.16 EE ships a newer Jinja2",
    "C213-04": "target Python versions are only known on the hosts",
    "C214-03": "EE image requirement (also noted on EE build files in the repository)",
    "C216-12": "target Python versions are only known on the hosts",
    "COL-06": "needs each collection's changelog for the versions installed in the EE",
    "ENV-02": "target Python/PowerShell versions are only known on the hosts",
    "C211-11": "behaviour note (a string filter still works); nothing to change",
    "C211-05": "EE image requirement (also noted on EE build files in the repository)",
}


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    source: str
    scope: str
    change: str
    detect: str
    action: Literal["AUTO_FIX", "FLAG_REVIEW", "INFO"]
    tier: Literal["T1", "T2", "T3", "INFO"]
    fix: str | None = None
    normalise: str | None = None


class Catalogue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int
    target: str
    rules: list[Entry]

    def by_id(self) -> dict[str, Entry]:
        return {e.id: e for e in self.rules}


@cache
def load_catalogue() -> Catalogue:
    raw = files("aapconv.rules").joinpath("catalogue.yml").read_text(encoding="utf-8")
    return Catalogue.model_validate(yaml.safe_load(raw))


def platform_checklist(collections: list[str] | None = None) -> list[str]:
    """Catalogue items for the platform team, plus one changelog item per collection used."""
    cat = load_catalogue().by_id()
    out = []
    for cid in sorted(PLATFORM):
        e = cat[cid]
        if cid == "COL-06":
            continue
        text = f"[{cid}] {e.change}"
        if e.fix:
            text += f" Action: {e.fix}"
        out.append(text)
    for coll in collections or []:
        out.append(
            f"[COL-06] {coll}: review its changelog (breaking_changes, removed_features) between the version "
            "bundled with Ansible 2.9 and the version in the 2.16 EE."
        )
    return out
