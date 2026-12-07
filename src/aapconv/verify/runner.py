"""Command runners for static checks. Nothing here connects to managed hosts.

``LocalRunner`` runs the 2.16 toolchain installed next to aapconv; ``ContainerRunner`` runs it
inside the target execution-environment image. Tests use a fake runner.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@dataclass(frozen=True)
class CommandResult:
    rc: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    def run(self, argv: Sequence[str], cwd: Path, timeout: int, network: bool = False) -> CommandResult: ...


def _clean(text: str) -> str:
    return ANSI.sub("", text)


def collection_paths(cwd: Path) -> list[str]:
    """Where checks look for collections: the repository's own, then the ones installed on this server
    (ANSIBLE_COLLECTIONS_PATH, the real user's ~/.ansible/collections, /usr/share/ansible/collections)."""
    out = [str(cwd / "collections")]
    for chunk in (os.environ.get("ANSIBLE_COLLECTIONS_PATH", ""), os.environ.get("ANSIBLE_COLLECTIONS_PATHS", "")):
        out += [p for p in chunk.split(os.pathsep) if p]
    out += [str(Path.home() / ".ansible" / "collections"), "/usr/share/ansible/collections"]
    return list(dict.fromkeys(out))


def static_env(cwd: Path, home: Path) -> dict[str, str]:
    """A scrubbed environment: private HOME, no vault password, repository roles/library/collections.

    The private HOME hides ``~/.ansible/collections`` of the real user, so the default collection
    locations are added back explicitly. ANSIBLE_VAULT_PASSWORD_FILE is left unset: an empty value makes
    ansible use the working directory as a vault password *script* and fail every command."""
    keep = (
        "PATH",
        "LANG",
        "LC_ALL",
        "VIRTUAL_ENV",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
    )
    env = {k: v for k, v in os.environ.items() if k in keep}
    sep = os.pathsep
    env.update({
        "HOME": str(home), "ANSIBLE_LOCAL_TEMP": str(home / "tmp"), "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_FORCE_COLOR": "0", "NO_COLOR": "1",
        "ANSIBLE_ROLES_PATH": f"{cwd / 'roles'}{sep}{cwd}", "ANSIBLE_LIBRARY": str(cwd / "library"),
        "ANSIBLE_COLLECTIONS_PATH": sep.join(collection_paths(cwd)),
        "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False", "ANSIBLE_LOCALHOST_WARNING": "False",
        "PYTHONWARNINGS": "ignore",
    })  # fmt: skip
    return env


class LocalRunner:
    def run(self, argv: Sequence[str], cwd: Path, timeout: int, network: bool = False) -> CommandResult:
        home = cwd.parent / f".{cwd.name}-home"
        home.mkdir(exist_ok=True)
        try:
            p = subprocess.run(
                list(argv),
                cwd=cwd,
                env=static_env(cwd, home),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return CommandResult(127, "", f"{argv[0]} not found")
        except subprocess.TimeoutExpired:
            return CommandResult(124, "", f"{argv[0]} timed out after {timeout}s")
        return CommandResult(p.returncode, _clean(p.stdout), _clean(p.stderr))


class ContainerRunner:
    def __init__(self, engine: str, image: str) -> None:
        self.engine = engine
        self.image = image

    def run(self, argv: Sequence[str], cwd: Path, timeout: int, network: bool = False) -> CommandResult:
        cmd = [
            self.engine, "run", "--rm", "--network", "host" if network else "none",
            "-v", f"{cwd}:/work:Z", "-w", "/work",
            "-e", "HOME=/tmp", "-e", "ANSIBLE_NOCOLOR=1",
            "-e", "ANSIBLE_ROLES_PATH=/work/roles:/work", "-e", "ANSIBLE_LIBRARY=/work/library",
            "-e", "ANSIBLE_COLLECTIONS_PATH=/work/collections:/usr/share/ansible/collections",
            self.image, *argv,
        ]  # fmt: skip
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except FileNotFoundError:
            return CommandResult(127, "", f"{self.engine} not found")
        except subprocess.TimeoutExpired:
            return CommandResult(124, "", f"container check timed out after {timeout}s")
        return CommandResult(p.returncode, _clean(p.stdout), _clean(p.stderr))
