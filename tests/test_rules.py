"""Per-rule tests: golden, no-op, review and idempotency, plus apply()/normalise() agreement."""

from __future__ import annotations

from pathlib import Path

import pytest

from aapconv.models import BLOCKING_TIERS, Tier
from aapconv.rules.order import ORDER, get_rules
from aapconv.rules.r5_collections import requirements_update
from aapconv.verify.equivalence import data_diff
from aapconv.yamlio import load_data

from conftest import FIXTURES, context, load_case, run_rules

RULE_IDS = [cls.id for cls in ORDER]
REPORT_ONLY = {cls.id for cls in ORDER if cls.tier == Tier.INFO}


def _pairs() -> list[tuple[str, Path, Path]]:
    out = []
    for rule_dir in sorted(p for p in FIXTURES.iterdir() if p.is_dir() and p.name in RULE_IDS):
        if rule_dir.name == "R5":
            continue
        for before in sorted(rule_dir.glob("before*.yml")):
            after = before.with_name(before.name.replace("before", "after", 1))
            out.append((rule_dir.name, before, after))
    return out


def _files(name: str) -> list[tuple[str, Path]]:
    out = []
    for rule_dir in sorted(p for p in FIXTURES.iterdir() if p.is_dir() and p.name in RULE_IDS):
        if rule_dir.name == "R5":
            continue
        out.extend((rule_dir.name, p) for p in sorted(rule_dir.glob(f"{name}.*")))
    return out


def test_every_rule_has_fixtures() -> None:
    for rule_id in RULE_IDS:
        d = FIXTURES / rule_id
        assert d.is_dir(), f"missing tests/fixtures/{rule_id}"
        names = {p.stem for p in d.iterdir()}
        assert {"noop", "review"} <= names, f"{rule_id} needs noop and review fixtures"


@pytest.mark.parametrize(("rule_id", "before", "after"), _pairs(), ids=lambda x: str(getattr(x, "name", x)))
def test_golden(rule_id: str, before: Path, after: Path, routing) -> None:
    case = load_case(before)
    out = run_rules(case, routing, [rule_id])
    assert out.text == after.read_bytes().decode("utf-8")
    assert out.result.changes, "a golden case must change something"
    assert {c.rule_id for c in out.result.changes} == {rule_id}
    assert not [f for f in out.result.findings if f.tier in BLOCKING_TIERS]


@pytest.mark.parametrize(("rule_id", "before", "after"), _pairs(), ids=lambda x: str(getattr(x, "name", x)))
def test_idempotent(rule_id: str, before: Path, after: Path, routing) -> None:
    case = load_case(after)
    out = run_rules(case, routing, [rule_id])
    assert out.text == case.text
    assert out.result.changes == []


@pytest.mark.parametrize(("rule_id", "before", "after"), _pairs(), ids=lambda x: str(getattr(x, "name", x)))
def test_apply_and_normalise_agree(rule_id: str, before: Path, after: Path, routing) -> None:
    case = load_case(before)
    rule = get_rules([rule_id])[0]
    normalised = rule.normalise(load_data(case.text), context(case, routing))
    assert data_diff(normalised, load_data(after.read_text(encoding="utf-8"))) == []


@pytest.mark.parametrize(("rule_id", "path"), _files("noop"), ids=lambda x: str(getattr(x, "name", x)))
def test_noop(rule_id: str, path: Path, routing) -> None:
    case = load_case(path)
    out = run_rules(case, routing, [rule_id])
    assert out.text == case.text
    assert out.result.changes == []
    assert not [f for f in out.result.findings if f.rule_id == rule_id and f.tier in BLOCKING_TIERS]


@pytest.mark.parametrize(("rule_id", "path"), _files("review"), ids=lambda x: str(getattr(x, "name", x)))
def test_review(rule_id: str, path: Path, routing) -> None:
    case = load_case(path)
    out = run_rules(case, routing, [rule_id])
    assert out.text == case.text, "a review case must not be changed"
    assert out.result.changes == []
    mine = [f for f in out.result.findings if f.rule_id == rule_id]
    if rule_id in REPORT_ONLY:
        assert mine and all(f.tier == Tier.INFO for f in mine)
    else:
        assert any(f.tier in BLOCKING_TIERS for f in mine)


def test_detect_reports_without_changing(routing) -> None:
    from aapconv.yamlio import Document

    case = load_case(FIXTURES / "R1" / "before.yml")
    doc = Document.parse("x.yml", case.text)
    findings = get_rules(["R1"])[0].detect(doc, context(case, routing))
    assert [f for f in findings if f.tier == Tier.T1]
    assert "yum" in doc.tree[0]  # the tree given to detect() is not modified


# ---------------------------------------------------------------- R5 (requirements file)
@pytest.mark.parametrize("name", ["before", "noop", "review"])
def test_r5_requirements(name: str) -> None:
    case = load_case(FIXTURES / "R5" / f"{name}.yml")
    text, changes, findings = requirements_update(case.text, set(case.needed), {})
    if name == "before":
        assert text == (FIXTURES / "R5" / "after.yml").read_text(encoding="utf-8")
        assert [c.after for c in changes] == ["collection ansible.posix", "collection community.mysql"]
        again = requirements_update(text, set(case.needed), {})
        assert again == (None, [], [])
    elif name == "noop":
        assert (text, changes, findings) == (None, [], [])
    else:
        assert text is None and findings and findings[0].tier == Tier.T2


def test_r5_new_file_has_no_source_urls() -> None:
    text, changes, _ = requirements_update(None, {"community.general", "ansible.posix"}, {"ansible.posix": "1.5.4"})
    assert text is not None
    data = load_data(text)
    assert data["collections"] == [{"name": "ansible.posix", "version": "1.5.4"}, {"name": "community.general"}]
    assert "source" not in text and "http" not in text
    assert len(changes) == 2


# ---------------------------------------------------------------- whole sample, all rules
def test_all_rules_idempotent_on_sample(routing) -> None:
    from aapconv.engine.convert import build_context, convert_text
    from aapconv.models import FileKind
    from aapconv.rules.base import RuleOptions
    from aapconv.rules.order import all_rules

    from conftest import SAMPLE

    cases = {
        "playbooks/webservers.yml": FileKind.PLAY,
        "playbooks/patching.yml": FileKind.PLAY,
        "site.yml": FileKind.PLAY,
        "roles/webserver/tasks/main.yml": FileKind.TASKS,
        "roles/webserver/handlers/main.yml": FileKind.HANDLERS,
    }
    for rel, kind in cases.items():
        text = (SAMPLE / rel).read_text(encoding="utf-8")
        ctx = build_context(rel, kind, routing, RuleOptions(), frozenset({"cmdb_update"}))
        first = convert_text(rel, text, ctx, all_rules())
        second = convert_text(rel, first.text, ctx, all_rules())
        assert second.text == first.text, rel
        assert second.result.changes == [], rel
