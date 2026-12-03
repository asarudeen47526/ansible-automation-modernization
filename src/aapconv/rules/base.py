"""The rule contract.

Every rule has ``id``, ``title``, ``tier``, ``source`` (porting guide / routing table
reference) and ``applies_to`` (file kinds), plus three entry points:

* ``detect(doc, ctx)``  report-only: what the rule would change and what it would flag.
* ``apply(doc, ctx, mut)`` edits the ruamel tree in place through the mutator; returns findings.
* ``normalise(data, ctx)`` rewrites plain data of an original the same way (used by the verifier).

All three run the same ``run()`` code with a different mutator, which is what guarantees that
apply() and normalise() agree. Rules are pure: no I/O, network, time or randomness. When a rule
is not certain, it returns a T2/T3 finding and changes nothing.
"""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from ..models import FileKind, Finding, Tier
from ..yamlio import DataMutator, Document, Mutator, Op, PatchingMutator
from .facts import Facts
from .routing import RoutingTable


@dataclass(frozen=True)
class RuleOptions:
    optional_rules: frozenset[str] = frozenset()
    r2_implicit_static: str = "import"  # "import" | "include_tasks" | "review"
    collection_versions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RuleContext:
    path: str
    kind: FileKind
    routing: RoutingTable
    custom_modules: frozenset[str] = frozenset()
    search_collections: tuple[str, ...] = ()
    options: RuleOptions = field(default_factory=RuleOptions)
    facts: Facts = field(default_factory=Facts)


class Rule(ABC):
    id: ClassVar[str]
    title: ClassVar[str]
    tier: ClassVar[Tier]
    source: ClassVar[str]
    applies_to: ClassVar[frozenset[FileKind]]
    optional: ClassVar[bool] = False
    covers: ClassVar[tuple[str, ...]] = ()  # catalogue ids (rules.yml) this rule implements
    owner_test: ClassVar[bool] = False  # its INFO findings are owner test items

    def enabled(self, ctx: RuleContext) -> bool:
        if ctx.kind not in self.applies_to:
            return False
        return not self.optional or self.id in ctx.options.optional_rules

    # ---- contract
    def detect(self, doc: Document, ctx: RuleContext) -> list[Finding]:
        scratch = doc.fresh()
        mut = PatchingMutator(doc.path, doc.text)
        findings = self.apply(scratch, ctx, mut)
        planned = [
            Finding(rule_id=c.rule_id, tier=Tier.T1, file=c.file, line=c.line, message=f"{c.before!r} -> {c.after!r}")
            for c in mut.changes
        ]
        return planned + findings

    def apply(self, doc: Document, ctx: RuleContext, mut: Mutator) -> list[Finding]:
        if not self.enabled(ctx):
            return []
        return self.run(doc.tree, ctx, mut, doc.text)

    def normalise(self, data: Any, ctx: RuleContext) -> Any:
        if not self.enabled(ctx):
            return data
        copied = copy.deepcopy(data)
        self.run(copied, ctx, DataMutator(), None)
        return copied

    @abstractmethod
    def run(self, tree: Any, ctx: RuleContext, mut: Mutator, text: str | None) -> list[Finding]: ...

    # ---- helpers for subclasses
    def finding(
        self, ctx: RuleContext, line: int, message: str, tier: Tier | None = None, cid: str | None = None
    ) -> Finding:
        return Finding(rule_id=cid or self.id, tier=tier or self.tier, file=ctx.path, line=line, message=message)

    def change(
        self, ctx: RuleContext, mut: Mutator, ops: Sequence[Op], line: int, what: str, sensitive: bool = False
    ) -> Finding | None:
        """Apply a batch of operations; on failure return a T2 finding (nothing changed)."""
        mut.sensitive = sensitive
        try:
            reason = mut.apply(ops, self.id)
        finally:
            mut.sensitive = False
        if reason is None:
            return None
        return self.finding(ctx, line, f"Not changed ({what}): {reason}. Edit manually.", Tier.T2)
