"""Scope: only Ansible content is converted. OpenShift/Kubernetes manifests, Helm charts,
CloudFormation and other tools' YAML are never edited; YAML that is not certainly Ansible but
holds Jinja is check-only (findings, no edits)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aapconv.config import Settings
from aapconv.engine.branch import Converter
from aapconv.models import FileKind, FileStatus, Tier
from aapconv.rules.routing import RoutingTable
from aapconv.scan import DirSource, scan_source
from aapconv.scan.classify import RepoRefs, classify, collect_refs

DC = """apiVersion: apps.openshift.io/v1
kind: DeploymentConfig
metadata:
  name: web
spec:
  replicas: 2
"""
DC_JINJA = (
    DC
    + """  template:
    spec:
      containers:
        - name: web
          image: "{{ lookup('Env', 'IMAGE') }}"
"""
)
HELM_TEMPLATE = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "chart.fullname" . }}
spec:
  replicas: {{ .Values.replicaCount }}
"""
MULTI_DOC = "apiVersion: v1\nkind: Service\nmetadata:\n  name: a\n---\napiVersion: v1\nkind: ConfigMap\n"
CFN = 'AWSTemplateFormatVersion: "2010-09-09"\nResources:\n  B:\n    Type: AWS::S3::Bucket\n    Name: !Ref X\n'
K8S_LIST = "- apiVersion: v1\n  kind: Secret\n- apiVersion: v1\n  kind: ConfigMap\n"


def _none(_: str) -> str | None:
    return None


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize(
    ("path", "text", "kind"),
    [
        ("openshift/dc.yml", DC, FileKind.OTHER),
        ("openshift/dc.yml", DC_JINJA, FileKind.CHECK_ONLY),
        ("k8s/deploy.yaml", HELM_TEMPLATE, FileKind.OTHER),  # Go template, not Jinja
        ("k8s/all.yaml", MULTI_DOC, FileKind.OTHER),  # several documents: not an error any more
        ("k8s/list.yml", K8S_LIST, FileKind.OTHER),  # not a task list
        ("cfn/stack.yaml", CFN, FileKind.OTHER),
        ("kustomization.yaml", "resources: [a.yml]\n", FileKind.OTHER),
        ("config/application.yml", "server:\n  port: 8080\n", FileKind.OTHER),  # nobody loads it
        ("config/app.yml", "url: '{{ base }}/x'\n", FileKind.CHECK_ONLY),  # Jinja, nobody loads it
        ("vars/common.yml", "a: 1\n", FileKind.OTHER),
        # certain Ansible locations keep their kind, whatever the content
        ("group_vars/all.yml", "a: '{{ b }}'\n", FileKind.VARS),
        ("roles/r/defaults/main.yml", "apiVersion: v1\nkind: x\n", FileKind.VARS),
        ("roles/r/tasks/main.yml", "- name: t\n  command: /bin/true\n", FileKind.TASKS),
        ("site.yml", "- hosts: all\n  tasks: []\n", FileKind.PLAY),
    ],
)
def test_classify_scope(path: str, text: str, kind: FileKind) -> None:
    assert classify(path, text, _none)[0] == kind


def test_referenced_mapping_is_vars() -> None:
    refs = RepoRefs(vars_files=frozenset({"vars/common.yml"}), vars_dirs=frozenset({"env"}))
    assert classify("vars/common.yml", "a: 1\n", _none, refs)[0] == FileKind.VARS
    assert classify("env/prod/db.yml", "a: 1\n", _none, refs)[0] == FileKind.VARS
    assert classify("vars/other.yml", "a: 1\n", _none, refs)[0] == FileKind.OTHER


def test_helm_chart_folder_is_never_ansible() -> None:
    refs = RepoRefs(chart_dirs=frozenset({"deploy/chart"}))
    for p in ("deploy/chart/values.yaml", "deploy/chart/templates/cm.yaml", "deploy/chart/requirements.yaml"):
        assert classify(p, 'a: \'{{ lookup("Env", "X") }}\'\n', _none, refs)[0] == FileKind.OTHER, p


