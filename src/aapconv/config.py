"""Settings (aapconv.yml) and the repository manifest (repos.yml).

Secrets are never stored here: tokens are read from the environment variables named
in the settings (for example ``AAPCONV_AAP_TOKEN``) at the moment they are needed.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RoutingSettings(_Cfg):
    """Where the ansible-core routing table comes from.

    ``snapshot`` (a file written by ``aapconv routing snapshot``) pins the exact table used,
    which keeps conversions reproducible across machines. Otherwise the installed
    ansible-core is used, or the one at ``ansible_core_path``.
    """

    snapshot: Path | None = None
    ansible_core_path: Path | None = None
    collections_paths: list[Path] = Field(default_factory=list)


class EeSettings(_Cfg):
    """Static load checks run inside the 2.16 execution environment (never against hosts)."""

    mode: Literal["off", "local", "container"] = "off"
    image: str | None = None
    engine: str = "podman"
    galaxy_install: bool = True
    lint_profile: str = "production"
    timeout: int = 900


class AapSettings(_Cfg):
    """Read-only AAP access (GET only) for template readiness."""

    url: str | None = None
    token_env: str = "AAPCONV_AAP_TOKEN"  # noqa: S105 - an env var name, not a secret
    verify_tls: bool = True
    ca_bundle: str | None = None
    target_ee: str | None = None
    templates_file: Path | None = None


class Settings(_Cfg):
    work_dir: Path = Path("aapconv-work")
    workers: int = 4
    branch_prefix: str = "aap216/"
    optional_rules: list[str] = Field(default_factory=list)
    r2_implicit_static: Literal["import", "include_tasks", "review"] = "import"
    update_existing_branches: bool = False
    identity_name: str = "aapconv"
    identity_email: str = "aapconv@noreply.local"
    collection_versions: dict[str, str] = Field(default_factory=dict)
    max_file_bytes: int = 2_000_000
    routing: RoutingSettings = Field(default_factory=RoutingSettings)
    ee: EeSettings = Field(default_factory=EeSettings)
    aap: AapSettings = Field(default_factory=AapSettings)

    def fingerprint(self) -> str:
        """Hash of every setting that changes conversion output (used for resumability)."""
        relevant = {
            "branch_prefix": self.branch_prefix,
            "optional_rules": sorted(self.optional_rules),
            "r2_implicit_static": self.r2_implicit_static,
            "collection_versions": dict(sorted(self.collection_versions.items())),
            "identity": [self.identity_name, self.identity_email],
            "max_file_bytes": self.max_file_bytes,
        }
        return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode()).hexdigest()


class RepoSpec(_Cfg):
    name: str
    path: Path
    url: str | None = None
    lob: str = "UNASSIGNED"
    branches: list[str] | None = None


class Manifest(_Cfg):
    repos: list[RepoSpec] = Field(default_factory=list)


def load_settings(path: Path | None) -> Settings:
    if path is None:
        default = Path("aapconv.yml")
        env = os.environ.get("AAPCONV_CONFIG")
        if default.exists():
            path = default
        elif env and Path(env).is_file():
            path = Path(env)
        else:
            return Settings()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Settings.model_validate(raw)


def load_manifest(path: Path) -> Manifest:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    manifest = Manifest.model_validate(raw)
    base = path.parent
    for repo in manifest.repos:
        if not repo.path.is_absolute():
            repo.path = (base / repo.path).resolve()
    return manifest
