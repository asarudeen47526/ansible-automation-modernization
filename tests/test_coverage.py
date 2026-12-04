"""Porting guide coverage: status calculation, coverage %, the data files and rule id validation."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
import yaml

from aapconv.rules.catalogue import Catalogue, load_catalogue
from aapconv.rules.coverage import (
    STATUS_LABEL,
    Coverage,
    build_report,
    coverage_percent,
    item_status,
    load_coverage,
    load_state,
    missing_rule_ids,
    parse_coverage,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
VERSIONS = ["2.10", "2.11", "2.12", "2.13", "2.14", "2.15", "2.16"]


def _cat(*rules: tuple[str, str, str]) -> Catalogue:
    return Catalogue.model_validate(
        {
            "schema_version": 1,
            "target": "t",
            "rules": [
                {
                    "id": i,
                    "version": "2.16",
                    "source": "s",
                    "scope": "playbook_yaml",
                    "change": "c",
                    "detect": "d",
                    "action": a,
                    "tier": t,
                }
                for i, a, t in rules
            ],
        }
    )


def _cov(items: list[dict[str, object]], extra: list[dict[str, object]] | None = None) -> Coverage:
    return Coverage.model_validate(
        {
            "schema_version": 1,
            "target": "t",
            "guides": [
                {
                    "version": "2.16",
                    "title": "G",
                    "url": "u",
                    "sections": [
                        {"name": "Playbook", "items": items},
                        {"name": "Modules", "no_notable_changes": True},
                    ],
                }
            ],
            "extra_groups": [{"name": "Collections", "items": extra or []}],
        }
    )


# ---------------------------------------------------------------- status and coverage %
@pytest.mark.parametrize(
    ("actions", "status"),
    [
        (["AUTO_FIX"], "auto_fix"),
        (["INFO", "AUTO_FIX", "FLAG_REVIEW"], "auto_fix"),  # any AUTO_FIX wins
        (["FLAG_REVIEW"], "review"),
        (["INFO", "FLAG_REVIEW"], "review"),
        (["INFO"], "info"),
        (["INFO", "INFO"], "info"),  # every mapped rule is INFO
        ([], "not_mapped"),
    ],
)
def test_item_status(actions: list[str], status: str) -> None:
    assert item_status(actions) == status


def test_status_labels() -> None:
    assert STATUS_LABEL == {
        "auto_fix": "Covered: auto-fix",
        "review": "Covered: review",
        "info": "Info only",
        "not_mapped": "Not mapped",
    }


def test_coverage_percent() -> None:
    # items with at least one rule / all items; Info only counts as mapped, Not mapped does not
    assert coverage_percent(["auto_fix", "review", "info", "not_mapped"]) == 75.0
    assert coverage_percent(["info", "info"]) == 100.0
    assert coverage_percent(["not_mapped", "not_mapped", "auto_fix"]) == 33.3
    assert coverage_percent(["not_mapped"]) == 0.0
    assert coverage_percent([]) == 0.0


def test_build_report_statuses_and_totals() -> None:
    cat = _cat(("A1", "AUTO_FIX", "T1"), ("F1", "FLAG_REVIEW", "T2"), ("I1", "INFO", "INFO"), ("I2", "INFO", "INFO"))
    cov = _cov(
        [
            {"id": "P-1", "text": "auto", "rules": ["A1", "I1"]},
            {"id": "P-2", "text": "review", "rules": ["F1"]},
            {"id": "P-3", "text": "info", "rules": ["I1", "I2"]},
            {"id": "P-4", "text": "nothing", "rules": []},
        ],
        [{"id": "X-1", "text": "extra", "rules": ["A1"]}],
    )
    rep = build_report(cov, cat, {"P-1": 3})
    items = {i["id"]: i for t in rep["tabs"] for s in t["sections"] for i in s["items"]}
    assert {k: v["status"] for k, v in items.items()} == {
        "P-1": "auto_fix",
        "P-2": "review",
        "P-3": "info",
        "P-4": "not_mapped",
        "X-1": "auto_fix",
    }
    assert items["P-4"]["status_label"] == "Not mapped"
    assert items["P-1"]["tiers"] == ["INFO", "T1"] and items["P-1"]["found_in"] == 3 and items["P-2"]["found_in"] == 0
    t = rep["totals"]
    assert t["items"] == 5 and t["guide_items"] == 4 and t["extra_items"] == 1
    assert t["mapped"] == 4 and t["percent"] == 80.0
    assert t["by_status"] == {"auto_fix": 2, "review": 1, "info": 1, "not_mapped": 1}
    assert [x["key"] for x in rep["tabs"]] == ["2.16", "other"]
    assert rep["tabs"][0]["sections"][1]["no_notable_changes"] is True
    assert rep["has_scan_data"] is True and build_report(cov, cat)["has_scan_data"] is False
    assert build_report(cov, cat)["tabs"][0]["sections"][0]["items"][0]["found_in"] is None


def test_subsection_names() -> None:
    cov = Coverage.model_validate(
        {
            "schema_version": 1,
            "target": "t",
            "guides": [
                {
                    "version": "2.11",
                    "title": "G",
                    "url": "u",
                    "sections": [
                        {"name": "Modules", "items": []},
                        {"name": "Modules > Modules removed", "no_notable_changes": True},
                    ],
                }
            ],
        }
    )
    s = build_report(cov, _cat())["tabs"][0]["sections"]
    assert (s[0]["level"], s[0]["parent"], s[0]["title"]) == (0, None, "Modules")
    assert (s[1]["level"], s[1]["parent"], s[1]["title"]) == (1, "Modules", "Modules removed")


# ---------------------------------------------------------------- validation
def test_unknown_rule_ids_are_reported(tmp_path: Path) -> None:
    cov = _cov(
        [{"id": "P-1", "text": "x", "rules": ["A1", "NOPE-1"]}], [{"id": "X-1", "text": "y", "rules": ["NOPE-2"]}]
    )
    assert missing_rule_ids(cov, _cat(("A1", "AUTO_FIX", "T1"))) == ["NOPE-1", "NOPE-2"]
    f = tmp_path / "coverage.yaml"
    f.write_text(yaml.safe_dump(cov.model_dump()), encoding="utf-8")
    state = load_state(f, None, "now")
    assert state.errors == {"missing_rules": ["A1", "NOPE-1", "NOPE-2"]}  # A1 is not in the real rules file either


def test_unreadable_files_are_reported(tmp_path: Path) -> None:
    state = load_state(tmp_path / "missing.yaml", None, "now")
    assert "coverage_file" in state.errors and state.coverage is None


def test_shipped_data_validates() -> None:
    state = load_state(None, None, "now")
    assert state.errors == {}


# ---------------------------------------------------------------- the shipped data files
def test_packaged_coverage_equals_data_file() -> None:
    packaged = ROOT / "src" / "aapconv" / "rules" / "coverage.yml"
    assert yaml.safe_load(packaged.read_text(encoding="utf-8")) == yaml.safe_load(
        (DATA / "porting_guide_coverage.yaml").read_text(encoding="utf-8")
    ), "copy data/porting_guide_coverage.yaml to src/aapconv/rules/coverage.yml"


def test_coverage_file_shape() -> None:
    cov = parse_coverage((DATA / "porting_guide_coverage.yaml").read_text(encoding="utf-8"))
    assert [g.version for g in cov.guides] == VERSIONS
    guide_items = [i for g in cov.guides for s in g.sections for i in s.items]
    extra = [i for g in cov.extra_groups for i in g.items]
    assert len(guide_items) == 74, "one item per bullet of the seven porting guides"
    assert len(extra) == 12
    assert [g.name for g in cov.extra_groups] == ["Changelog-only removals", "Collections", "Environment"]
    ids = [i.id for i in cov.items()]
    assert len(ids) == len(set(ids))
    for g in cov.guides:
        names = [s.name for s in g.sections]
        for s in g.sections:  # a subsection follows its parent
            if " > " in s.name:
                parent = s.name.rsplit(" > ", 1)[0]
                assert parent in names[: names.index(s.name)], f"{g.version}: {s.name} before its parent"
            assert not (s.no_notable_changes and s.items), f"{g.version}: {s.name}"
        assert any(s.no_notable_changes for s in g.sections)


def test_every_catalogue_rule_is_mapped_and_every_item_has_a_rule() -> None:
    cov, cat = load_coverage(), load_catalogue()
    assert missing_rule_ids(cov, cat) == []
    used = {r for i in cov.items() for r in i.rules}
    assert set(cat.by_id()) - used == set(), "catalogue rules not mapped to any guide item"
    rep = build_report(cov, cat)
    assert rep["totals"]["by_status"]["not_mapped"] == 0 and rep["totals"]["percent"] == 100.0


def test_guide_sections_follow_the_guides() -> None:
    cov = load_coverage()
    first = {g.version: [s.name for s in g.sections][:3] for g in cov.guides}
    assert first["2.10"] == ["Playbook", "Command Line", "Deprecated"]
    assert first["2.12"] == ["Playbook", "Python Interpreter Discovery", "Command Line"]
    g216 = next(g for g in cov.guides if g.version == "2.16")
    deprecated = [s.name for s in g216.sections if s.name.startswith("Deprecated > ")]
    assert deprecated[0] == "Deprecated > Invalid inventory variables" and len(deprecated) == 12


# ---------------------------------------------------------------- API
def _server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    monkeypatch.setenv("AAPCONV_DATA_DIR", str(tmp_path / "data"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import aapconv.web.server as server

    return importlib.reload(server)


def test_coverage_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.delenv("AAPCONV_COVERAGE_FILE", raising=False)
    server = _server(monkeypatch, tmp_path)
    d = TestClient(server.app).get("/api/coverage").json()
    assert d["errors"] == {} and d["validated_at"]
    assert [t["label"] for t in d["tabs"]] == [*VERSIONS, "Other changes"]
    assert d["totals"]["guide_items"] == 74 and d["totals"]["extra_items"] == 12
    assert d["has_scan_data"] is False
    assert set(d["rules"]) == set(load_catalogue().by_id())
    assert TestClient(server.app).get("/coverage").headers["content-type"].startswith("text/html")


def test_coverage_api_reports_unknown_rule_ids(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    raw = yaml.safe_load((DATA / "porting_guide_coverage.yaml").read_text(encoding="utf-8"))
    raw["guides"][0]["sections"][0]["items"][0]["rules"].append("ZZZ-99")
    bad = tmp_path / "bad.yaml"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    server = _server(monkeypatch, tmp_path, AAPCONV_COVERAGE_FILE=str(bad))
    d = TestClient(server.app).get("/api/coverage").json()
    assert d["errors"] == {"missing_rules": ["ZZZ-99"]}
    monkeypatch.delenv("AAPCONV_COVERAGE_FILE")
    importlib.reload(server)
