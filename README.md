# aapconv 2.0.0: Ansible 2.9 → ansible-core 2.16 converter (Accenture accelerator)

`aapconv` converts legacy Ansible 2.9 repositories for ansible-core 2.16 / AAP 2.x at estate scale. It is deterministic and rule-based, and every change is recorded in a ledger. Each branch it converts gets a certificate.

- **Rule-based only.** There are no AI/LLM calls, heuristics or guesses. Module names come from the ansible-core 2.16 routing table, never from a hand-written map.
- **Static verification only.** It never runs playbooks, ad hoc commands or check-mode jobs against hosts or AAP.
- **Source branches are never modified.** Each source branch `B` gets a new branch `aap216/B` with one commit on top of `B`. The tool opens no pull requests, merges nothing and never force-pushes. Pushing is not built yet, so branches stay local.
- **Certain or REVIEW.** If a change can't be made with certainty, the file is left unchanged and marked REVIEW.
- **Formatting is preserved.** Edits are patches anchored to exact positions, so everything outside an edited span is byte-identical, including comments, quoting and `yes`/`no` values.
- **Deterministic and idempotent.** The same input gives the same commit id. Converting a converted branch changes nothing.
- **Read-only AAP and no secrets.** The AAP client only sends GET requests. Tokens come from environment variables, and credentials and `no_log` values are masked in every output.

## 1. Pipeline
```
scan → plan → convert → verify → certify → report
```
| Stage | What it does | Output (`<work_dir>/repos/<repo>/<branch>/`) |
|---|---|---|
| scan | Reads the branch with `git ls-tree`/`cat-file` (no checkout). Classifies every file (play, tasks, handlers, vars, meta, requirements, inventory, vault, plugin, ambiguous, check-only, non-ansible; see below) and finds repo-local modules. | `scan.json` |
| plan | Runs every rule's `detect()` and counts findings by tier. | `plan.json` |
| convert | Applies the rules in fixed order, writes `collections/requirements.yml` and commits `aap216/<branch>` with git plumbing. Identical files are converted once across all branches. | `convert.json`, `ledger.csv` |
| verify | **Equivalence**: `normalise(original) == converted`, compared as data loaded the way Ansible loads it. **Loads under 2.16**: `ansible-galaxy` install, `--syntax-check`, `--list-tasks` and `ansible-lint` inside the EE. **Modules and arguments**: `ansible-doc` resolves every module, option, filter, test and lookup. **Template readiness**: existing AAP job templates can point at `aap216/<branch>`. | `verify.json` |
| certify | **CERTIFIED** (every check passed) · **INCOMPLETE** (equivalence passed, but a check was not configured) · **REVIEW** (anything failed or needs an engineer). Includes owner test items and a rollback note. | `certify.json`, `certificate.json/.html` |
| report | Totals by LOB, repo and branch. | `<work_dir>/metrics.json` |

**What gets converted.** Only files that are certainly Ansible content:
- plays and the task and handler files they use;
- role `vars/`, `defaults/` and `meta/`, plus `group_vars/` and `host_vars/`;
- inventories, `ansible.cfg`, execution-environment files and plugins;
- stand-alone YAML mappings that a play or task loads by a literal path (`vars_files`, `include_vars`, including `{{ playbook_dir }}/…` and `{{ role_path }}/…`).

These are never touched:
- OpenShift and Kubernetes manifests (`apiVersion` + `kind`, including multi-document files and lists of resources);
- anything inside a Helm chart folder (a folder holding a `Chart.yaml`);
- CloudFormation templates and other tools' YAML (CI pipelines, Kustomize, Skaffold, docker-compose and similar);
- any YAML mapping that nothing loads.

