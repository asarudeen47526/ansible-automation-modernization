"""Verifier: every golden after.yml is CERTIFIED; a deliberately broken copy is REVIEW with its path."""

from __future__ import annotations

from pathlib import Path

import pytest

from aapconv.models import Verdict
from aapconv.rules.order import all_rules, get_rules
from aapconv.verify.equivalence import data_diff, verify_file
from aapconv.yamlio import Tagged, load_data

from conftest import FIXTURES, context, load_case
from test_rules import _pairs


@pytest.mark.parametrize(("rule_id", "before", "after"), _pairs(), ids=lambda x: str(getattr(x, "name", x)))
def test_golden_outputs_are_certified(rule_id: str, before: Path, after: Path, routing) -> None:
    case = load_case(before)
    result = verify_file(
        before.name, case.text, after.read_text(encoding="utf-8"), context(case, routing), get_rules([rule_id])
    )
    assert result.verdict == Verdict.CERTIFIED, result.differences


def test_broken_copy_is_review_with_path(routing) -> None:
    case = load_case(FIXTURES / "R1" / "before.yml")
    good = (FIXTURES / "R1" / "after.yml").read_text(encoding="utf-8")
    broken = good.replace("state=restarted", "state=started")
    assert broken != good
    result = verify_file("main.yml", case.text, broken, context(case, routing), get_rules(["R1"]))
    assert result.verdict == Verdict.REVIEW
    assert [d.path for d in result.differences] == ["$[2]['ansible.builtin.service']"]
    assert "restarted" in result.differences[0].original and "started" in result.differences[0].converted


def test_collateral_key_change_is_caught(routing) -> None:
    case = load_case(FIXTURES / "R8" / "before.yml")
    good = (FIXTURES / "R8" / "after.yml").read_text(encoding="utf-8")
    broken = good.replace("become_user: apache", "become_user: root")
    result = verify_file("site.yml", case.text, broken, context(case, routing), get_rules(["R8"]))
    assert result.verdict == Verdict.REVIEW
    assert result.differences[0].path == "$[0].roles[0].become_user"


def test_comment_only_edit_is_still_certified(routing) -> None:
    case = load_case(FIXTURES / "R1" / "before.yml")
    good = (FIXTURES / "R1" / "after.yml").read_text(encoding="utf-8")
    edited = good.replace("# keep this comment", "# a different comment")
    result = verify_file("main.yml", case.text, edited, context(case, routing), get_rules(["R1"]))
    assert result.verdict == Verdict.CERTIFIED


def test_full_rule_set_certifies_sample(routing) -> None:
    from aapconv.engine.convert import build_context, convert_text
    from aapconv.models import FileKind
    from aapconv.rules.base import RuleOptions

    from conftest import SAMPLE

    rel = "playbooks/webservers.yml"
    text = (SAMPLE / rel).read_text(encoding="utf-8")
    ctx = build_context(rel, FileKind.PLAY, routing, RuleOptions())
    out = convert_text(rel, text, ctx, all_rules())
    assert verify_file(rel, text, out.text, ctx, all_rules()).verdict == Verdict.CERTIFIED


def test_types_must_match() -> None:
    # `yes` -> `1` would be a behaviour change even though True == 1 in Python
    assert data_diff({"a": True}, {"a": 1})
    assert data_diff({"a": "0644"}, {"a": 420})
    assert not data_diff({"a": 420}, load_data("a: 0644"))  # YAML 1.1 octal, as Ansible reads it


def test_vault_values_compare_by_content() -> None:
    a = load_data("pw: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3131\n")
    b = load_data("pw: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3232\n")
    assert isinstance(a["pw"], Tagged)
    diffs = data_diff(a, b)
    assert [d.path for d in diffs] == ["$.pw"]
    assert "AES256" not in diffs[0].original + diffs[0].converted  # ciphertext never reported
    assert data_diff(load_data("password: a"), load_data("password: b"))[0].original == "****"
    assert not data_diff(a, load_data("pw: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3131\n"))
