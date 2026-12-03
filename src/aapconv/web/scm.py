"""Web app SCM connectors (Bitbucket / GitHub): encrypted credential store, connection test,
branch discovery and secure shallow clone.

Security model
- Tokens are encrypted at rest (Fernet). The key comes from AAPCONV_SECRET_KEY or a 0600 key file.
- Tokens are never returned by the API, never placed in URLs, command lines or logs; git
  receives them through a private GIT_ASKPASS helper and process environment only.
- A repository URL must use the same scheme and host as the connector's base URL, so a
  connector's token can only ever be sent to the server it was configured for.
- Clones are shallow, single-branch, with no tags, no submodules and no credential helpers;
  symlinks are removed after checkout.
"""

from __future__ import annotations

# mypy: ignore-errors
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx
from cryptography.fernet import Fernet, InvalidToken

SCM_LABEL = {"github": "GitHub", "bitbucket": "Bitbucket"}
SCM_TYPES = {
    "github": {"label": "GitHub (github.com)", "scm": "github", "base": "https://github.com", "user": "x-access-token"},
    "github_enterprise": {"label": "GitHub Enterprise Server", "scm": "github", "base": "", "user": "x-access-token"},
    "bitbucket_cloud": {
        "label": "Bitbucket Cloud (bitbucket.org)",
        "scm": "bitbucket",
        "base": "https://bitbucket.org",
        "user": "x-token-auth",
    },
    "bitbucket_server": {"label": "Bitbucket Data Center / Server", "scm": "bitbucket", "base": "", "user": ""},
}
BRANCH_RE = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/\-]{1,200}(?<!\.lock)(?<!/)$")
ALLOW_FILE = os.environ.get("AAPCONV_ALLOW_FILE_REPOS") == "1"  # test-only switch


class SCMError(Exception):
    pass


def default_name(ctype: str) -> str:
    return SCM_LABEL[SCM_TYPES[ctype]["scm"]]


@dataclass
class Connector:
    id: str
    name: str
    type: str
    base_url: str
    username: str = ""
    token_enc: str = ""
    verify_tls: bool = True
    ca_bundle: str = ""
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    @property
    def scm(self) -> str:
        return SCM_TYPES[self.type]["scm"]

    @property
    def auth_user(self) -> str:
        return self.username or SCM_TYPES[self.type]["user"]

    def public(self) -> dict:
        d = asdict(self)
        d.pop("token_enc")
        d["has_token"] = bool(self.token_enc)
        d["scm"] = self.scm
        d["scm_label"] = SCM_LABEL[self.scm]
        d["type_label"] = SCM_TYPES[self.type]["label"]
        return d


class ConnectorStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "connectors.json"
        self._lock = threading.Lock()
        self._fernet = Fernet(self._key())

    def _key(self) -> bytes:
        env = os.environ.get("AAPCONV_SECRET_KEY")
        if env:
            return env.encode()
        kf = self.root / ".secret.key"
        if not kf.exists():
            kf.write_bytes(Fernet.generate_key())
            kf.chmod(stat.S_IRUSR | stat.S_IWUSR)
        return kf.read_bytes().strip()

    def _load(self) -> dict[str, Connector]:
        if not self.path.exists():
            return {}
        return {d["id"]: Connector(**d) for d in json.loads(self.path.read_text())}

    def _save(self, items: dict[str, Connector]):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(c) for c in items.values()], indent=2))
        tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)
        tmp.replace(self.path)

    def list(self) -> list[Connector]:
        return sorted(self._load().values(), key=lambda c: c.name.lower())

    def get(self, cid: str) -> Connector:
        c = self._load().get(cid)
        if not c:
            raise SCMError("Connector not found.")
        return c

    def token(self, c: Connector) -> str:
        if not c.token_enc:
            return ""
        try:
            return self._fernet.decrypt(c.token_enc.encode()).decode()
        except InvalidToken as e:
            raise SCMError("Stored token cannot be decrypted (secret key changed). Re-enter the token.") from e

    def upsert(self, data: dict, cid: str | None = None) -> Connector:
        ctype = data.get("type")
        if ctype not in SCM_TYPES:
            raise SCMError("Unknown SCM type.")
        name = default_name(ctype)  # connectors are labelled by SCM: "GitHub" / "Bitbucket"
        base = (data.get("base_url") or SCM_TYPES[ctype]["base"]).strip().rstrip("/")
        if SCM_TYPES[ctype]["base"]:
            base = SCM_TYPES[ctype]["base"]
        u = urlparse(base)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise SCMError("Server URL must be a valid https:// URL.")
        if ctype == "bitbucket_server" and not (data.get("username") or "").strip():
            raise SCMError("Bitbucket Data Center / Server requires a username.")
        with self._lock:
            items = self._load()
            if cid:
                if cid not in items:
                    raise SCMError("Connector not found.")
                c = items[cid]
            else:
                c = Connector(id=uuid.uuid4().hex[:10], name=name, type=ctype, base_url=base)
            c.name, c.type, c.base_url = name, ctype, base
            c.username = (data.get("username") or "").strip()
            c.verify_tls = bool(data.get("verify_tls", True))
            c.ca_bundle = (data.get("ca_bundle") or "").strip()
            if data.get("token"):
                c.token_enc = self._fernet.encrypt(data["token"].encode()).decode()
            c.updated = time.time()
            items[c.id] = c
            self._save(items)
            return c

    def delete(self, cid: str):
        with self._lock:
            items = self._load()
            items.pop(cid, None)
            self._save(items)