If one of these files contains Jinja (`{{ }}`, not Helm's Go templates), it is **check-only**. The rules run on it and report what they would change as REVIEW findings, but the file is never edited, because it may be rendered by a `lookup('template', …)` that can't be traced statically.

A stage is skipped if its inputs have not changed, so an interrupted run resumes where it stopped. Use `--force` to recompute. Branches run in parallel (`workers`).

## 2. Rules
Rules run in the fixed order in `src/aapconv/rules/order.py`. Each rule's `apply()` (text patches) and `normalise()` (data) share one code path, so the verifier's expectation can't drift from what was written.

| Rule | Change | REVIEW (unchanged) when |
|---|---|---|
| R7 | Python 2 in repo plugins/modules (report only) | py2 syntax, unguarded py2-only imports, `iteritems`/`has_key` |
| R6 | Removed, deprecated or unknown modules (report only) | tombstoned or unknown module; ambiguous task |
| R2 | `include` → `import_tasks` / `include_tasks` / `import_playbook`, following the 2.9 static rules; drops `static` | inline `k=v` vars, templated `static`, `static` on other keywords |
| R3 | Removes `warn` from command/shell (args, module dict, free form) | unbalanced quoting, flow mappings |
| R8 | `sudo`/`sudo_user` → `become`/`become_user` (play, role, task) | both set, `su` |
| R9 | `always_run: yes` → `check_mode: false`; `always_run: no` removed | templated value, both set |
| R4 | *(optional)* `with_items` → `loop` + `flatten(levels=1)` | bare variable, nested lists |
| R1 | Short names → FQCN from the routing table (keys, `action`, `local_action`, `import_playbook`) | name shadowed by a repo module, `collections:` keyword in scope |
| R5 | Creates or extends `collections/requirements.yml` with the collections now used | roles-only or unusual existing format |
| F1 | Forward-compatibility notes (INFO): templated or possibly non-boolean conditionals, nested templates | n/a |

`r2_implicit_static: import` (the default) converts an `include` with no `static` setting to `import_tasks`, which is what 2.9 did. Each such case is listed as an owner test item. Set it to `review` to leave those cases unchanged instead. Set it to `include_tasks` to follow rules.yml C216-01 literally, which is a dynamic include and can change when tags, handlers and conditionals apply.

### Rules catalogue (all 72 entries)
`data/ansible_2.9_to_2.16_rules.yaml` (formerly `rules.yml`; packaged as `src/aapconv/rules/catalogue.yml`) is the porting catalogue for 2.9 → 2.16. Each entry is implemented in one of two ways:
- **A rule class.** Its `covers` lists the entry ids. Each id has fixtures in `tests/fixtures/<id>/`.
- **A platform checklist item.** These are entries that can't be decided from repository files, such as host Python versions, the EE image or collection changelogs (COL-06, one item per collection used). Every certificate lists them.

`aapconv rules --catalogue` prints the mapping. `tests/test_catalogue.py` fails in these cases:
- an id is not covered
- the packaged copy differs from `data/ansible_2.9_to_2.16_rules.yaml`
- an AUTO_FIX id has no rule with a golden fixture

| Kind | Ids | Module |
|---|---|---|
| Fix (T1) | C216-09 empty `when`, C214-01 `{{ }}` in conditionals, C212-06 `\| bool` on string booleans (type taken from the repo's own vars) | `c_conditionals.py` |
| Fix (T1) | B210-09 lookup name case, C213-03 `finalize()` | `c_jinja.py` |
| Fix (T1) | C216-03 empty `args`, C212-09 cron `reboot`, C212-01 `ANSIBLE_ASYNC_DIR` env → var, C215-03 `vars` list → mapping, C211-09 `tags: [always]` on meta in tagged files, C216-05 merge k=v + `args`, C216-04 `action:` dict | `c_tasks.py` |
| Flag / note | Jinja: C213-01, C213-02, C212-13, C212-14, C214-02, C216-06, C216-07, COL-03 (plugin collections) | `c_jinja.py` |
| Flag / note | Tasks: B210-01, B210-05, B210-06, C211-08, C212-08, C212-11, C215-01, C212-10, C211-10 | `c_tasks.py`, `c_conditionals.py` |
| Flag | Python plugins/modules: B210-07/08/11/12, C211-02/03/04/13, C212-07, C213-05, C216-08/10/11/13 | `c_python.py` |
| Flag / note | ansible.cfg: C211-01, C211-06 (values checked against the 2.16 `base.yml` in the routing snapshot), C211-12. CI scripts: B210-03, C215-02. EE files: C211-05, C212-04, C214-03. Inventory names: C216-02 | `c_files.py` |

When a fix can't be made with certainty (quotes, filters or comments in the span, a type that isn't defined in the repo), the file is marked REVIEW and left unchanged. The certificate's sections:
- **Needs review:** T2/T3 findings.
- **For the owner to test:** findings of rules marked `owner_test` (R2, C211-09, C216-05, F1).
- **Advisories:** the other INFO findings.
- **Platform checklist:** the platform-only catalogue items.
- **Catalogue hits:** per-id counts.

## 3. Install
Python 3.11 or 3.12 (ansible-core 2.16 does not support 3.13+).

**Linux / WSL** (in the Ubuntu terminal):
```bash
sudo apt update && sudo apt install -y git curl
curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env
git clone https://github.com/asarudeen47526/ansible-automation-modernization.git aapconv
cd aapconv
./aapconvctl.sh install      # .venv + dependencies + aapconv doctor
./aapconvctl.sh start        # web UI on http://127.0.0.1:8080
```
`aapconvctl.sh` controls the web UI:

| Command | What it does |
|---|---|
| `install` | Creates `.venv`, installs the dependencies and runs `aapconv doctor` |
| `start` / `stop` / `restart` | Runs the server in the background and waits until `/api/health` answers |
| `status` | Shows whether it is running and which version answers |
| `logs` | Follows the log (`~/.aapconv/server.log`) |
| `update` | Runs `git pull`, reinstalls if `pyproject.toml` or `requirements.txt` changed, then restarts |

`stop` also stops a server started by hand (`nohup aapconv serve ...`). Set `AAPCONV_PORT`, `AAPCONV_HOST` or `AAPCONV_DATA_DIR` to change the port, address or data folder.
**Docker:** `docker compose up -d --build` starts the web UI on `:8080`. The image includes a routing snapshot built at image build time.

## 4. Routing table (pin it)
Build the snapshot inside the 2.16 EE, so every run in the estate uses the same table:
```bash
aapconv routing snapshot --out routing-snapshot.json   # in the EE; sha256 is printed and recorded in certificates
aapconv routing resolve yum docker firewalld           # what a name resolves to, and why
```
Then set `routing.snapshot: routing-snapshot.json` in `aapconv.yml`.

## 5. Use
```bash
cp config/aapconv.yml aapconv.yml                        # picked up automatically (or --config / AAPCONV_CONFIG)

# one local repository, every branch, all stages + metrics
aapconv run --repo-path /path/to/repo

# the estate: a manifest of repos (see config/repos.example.yml)
aapconv mirror  --manifest repos.yml                     # bare mirrors over HTTPS, token from AAPCONV_SCM_TOKEN
aapconv run     --manifest repos.yml --fail-on-review
aapconv scan|plan|convert|verify|certify --manifest repos.yml [--repo NAME] [--branch B] [--force]
aapconv report                                           # metrics.json from all certificates

# a plain directory (no git): writes OUT/converted, ledger.csv, migration.patch, certificate.*
aapconv dir ./some-folder --out ./aapconv-output --fail-on review
# ... plus fixes a person approved for T2/T3 findings (see "Approved fixes" in section 8)
aapconv dir ./some-folder --out ./aapconv-output --approvals approvals.json

# test content that should already be converted (e.g. a checkout of aap216/main): changes nothing,
# lists every change a rule would still make, writes OUT/report.html + findings.csv; exit 1 unless it passes
aapconv test ./converted-folder --out ./aapconv-test

aapconv rules [--catalogue]                              # the rule list (+ catalogue coverage)
aapconv serve --port 8080                                # web UI (upload a .zip, files or a folder, or pull from Bitbucket/GitHub)
```
Exit codes: `0` ok · `1` review (with `--fail-on-review` / `--fail-on review`) · `2` error · `3` routing table not ready.

Review the branches it creates with `git log aap216/master` and `git diff master aap216/master`. To roll back, delete the branch. Nothing else was touched.

### Turning on the 2.16 checks
Without them, certificates top out at **INCOMPLETE** (equivalence only). In `aapconv.yml`:
```yaml
ee:   { mode: container, image: registry.example.com/ee-216:latest, engine: podman }  # runs with --network none
aap:  { url: https://aap.example.com, target_ee: ee-216 }                              # GET only; token in AAPCONV_AAP_TOKEN
# or offline: aap: { templates_file: aap-export.json }  (job_templates / projects / execution_environments)
```

## 6. Configuration
`config/aapconv.yml` documents every setting. The environment variables are:

| Variable | Purpose |
|---|---|
| `AAPCONV_CONFIG` | Settings file if there is no `./aapconv.yml` |
| `AAPCONV_AAP_TOKEN` | Read-only AAP token (name configurable in `aap.token_env`) |
| `AAPCONV_SCM_TOKEN` | Token for `aapconv mirror` |
| `AAPCONV_DATA_DIR` | Web UI jobs, settings and connectors (default `~/.aapconv`) |
| `AAPCONV_SECRET_KEY` | Fernet key for stored SCM tokens (default: auto key file `.secret.key`, mode 600) |
| `AAPCONV_MAX_UPLOAD_MB`, `AAPCONV_MAX_UPLOAD_FILES`, `AAPCONV_PARALLEL_JOBS` | Web upload limit (500 MB), files per upload (50000) and concurrent jobs (2) |
| `AAPCONV_COVERAGE_FILE`, `AAPCONV_RULES_FILE` | Use these coverage / rules files instead of the packaged copies (Coverage page) |

Logs are JSON lines (`<work_dir>/logs/aapconv.jsonl`) with a fixed set of fields. File contents and values are never logged.

## 7. Development
```bash
python -m pytest -q             # golden / no-op / review / idempotency per rule, verifier, git, scan, checks, CLI, web
pip install -e '.[e2e]'         # browser tests of the UI (tests/test_ui.py); skipped without Playwright or a browser.
                                # They use an installed Edge or Chrome, or run `playwright install chromium` once.
ruff check src tests && ruff format --check src tests
mypy --strict src/aapconv
```
Each rule's fixtures live in `tests/fixtures/<rule_id>/{before,after,noop,review}.<ext>` (`.yml`, or `.py` / `.cfg` / `.sh` / `.ini` for non-YAML kinds), and the first line of each fixture is an `# aapconv-test:` header. To add a rule, put it in `rules/`, register it in `rules/order.py` and add its fixtures. The tests require them.
After changing fixtures, rebuild the UI examples with `python -m aapconv.rules.examples tests/fixtures` (a test fails if `rules/examples.json` is out of date).

The EE and AAP sit behind wrappers (`verify/runner.py` `CommandRunner`, `verify/aap.py` `AapClient`). The tests use fakes, so they need neither.

## 8. Web UI
`aapconv serve` runs the same engine on an upload (a repository .zip, individual files, or a whole folder) or an SCM branch. Each run produces a converted ZIP, `migration.patch`, a certificate (`report.html`, `certificate.json`), the ledger (`findings.csv`) and `results.json`. Set up SCM connectors in **Settings**. Tokens are encrypted, are never returned by the API, and reach git only through a private askpass helper.

The page has a top bar (tool name and a global search: a file path, or a rule ID such as `R1` or `C212-06`) and a slim left navigation. The selected page uses the full width below the top bar.

- **Conversions** (`/`, the home page): every file of the latest run of each repo + branch.
  - A summary strip shows repos, repo + branch combinations, files scanned, and Certified / Review / Not converted counts.
  - Filters: LOB, repo, branch, status, rule ID (a catalogue ID also matches the rules that implement it), finding tier and file path search.
  - The table is sortable and paged on the server (`GET /api/files`).
  - Filters, sort, page and scroll position are kept in the URL, so refresh and Back restore them.
  - Selecting a row opens the **file drawer** (`?file=<id>`; Back or Esc closes it, and previous/next move through the rows). It has these tabs:
    - **Diff**: original vs `aap216/<branch>`, side by side or unified, each changed block marked with the rule that made it.
    - **Findings**: selecting a finding scrolls the diff to its line. T2/T3 findings have a **Fix…** button (see *Approved fixes* below).
    - **Checks**: equivalence, syntax-check, ansible-lint, modules and arguments, and template readiness, with the output lines about this file.
    - **Certificate**: the certificate summary, with JSON/HTML downloads.
- **Coverage** (`/coverage`): every item of the 2.10–2.16 porting guides, in each guide's own sections and order, plus "Other changes" (changelog-only removals, collections, environment).
  - Each item shows its mapped rules (green auto-fix, amber review, grey info), tier, status and "Found in N files" from the latest runs.
  - Data comes from `data/porting_guide_coverage.yaml` and `data/ansible_2.9_to_2.16_rules.yaml` (packaged as `rules/coverage.yml` and `rules/catalogue.yml`), merged by `GET /api/coverage`. Nothing is fetched from docs.ansible.com at runtime.
  - At start the server checks that every rule ID in the coverage file exists in the rules file. The page shows an error banner if not.
  - Status: *Covered: auto-fix* if any mapped rule is AUTO_FIX, else *Covered: review* if any is FLAG_REVIEW, else *Info only* if all are INFO, and *Not mapped* without rules. Coverage % = items with at least one rule / all items.
- **Runs** (`/runs`): start a conversion (upload or SCM branch, optional LOB) and follow each run: progress, certificate, downloads.
  - Upload accepts one `.zip`, any number of individual files, or a folder (select or drag and drop; the folder structure is kept).
  - A single top-level folder becomes the repository root and its name the repository name. For loose files, give a name or it is taken from the file.
  - API: `POST /api/jobs/upload` with `file` (one .zip) or `files` (repeated) plus `paths` (each file's relative path, for folders) and optional `name`, `mode`, `lob`.
  - Paths are checked: no absolute paths, no `..`, no duplicates. A .zip can't be mixed with other files.
- **Test converted** (`/test`): upload converted files, a folder or a .zip, or pick an `aap216/<branch>` branch, and test it (mode `test`).
  - Nothing is changed. Every edit a rule would still make is a blocking finding, "Not yet converted: R1 would change …", on its line.
  - The same checks then run on the files exactly as uploaded: equivalence, plus syntax-check, ansible-lint and module/argument resolution when enabled in Settings.
  - Result: **PASSED**, or **NEEDS WORK** with the files still to convert. Each run has a test report, a JSON report and a findings CSV.
  - Test runs are listed only on this page and never replace a conversion on Conversions. Open their files with "Open files in Conversions" (`/?job=<id>`).
- **Rules & examples**, **Architecture** and **Settings**: as before.
  - Settings → *Install collections for the checks* (`install_collections`, default on) runs `ansible-galaxy collection install -r collections/requirements.yml` in the check workspace before the 2.16 checks. A collection that is not installed on the check server is reported as **Not checked (server)**, never as a content failure.

### Approved fixes (T2/T3)
The rules change only what they can change with certainty. T2/T3 findings leave the file unchanged and marked REVIEW. To fix them without editing the repository by hand:

1. Open the file, go to the **Findings** tab and select **Fix…** on the finding.
2. Choose a fix:
   - a **rule-based suggestion**, where one exists. It is deterministic and shows what changes in behaviour. Currently available: `C214-01`/`F1` (a `when` with `{{ }}` becomes a bare expression, with or without `| bool`) and `R6` (`docker` becomes `community.docker.docker_container`, only when every argument has a direct counterpart);
   - or **Edit by hand**, available for every T2/T3 finding, prefilled with the task.
3. Enter **Approved by** (free text; there is no SSO yet) and an optional note, such as a change ticket, then approve. The server accepts the approval only if the lines it replaces are exactly those shown and the result is still valid YAML. Approvals are stored per repository and branch in `DATA/approvals.json` and can be revoked.
4. Select **Apply approved fixes (new run)**. A new conversion of the same source (kept as `source.zip` in the run) applies the rules, then each approved fix, then every rule again on the approved text, and re-runs every check.

How the fixes are applied safely:
- A fix is applied only where its original lines are still present unchanged. If they changed, or appear more than once, the file stays REVIEW with the reason.
- Equivalence proves that the only changes beyond the rules are the approved ones.
- The certificate lists each fix under **Approved fixes**: file, line, rule, who approved it, when, and the note. The ledger records it as rule `APPROVED`.
- Test mode never applies approvals.

API: `GET /api/approvals?job=&path=`, `POST /api/approvals`, `DELETE /api/approvals/{id}`, `POST /api/jobs/{id}/apply-approvals`. CLI: `aapconv dir SRC --out OUT --approvals approvals.json`, where the file is a JSON list in the `approvals.json` format.

The UI is plain HTML, CSS and JavaScript (`web/static/`, no build step). The side drawer (`js/drawer.js`) is one reusable component:
- `role="dialog"`, with focus trapped inside and returned on close.
- Resizable between 35% and 70% of the width, and full screen below 1024px.

The coverage file follows the guides at the time it was written: 74 guide items (one per bullet) and 12 extra items. Several sections of the 2.16 guide are empty and are shown as "No notable changes". After editing `data/porting_guide_coverage.yaml`, copy it to `src/aapconv/rules/coverage.yml` (a test fails if they differ).
