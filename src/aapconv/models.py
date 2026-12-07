"""Shared data models. Every pipeline stage reads and writes these as JSON."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Tier(StrEnum):
    T1 = "T1"  # mechanical: changed automatically, recorded in the ledger
    T2 = "T2"  # needs review: left unchanged, file marked REVIEW
    T3 = "T3"  # manual work: left unchanged, file marked REVIEW
    INFO = "INFO"  # report only (forward checks, notes for the owner)


BLOCKING_TIERS = frozenset({Tier.T2, Tier.T3})


class FileKind(StrEnum):
    PLAY = "play"
    TASKS = "tasks"
    HANDLERS = "handlers"
    VARS = "vars"
    META = "meta"
    REQUIREMENTS = "requirements"
    INVENTORY = "inventory"
    VAULT = "vault"
    PLUGIN = "plugin"
    CONFIG = "config"  # ansible.cfg
    SCRIPT = "script"  # shell scripts, Makefiles, CI pipeline files
    INI_INVENTORY = "inventory-ini"
    EE = "ee"  # execution environment build files
    AMBIGUOUS = "ambiguous"
    # YAML that is not certainly Ansible content but holds Jinja that Ansible may render
    # (an unreferenced mapping file, or a Kubernetes/OpenShift manifest): findings only, never edited.
    CHECK_ONLY = "check-only"
    OTHER = "non-ansible"
    ERROR = "error"


TASK_FILE_KINDS = frozenset({FileKind.PLAY, FileKind.TASKS, FileKind.HANDLERS})
DATA_FILE_KINDS = frozenset({FileKind.VARS, FileKind.INVENTORY, FileKind.META})
TEXT_FILE_KINDS = frozenset({FileKind.PLUGIN, FileKind.CONFIG, FileKind.SCRIPT, FileKind.INI_INVENTORY, FileKind.EE})


class FileStatus(StrEnum):
    CONVERTED = "converted"
    UNCHANGED = "unchanged"
    REVIEW = "review"
    ERROR = "error"


class Verdict(StrEnum):
    CERTIFIED = "CERTIFIED"
    REVIEW = "REVIEW"


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "not-run"


class BranchResult(StrEnum):
    CERTIFIED = "CERTIFIED"  # every file certified and every check passed
    INCOMPLETE = "INCOMPLETE"  # nothing failed, but at least one check was not run
    REVIEW = "REVIEW"  # at least one file or check needs a person


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(Model):
    rule_id: str
    tier: Tier
    file: str
    line: int
    message: str

    @property
    def blocking(self) -> bool:
        return self.tier in BLOCKING_TIERS


class Change(Model):
    """One ledger entry: exactly what a rule changed."""

    rule_id: str
    file: str
    line: int
    before: str
    after: str


class Suggestion(Model):
    """A candidate fix for a T2/T3 finding, made by a deterministic generator (never applied on its own:
    a person must approve it). ``original`` is the exact text of lines ``line``..``line + n - 1``."""

    id: str
    rule_id: str
    title: str
    explanation: str
    line: int
    original: str
    replacement: str
    kind: str = "suggested"  # suggested | edit (a hand edit prefilled with the code block)


class Approval(Model):
    """A fix a person approved for one finding. Applied on the next conversion only where ``original`` is
    still found unchanged in the converted file; the ledger and the certificate name the approver."""

    id: str
    repo: str
    branch: str
    path: str
    rule_id: str
    finding: str
    line: int
    original: str
    replacement: str
    suggestion: str | None = None
    title: str = ""
    approved_by: str
    approved_at: float
    note: str = ""
    job: str = ""


class ScannedFile(Model):
    path: str
    blob: str
    mode: str
    kind: FileKind
    size: int
    error: str | None = None


class RepoFacts(Model):
    """Branch-wide facts some rules need (collected by the scanner, deterministic)."""

    var_types: dict[str, list[str]] = Field(default_factory=dict)  # name -> sorted type labels
    registered: list[str] = Field(default_factory=list)  # names used with 'register'
    dict_template_vars: list[str] = Field(default_factory=list)  # dicts with templated values
    roles_with_handlers: list[str] = Field(default_factory=list)
    uses_tags: bool = False


class BranchScan(Model):
    repo: str
    branch: str
    commit: str | None
    files: list[ScannedFile] = Field(default_factory=list)
    custom_modules: list[str] = Field(default_factory=list)
    role_collections: dict[str, list[str]] = Field(default_factory=dict)
    facts: RepoFacts = Field(default_factory=RepoFacts)
    skipped: list[str] = Field(default_factory=list)


class FileResult(Model):
    path: str
    kind: FileKind
    blob: str
    new_blob: str | None = None
    status: FileStatus
    changes: list[Change] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    collections: list[str] = Field(default_factory=list)


class BranchPlan(Model):
    repo: str
    branch: str
    commit: str | None
    files: list[FileResult] = Field(default_factory=list)
    rule_counts: dict[str, int] = Field(default_factory=dict)
    tier_counts: dict[str, int] = Field(default_factory=dict)
    collections: list[str] = Field(default_factory=list)


class BranchConversion(Model):
    repo: str
    branch: str
    source_commit: str | None
    target_branch: str | None = None
    target_commit: str | None = None
    output_dir: str | None = None
    created: bool = False
    files: list[FileResult] = Field(default_factory=list)
    requirements: FileResult | None = None
    rule_counts: dict[str, int] = Field(default_factory=dict)
    collections: list[str] = Field(default_factory=list)
    approved: list[Approval] = Field(default_factory=list)  # approved fixes applied in this conversion


class Difference(Model):
    path: str
    original: str
    converted: str


class FileVerification(Model):
    path: str
    verdict: Verdict
    differences: list[Difference] = Field(default_factory=list)
    approved: list[Difference] = Field(default_factory=list)  # data changes made by approved fixes


class IssueCategory(StrEnum):
    """How much a check finding matters for the move to ansible-core 2.16 (reporting only)."""

    BLOCKING = "blocking"  # the content will not load or run under 2.16 (syntax error, unknown module ...)
    MIGRATION = "migration"  # 2.16 deprecations and migration rules (FQCN, deprecated syntax ...)
    BEST_PRACTICE = "best-practice"  # style and best-practice rules of the chosen ansible-lint profile
    ENVIRONMENT = "environment"  # the check server lacks something (a collection): not a content problem


class CheckPart(Model):
    """One step of a check, for example syntax-check inside loads-under-2.16."""

    name: str
    label: str
    status: CheckStatus
    summary: str
    total: int | None = None  # items checked (playbooks, modules ...)
    failed: int | None = None


class CheckIssue(Model):
    """One problem a check reported, with where it is and how much it matters."""

    source: str  # syntax-check | list-tasks | collection-install | ansible-lint | ansible-doc | ...
    category: IssueCategory
    message: str
    file: str = ""
    line: int = 0
    rule: str = ""  # ansible-lint rule id, e.g. fqcn[action-core]
    severity: str = ""  # severity reported by the tool, if any


class CheckResult(Model):
    name: str
    status: CheckStatus
    summary: str
    details: list[str] = Field(default_factory=list)  # one line per problem (kept for older readers)
    title: str = ""  # plain-language name
    description: str = ""  # what passing this check proves
    parts: list[CheckPart] = Field(default_factory=list)
    issues: list[CheckIssue] = Field(default_factory=list)

    def counts(self) -> dict[str, int]:
        """Issues per category, always with all three keys."""
        out = {c.value: 0 for c in IssueCategory}
        for i in self.issues:
            out[i.category.value] += 1
        return out


class TemplateReadiness(Model):
    template_id: str
    name: str
    playbook: str
    ready: bool
    reasons: list[str] = Field(default_factory=list)


class BranchVerification(Model):
    repo: str
    branch: str
    target_commit: str | None
    files: list[FileVerification] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    templates: list[TemplateReadiness] = Field(default_factory=list)


class Certificate(Model):
    repo: str
    lob: str
    branch: str
    source_commit: str | None
    target_branch: str | None
    target_commit: str | None
    aapconv_version: str
    routing_sha256: str
    result: BranchResult
    rule_counts: dict[str, int]
    file_counts: dict[str, int]
    checks: list[CheckResult]
    templates_ready: list[TemplateReadiness]
    owner_test_items: list[str]
    review_items: list[str]
    rollback: str
    notes: list[str] = Field(default_factory=list)  # INFO findings (advisories)
    platform_checklist: list[str] = Field(default_factory=list)  # catalogue items outside the repo
    catalogue: dict[str, int] = Field(default_factory=dict)  # catalogue id -> findings + changes
    reasons: list[str] = Field(default_factory=list)  # why the result is what it is, in plain language
    approved_fixes: list[str] = Field(default_factory=list)  # fixes a person approved, with who and when