def validate_repo_url(c: Connector, url: str) -> str:
    url = (url or "").strip()
    if ALLOW_FILE and url.startswith("file://"):
        return url
    u, b = urlparse(url), urlparse(c.base_url)
    if u.scheme != b.scheme or (u.hostname or "").lower() != (b.hostname or "").lower() or u.port != b.port:
        raise SCMError(f"Repository URL must be on the connector's server ({b.scheme}://{b.netloc}).")
    if u.username or u.password or u.query or u.fragment:
        raise SCMError("Repository URL must not contain credentials, query strings or fragments.")
    if not u.path.strip("/"):
        raise SCMError("Repository URL is missing the repository path.")
    return url


def validate_branch(branch: str) -> str:
    branch = (branch or "").strip()
    if not BRANCH_RE.match(branch):
        raise SCMError("Invalid branch name.")
    return branch


def repo_name(url: str) -> str:
    name = urlparse(url).path.rstrip("/").split("/")[-1] or "repository"
    return re.sub(r"\.git$", "", name)


class _GitAuth:
    """Provides a private askpass helper and a scrubbed environment for git."""

    def __init__(self, c: Connector, token: str):
        self.c, self.token = c, token

    def __enter__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aapconv-git-"))
        os.chmod(self.dir, 0o700)
        ask = self.dir / "askpass.sh"
        ask.write_text(
            '#!/bin/sh\ncase "$1" in\n  Username*) printf "%s" "$AAPCONV_GIT_USER" ;;\n'
            '  *) printf "%s" "$AAPCONV_GIT_TOKEN" ;;\nesac\n'
        )
        ask.chmod(0o700)
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.dir),
            "LANG": "C",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": str(ask),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "AAPCONV_GIT_USER": self.c.auth_user,
            "AAPCONV_GIT_TOKEN": self.token,
        }
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"):
            if k in os.environ:
                self.env[k] = os.environ[k]
        if not self.c.verify_tls:
            self.env["GIT_SSL_NO_VERIFY"] = "1"
        if self.c.ca_bundle:
            self.env["GIT_SSL_CAINFO"] = self.c.ca_bundle
        return self

    def run(self, args: list[str], timeout: int, cwd: Path | None = None) -> str:
        cmd = [
            "git",
            "-c",
            "credential.helper=",
            "-c",
            "core.symlinks=false",
            "-c",
            "protocol.file.allow=" + ("always" if ALLOW_FILE else "never"),
        ] + args
        try:
            p = subprocess.run(cmd, env=self.env, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise SCMError("The SCM server did not respond in time.") from e
        if p.returncode != 0:
            raise SCMError(self._friendly(p.stderr))
        return p.stdout

    def _friendly(self, err: str) -> str:
        err = err.replace(self.token, "****") if self.token else err
        low = err.lower()
        if "authentication failed" in low or "403" in low or "401" in low or "could not read username" in low:
            return "Authentication failed. Check the connector's username and access token permissions."
        if "not found" in low and "remote branch" in low:
            return "Branch not found in the repository."
        if "not found" in low or "404" in low:
            return "Repository not found, or the connector has no access to it."
        if "ssl" in low or "certificate" in low:
            return "TLS certificate verification failed. Configure the CA bundle in the connector."
        if any(
            x in low
            for x in ("could not resolve host", "connection", "failed to connect", "could not connect", "timed out")
        ):
            return "Cannot reach the SCM server. Check the URL and network/proxy settings."
        return (
            ("Git operation failed: " + err.strip().splitlines()[-1][:300]) if err.strip() else "Git operation failed."
        )

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)


