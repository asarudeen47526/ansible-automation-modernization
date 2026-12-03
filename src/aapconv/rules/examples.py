"""Rule examples for the web UI, taken from the test fixtures (``tests/fixtures/<rule id>/``).

The packaged ``examples.json`` is generated from the fixtures, so every example shown in the UI
is a case the test suite proves: ``before*`` converts to the matching ``after*``, ``review*`` is
left unchanged and flagged, ``noop*`` is left unchanged with no finding.
``tests/test_catalogue.py`` fails if ``examples.json`` is out of date. Rebuild it with::

    python -m aapconv.rules.examples tests/fixtures
"""

from __future__ import annotations

import json
import sys
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

HEADER = "# aapconv-test:"
LANG = {".yml": "yaml", ".yaml": "yaml", ".py": "python", ".cfg": "ini", ".ini": "ini", ".sh": "shell"}
OUTCOME_ORDER = {"fix": 0, "review": 1, "noop": 2}


def _strip_header(text: str) -> tuple[str, str]:
    """(file kind from the fixture header, text without the header line)."""
    first, _, rest = text.partition("\n")
    if not first.startswith(HEADER):
        return "", text
    meta = dict(i.split("=", 1) for i in first[len(HEADER) :].split() if "=" in i)
    return meta.get("kind", ""), rest


def build_examples(fixtures: Path) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for d in sorted(p for p in fixtures.iterdir() if p.is_dir() and p.name != "routing"):
        items: list[dict[str, Any]] = []
        for f in sorted(d.iterdir()):
            stem, ext = f.stem, f.suffix
            prefix = stem.split("-", 1)[0]
            # The same files tests/test_rules.py exercises: before*.yml, review.*, noop.*
            if not ((prefix == "before" and ext == ".yml") or stem in ("review", "noop")):
                continue
            kind, before = _strip_header(f.read_bytes().decode("utf-8"))
            item: dict[str, Any] = {
                "outcome": "fix" if prefix == "before" else prefix,
                "name": stem.split("-", 1)[1] if "-" in stem else "",
                "file_kind": kind,
                "lang": LANG.get(ext, "text"),
                "before": before,
                "after": None,
            }
            if prefix == "before":
                after = f.with_name("after" + stem[len("before") :] + ext)
                if not after.exists():
                    continue
                item["after"] = _strip_header(after.read_bytes().decode("utf-8"))[1]
            items.append(item)
        items.sort(key=lambda i: (OUTCOME_ORDER[i["outcome"]], i["name"]))
        if items:
            out[d.name] = items
    return out


@cache
def load_examples() -> dict[str, list[dict[str, Any]]]:
    res = files("aapconv.rules").joinpath("examples.json")
    if not res.is_file():
        return {}
    data: dict[str, list[dict[str, Any]]] = json.loads(res.read_text(encoding="utf-8"))
    return data


def render(data: dict[str, list[dict[str, Any]]]) -> str:
    return json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":  # pragma: no cover
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures")
    dest = Path(__file__).with_name("examples.json")
    dest.write_text(render(build_examples(src)), encoding="utf-8", newline="\n")
    print(f"{sum(map(len, build_examples(src).values()))} examples -> {dest}")
