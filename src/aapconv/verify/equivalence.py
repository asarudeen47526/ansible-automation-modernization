"""Check 1, equivalence: normalise(original) must equal converted, compared as data.

The original is loaded the way Ansible loads it (YAML 1.1), every enabled rule's normalise()
is applied in the fixed order, and the result is compared with the converted file loaded the
same way. Identical -> CERTIFIED. Different -> REVIEW, with every difference listed by path.

This is independent of the text patches: a wrong patch, a collateral edit or a hand edit of the
converted file all show up as differences.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from ..models import Approval, Difference, FileVerification, Verdict
from ..rules.base import Rule, RuleContext
from ..yamlio import DataLoadError, Tagged, load_data
from ..yamlio.edit import MASK, SENSITIVE_KEY

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_DIFFERENCES = 200


def normalise_all(data: Any, ctx: RuleContext, rules: Sequence[Rule]) -> Any:
    for rule in rules:
        data = rule.normalise(data, ctx)
    return data


def _child(path: str, key: Any) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    if isinstance(key, str) and _IDENT.fullmatch(key):
        return f"{path}.{key}"
    return f"{path}[{key!r}]"


def _show(value: Any, path: str) -> str:
    if SENSITIVE_KEY.search(path):
        return MASK
    if isinstance(value, Tagged):
        return f"<{value.tag} value>"
    if isinstance(value, dict):
        return f"<mapping with {len(value)} keys>"
    if isinstance(value, list):
        return f"<list of {len(value)}>"
    text = repr(value)
    return text if len(text) <= 160 else text[:157] + "..."


def data_diff(expected: Any, actual: Any, path: str = "$") -> list[Difference]:
    out: list[Difference] = []
    _diff(expected, actual, path, out)
    return out


def _same_scalar(a: Any, b: Any) -> bool:
    # Types must match too: True == 1 in Python, but `yes` -> `1` is a behaviour change.
    return type(a) is type(b) and bool(a == b)


def _diff(a: Any, b: Any, path: str, out: list[Difference]) -> None:
    if len(out) >= MAX_DIFFERENCES:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                out.append(
                    Difference(path=_child(path, k), original=_show(a[k], _child(path, k)), converted="<missing>")
                )
        for k in b:
            if k not in a:
                out.append(
                    Difference(path=_child(path, k), original="<missing>", converted=_show(b[k], _child(path, k)))
                )
        for k in a:
            if k in b:
                _diff(a[k], b[k], _child(path, k), out)
        return
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(Difference(path=path, original=_show(a, path), converted=_show(b, path)))
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            _diff(x, y, _child(path, i), out)
        return
    if isinstance(a, Tagged) and isinstance(b, Tagged):
        # Compared whole and reported by tag only: !vault content never reaches a report.
        if a.tag != b.tag or data_diff(a.value, b.value):
            out.append(Difference(path=path, original=_show(a, path), converted=_show(b, path)))
        return
    if not _same_scalar(a, b):
        out.append(Difference(path=path, original=_show(a, path), converted=_show(b, path)))


def verify_file(
    path: str, original_text: str, converted_text: str, ctx: RuleContext, rules: Sequence[Rule]
) -> FileVerification:
    try:
        original = load_data(original_text)
        converted = load_data(converted_text)
    except DataLoadError as exc:
        return FileVerification(
            path=path,
            verdict=Verdict.REVIEW,
            differences=[Difference(path="$", original="<parse>", converted=str(exc))],
        )
    expected = normalise_all(original, ctx, rules)
    diffs = data_diff(expected, converted)
    return FileVerification(path=path, verdict=Verdict.CERTIFIED if not diffs else Verdict.REVIEW, differences=diffs)


def verify_approved(
    path: str,
    original_text: str,
    converted_text: str,
    ctx: RuleContext,
    rules: Sequence[Rule],
    approvals: Sequence[Approval],
) -> FileVerification:
    """Equivalence for a file with approved fixes, in three exact steps:

    1. the rules' text changes equal normalise(original), as for every file;
    2. the approved fixes re-apply to that text exactly as recorded (same original lines);
    3. the converted file equals normalise(approved text), so nothing else changed.

    The data changes the approved fixes make are listed separately (``approved``): they change behaviour on
    purpose and are named in the certificate with who approved them.
    """
    from ..engine.approvals import apply_approvals  # local: engine imports verify
    from ..engine.convert import convert_text

    try:
        original = load_data(original_text)
        converted = load_data(converted_text)
    except DataLoadError as exc:
        return FileVerification(
            path=path,
            verdict=Verdict.REVIEW,
            differences=[Difference(path="$", original="<parse>", converted=str(exc))],
        )
    by_rules = convert_text(path, original_text, ctx, rules).text
    diffs = data_diff(normalise_all(original, ctx, rules), load_data(by_rules))
    approved_text, applied, skipped = apply_approvals(path, by_rules, approvals)
    for x in skipped:
        diffs.append(
            Difference(path="$", original=f"approved fix {x.approval.id}", converted=f"not re-applied: {x.reason}")
        )
    approved_data = load_data(approved_text)
    diffs += data_diff(normalise_all(approved_data, ctx, rules), converted)
    return FileVerification(
        path=path,
        verdict=Verdict.CERTIFIED if not diffs else Verdict.REVIEW,
        differences=diffs[:MAX_DIFFERENCES],
        approved=data_diff(load_data(by_rules), approved_data) if applied else [],
    )