def list_branches(store: ConnectorStore, cid: str, url: str) -> list[str]:
    c = store.get(cid)
    url = validate_repo_url(c, url)
    with _GitAuth(c, store.token(c)) as g:
        out = g.run(["ls-remote", "--symref", url, "HEAD"], 60) + g.run(["ls-remote", "--heads", url], 60)
    default, branches = None, []
    for line in out.splitlines():
        if line.startswith("ref: refs/heads/"):
            default = line.split()[1].removeprefix("refs/heads/")
        elif "\trefs/heads/" in line:
            b = line.split("\trefs/heads/")[1].strip()
            if b not in branches:
                branches.append(b)
    branches.sort(key=lambda b: (b != default, b.lower()))
    return branches


def clone(store: ConnectorStore, cid: str, url: str, branch: str, dest: Path, timeout: int = 900) -> dict:
    c = store.get(cid)
    url, branch = validate_repo_url(c, url), validate_branch(branch)
    with _GitAuth(c, store.token(c)) as g:
        g.run(
            ["clone", "--depth", "1", "--single-branch", "--no-tags", "--branch", branch, "--", url, str(dest)], timeout
        )
        sha = g.run(["rev-parse", "HEAD"], 30, cwd=dest).strip()
    for p in list(dest.rglob("*")):
        if p.is_symlink():
            p.unlink()
    shutil.rmtree(dest / ".git", ignore_errors=True)
    return {"type": "scm", "scm": c.scm, "connector": c.name, "repo_url": url, "branch": branch, "commit": sha}


def test_connection(store: ConnectorStore, cid: str) -> dict:
    c = store.get(cid)
    token = store.token(c)
    if not token:
        raise SCMError("No access token saved for this connector.")
    b = c.base_url
    auth = None
    if c.type == "github":
        url, headers = "https://api.github.com/user", {"Authorization": f"Bearer {token}"}
    elif c.type == "github_enterprise":
        url, headers = f"{b}/api/v3/user", {"Authorization": f"Bearer {token}"}
    elif c.type == "bitbucket_cloud":
        if c.username and c.username != "x-token-auth":
            url, auth, headers = "https://api.bitbucket.org/2.0/user", (c.username, token), {}
        else:  # repository/workspace access tokens cannot call /user
            url, headers = (
                "https://api.bitbucket.org/2.0/repositories?role=member&pagelen=1",
                {"Authorization": f"Bearer {token}"},
            )
    else:
        url, headers = f"{b}/rest/api/1.0/projects?limit=1", {"Authorization": f"Bearer {token}"}
    verify = c.ca_bundle or c.verify_tls
    try:
        r = httpx.get(url, auth=auth, headers=headers, timeout=20, verify=verify, follow_redirects=False)
    except httpx.HTTPError as e:
        raise SCMError(f"Cannot reach {urlparse(url).netloc}: {type(e).__name__}") from e
    if r.status_code in (401, 403):
        raise SCMError("Authentication failed. Check the username and token scopes.")
    if r.status_code >= 400:
        raise SCMError(f"SCM server returned HTTP {r.status_code}.")
    who = ""
    try:
        j = r.json()
        who = j.get("login") or j.get("username") or j.get("display_name") or ""
    except Exception:
        pass
    return {"ok": True, "message": f"Connected{(' as ' + who) if who else ''}."}
