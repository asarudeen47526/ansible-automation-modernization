# Project context: rule-based Ansible 2.9 → ansible-core 2.16 converter (aapconv)

## Mission
Build a deterministic, rule-based tool that converts Ansible 2.9 content (playbooks, task files, handlers, roles) so it runs on ansible-core 2.16 execution environments on AAP, and proves every conversion without running anything.
Scale: ~4,956 Bitbucket repos (Tower data), 3,728 used in the last year, 8,145 repo + branch combinations configured in job templates, ~122k playbooks on the latest-commit branch.

## Non-negotiable rules
1. Rule-based only. Every change comes from a named rule in src/aapconv/rules/. No AI/LLM calls, heuristics or guesses in the conversion path.
2. Never execute playbooks, templates, ad hoc commands or check-mode jobs against bank hosts or AAP. Verification is static only.
3. Never modify a source branch. For each source branch create a new branch aap216/<source-branch> and commit there. No pull requests, no merges, no force-pushes.
4. Deterministic and idempotent: same input gives the same output; converting converted content changes nothing.
5. Preserve the author's file: keep comments, key order, quoting, indentation and blank lines (ruamel.yaml round-trip). Change only what a rule changes.
6. Every change is recorded: rule ID, file, line, before, after. If a change cannot be made with certainty, mark the file REVIEW and do not change it.
7. AAP API is read-only: GET requests only (projects, job templates, execution environments).
8. No secrets in code, logs or reports. Tokens come from environment variables or a vault; mask credentials and no_log values.

## Pipeline: scan → plan → convert → verify → certify → report
- scan: list YAML files per repo + branch with `git ls-tree -r` (no checkout); use blob IDs to de-duplicate identical files across branches; classify files by content (play, task list, handlers, vars, meta, requirements, inventory, non-Ansible).
- plan: run all rules in report-only mode; grade findings T1 (mechanical), T2 (needs review), T3 (manual); list collections needed.
- convert: create aap216/<branch>, apply rules in a fixed order, write collections/requirements.yml (no source URLs), commit with rule counts in the message.
- verify (no execution):
  1. Equivalence: apply each rule's normalise() to the original file and compare with the converted file as data. Identical → CERTIFIED; different → REVIEW with every difference listed by path.
  2. Loads under 2.16 (inside the 2.16 EE container): `ansible-galaxy collection install -r collections/requirements.yml`, `ansible-playbook --syntax-check`, `--list-tasks`, `ansible-lint --profile production`.
  3. Modules and arguments: every module, filter, lookup and test resolves with `ansible-doc --json`; every task argument exists in the module's options or aliases.
  4. Template readiness (read-only AAP API): each template's playbook path exists on the new branch and the target 2.16 EE exists.
- certify: one certificate per repo + branch (JSON + HTML): result, rule counts, check results, templates ready to switch, items for the owner to test, rollback note.
- report: JSON metrics per LOB, repo and branch (converted, certified, review) for the AAP Lifecycle Manager utility.

## Rule contract
Each rule is one module with: id, title, tier, source (porting guide or routing table reference), applies_to (file kinds), detect(), apply() (edit the ruamel tree in place, return findings), normalise() (rewrite an original the same way, used by the verifier). Rules are pure (no I/O, network, time or randomness), idempotent, and run in the order fixed in rules/order.py. apply() and normalise() must always agree. When unsure, return a T2/T3 finding instead of changing anything. Module names come only from ansible-core's routing table (ansible/config/ansible_builtin_runtime.yml), never a hand-written map.

## Starter rule catalogue
- R1 (T1): short module name → FQCN, from the ansible-core routing table.
- R2 (T1/T2): task-level `include:` → `include_tasks:` (or `import_tasks:` when static); `include` was removed in ansible-core 2.16.
- R3 (T1): remove the `warn:` option from command/shell (removed in ansible-core 2.14).
- R4 (T1, optional): `with_items:` → `loop:` with `| flatten(levels=1)` so the same items are used.
- R5 (T1): declare every collection used in collections/requirements.yml.
- R6 (T3): module marked deprecated or removed in the routing table → REVIEW.
- R7 (T3): custom modules or plugins with Python 2 syntax → REVIEW.
- F1 (report only): forward checks for 2.19/2.20: non-boolean conditionals, templates inside templates.

## Code layout
src/aapconv/{cli.py, config.py, git/, scan/, yamlio/, rules/, engine/, verify/, certify/, report/}
tests/fixtures/<rule_id>/{before.yml, after.yml, noop.yml, review.yml}

## Tech stack and standards
Python 3.11+, ruamel.yaml, typer, pydantic v2, rich, jinja2 (HTML certificates only). Type hints everywhere, mypy --strict clean, ruff for lint and format. No network in unit tests; git, EE and AAP calls go through small wrappers that tests fake. Structured JSON logs (repo, branch, file, rule_id, outcome); never log file contents. Process repos in parallel with a bounded worker pool; every step is resumable from its JSON output.

## Tests
pytest. For every rule: golden test (before.yml → exactly after.yml as text), no-op test (noop.yml unchanged), review test (review.yml unchanged with a T2/T3 finding), idempotency test (second pass finds nothing). Verifier test: every after.yml is CERTIFIED; a copy with one deliberate behaviour change (e.g. state: restarted → started) is REVIEW with the difference path reported. Git test: the source branch is never modified and aap216/<branch> is created.

## Definition of done for any change
All tests pass; new behaviour has a test; converting twice changes nothing; the verifier certifies golden outputs and flags a deliberately broken copy; no change is made without a ledger entry.