# ---------------------------------------------------------------- references
def test_collect_refs() -> None:
    texts: dict[str, str | None] = {
        "site.yml": (
            "- hosts: all\n"
            "  vars_files:\n"
            "    - vars/common.yml\n"
            "    - [vars/missing.yml, vars/fallback.yml]\n"
            "    - '{{ playbook_dir }}/vars/rooted.yml'\n"
            "    - 'vars/{{ env }}.yml'\n"
            "  roles: [web]\n"
        ),
        "roles/web/tasks/main.yml": (
            "- include_vars: extra.yml\n"
            "- ansible.builtin.include_vars:\n"
            "    dir: '{{ role_path }}/data'\n"
            "- include_vars: '{{ item }}'\n"
            "  with_first_found: [os/RedHat.yml, os/default.yml]\n"
            "- include_vars: file=kv.yml name=k\n"
        ),
        "vars/common.yml": "a: 1\n",
        "vars/fallback.yml": "a: 1\n",
        "vars/rooted.yml": "a: 1\n",
        "vars/prod.yml": "a: 1\n",
        "roles/web/vars/extra.yml": "a: 1\n",
        "roles/web/data/x.yml": "a: 1\n",
        "roles/web/vars/os/RedHat.yml": "a: 1\n",
        "roles/web/vars/kv.yml": "a: 1\n",
        "charts/app/Chart.yaml": "apiVersion: v2\nname: app\n",
        "charts/app/values.yaml": "vars_files: [vars/prod.yml]\n",
    }
    refs = collect_refs(texts)
    assert refs.vars_files == {
        "vars/common.yml",
        "vars/fallback.yml",
        "vars/rooted.yml",
        "roles/web/vars/extra.yml",
        "roles/web/vars/os/RedHat.yml",
        "roles/web/vars/kv.yml",
    }, "templated names (vars/{{ env }}.yml) are not guessed"
    assert refs.vars_dirs == {"roles/web/data"}
    assert refs.chart_dirs == {"charts/app"}


# ---------------------------------------------------------------- end to end
def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def test_only_ansible_content_is_changed(tmp_path: Path, settings: Settings, routing: RoutingTable) -> None:
    lookup = "x: \"{{ lookup('Env', 'HOME') }}\"\n"
    _write(
        tmp_path,
        {
            "site.yml": "- hosts: all\n  vars_files: [vars/app.yml]\n  tasks:\n    - yum: name=httpd\n",
            "vars/app.yml": lookup,  # loaded by the play: converted
            "vars/unused.yml": lookup,  # nobody loads it: check-only
            "openshift/dc.yml": DC_JINJA,  # manifest with Jinja: check-only
            "openshift/plain.yml": DC,
            "k8s/all.yaml": MULTI_DOC,
            "k8s/list.yml": K8S_LIST,
            "helm/app/Chart.yaml": "apiVersion: v2\nname: app\nversion: 0.1.0\n",
            "helm/app/values.yaml": lookup,
            "helm/app/templates/deploy.yaml": HELM_TEMPLATE,
            "cfn/stack.yaml": CFN,
        },
    )
    scan, contents = scan_source("repo", "main", None, DirSource(tmp_path), 1_000_000)
    kinds = {f.path: f.kind for f in scan.files}
    assert kinds["site.yml"] == FileKind.PLAY and kinds["vars/app.yml"] == FileKind.VARS
    assert kinds["vars/unused.yml"] == kinds["openshift/dc.yml"] == FileKind.CHECK_ONLY
    for p in ("openshift/plain.yml", "k8s/all.yaml", "k8s/list.yml", "helm/app/Chart.yaml"):
        assert kinds[p] == FileKind.OTHER, p
    assert kinds["helm/app/values.yaml"] == kinds["helm/app/templates/deploy.yaml"] == kinds["cfn/stack.yaml"]
    assert kinds["cfn/stack.yaml"] == FileKind.OTHER

    work = Converter(settings, routing).work(scan, contents)
    changed = set(work.new_content) - {"collections/requirements.yml"}
    assert changed == {"site.yml", "vars/app.yml"}, "only the play and the vars file it loads are edited"
    results = {r.path: r for r in work.files}
    assert set(results) & {p for p, k in kinds.items() if k == FileKind.OTHER} == set(), "non-Ansible files skipped"
    dc = results["openshift/dc.yml"]
    assert dc.status == FileStatus.REVIEW and not dc.changes and dc.new_blob is None
    would = [f for f in dc.findings if f.rule_id == "B210-09"]
    assert would and would[0].tier == Tier.T2 and "Would change" in would[0].message
    assert any(f.rule_id == "SCAN" and "Not certainly Ansible" in f.message for f in dc.findings)
    assert results["vars/unused.yml"].status == FileStatus.REVIEW and not results["vars/unused.yml"].changes
