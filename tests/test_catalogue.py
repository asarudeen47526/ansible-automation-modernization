"""rules.yml catalogue: every entry is implemented by a rule or by the platform checklist."""

from __future__ import annotations

from pathlib import Path

import yaml

from aapconv.rules.catalogue import PLATFORM, load_catalogue, platform_checklist
from aapconv.rules.order import ORDER, coverage

from conftest import FIXTURES

ROOT = Path(__file__).resolve().parents[1]


def test_packaged_catalogue_equals_project_rules_yml() -> None:
    packaged = ROOT / "src" / "aapconv" / "rules" / "catalogue.yml"
    assert yaml.safe_load(packaged.read_text(encoding="utf-8")) == yaml.safe_load(
        (ROOT / "data" / "ansible_2.9_to_2.16_rules.yaml").read_text(encoding="utf-8")
    ), "copy data/ansible_2.9_to_2.16_rules.yaml to src/aapconv/rules/catalogue.yml"


def test_every_entry_is_covered() -> None:
    cov = coverage()
    missing = [cid for cid, by in cov.items() if not by]
    assert not missing, f"catalogue ids without a rule or platform item: {missing}"


def test_covers_only_known_ids() -> None:
    ids = {e.id for e in load_catalogue().rules}
    unknown = {cid for cls in ORDER for cid in cls.covers} - ids
    assert not unknown
    assert set(PLATFORM) <= ids


def test_auto_fix_entries_have_a_changing_rule() -> None:
    by_rule = {cls.id: cls for cls in ORDER}
    for e in load_catalogue().rules:
        if e.action != "AUTO_FIX":
            continue
        rules = [r for r in coverage()[e.id] if r in by_rule]
        assert rules, f"{e.id} is AUTO_FIX but only on the platform checklist"
        assert any(list((FIXTURES / r).glob("before*")) for r in rules), f"{e.id}: no golden fixture for {rules}"


def test_platform_checklist_lists_collections() -> None:
    items = platform_checklist(["community.general"])
    assert any(i.startswith("[COL-06] community.general") for i in items)
    assert len([i for i in items if not i.startswith("[COL-06]")]) == len(PLATFORM) - 1


def test_packaged_examples_match_fixtures() -> None:
    from aapconv.rules.examples import build_examples, render

    packaged = ROOT / "src" / "aapconv" / "rules" / "examples.json"
    assert packaged.read_text(encoding="utf-8") == render(build_examples(FIXTURES)), (
        "rebuild with: python -m aapconv.rules.examples tests/fixtures"
    )


def test_every_rule_has_examples() -> None:
    from aapconv.rules.examples import load_examples

    examples = load_examples()
    missing = [cls.id for cls in ORDER if not examples.get(cls.id)]
    assert not missing, f"rules without UI examples: {missing}"
    for items in examples.values():
        for x in items:
            assert (x["after"] is None) == (x["outcome"] != "fix")


def test_web_rules_api() -> None:
    import pytest

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from aapconv.web import server

    d = TestClient(server.app).get("/api/rules").json()
    assert [r["id"] for r in d["rules"]] == [cls.id for cls in ORDER]
    assert len(d["catalogue"]) == len(load_catalogue().rules)
    r1 = next(r for r in d["rules"] if r["id"] == "R1")
    assert any(x["outcome"] == "fix" and "ansible.builtin.yum" in x["after"] for x in r1["examples"])
