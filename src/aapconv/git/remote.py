"""Mirror remote repositories locally (clone --mirror / remote update). Read-only towards the remote.

The token is passed to git through a private GIT_ASKPASS helper and the process environment:
never in URLs, command lines or logs.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path


class MirrorError(Exception):
    pass


def mirror(
    url: str, dest: Path, *, username: str = "", token: str = "", ca_bundle: str = "", timeout: int = 1800
) -> Path:
    work = Path(tempfile.mkdtemp(prefix="aapconv-git-"))
    try:
        ask = work / ("askpass.cmd" if os.name == "nt" else "askpass.sh")
        if os.name == "nt":
            ask.write_text(
                '@echo off\r\necho %1 | findstr /i "Username" >nul && (echo %AAPCONV_GIT_USER%) || '
                "(echo %AAPCONV_GIT_TOKEN%)\r\n"
            )
        else:
            ask.write_text(
                '#!/bin/sh\ncase "$1" in\n  Username*) printf "%s" "$AAPCONV_GIT_USER" ;;\n'
                '  *) printf "%s" "$AAPCONV_GIT_TOKEN" ;;\nesac\n'
            )
            ask.chmod(stat.S_IRWXU)
        env = {
            **{k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "HTTPS_PROXY", "HTTP_PROXY",
                                                             "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")},
            "HOME": str(work), "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": str(ask), "GIT_CONFIG_NOSYSTEM": "1",
            "AAPCONV_GIT_USER": username or "x-token-auth", "AAPCONV_GIT_TOKEN": token,
        }  # fmt: skip
        if ca_bundle:
            env["GIT_SSL_CAINFO"] = ca_bundle
        base = ["git", "-c", "credential.helper=", "-c", "core.symlinks=false"]
        if (dest / "HEAD").is_file():
            cmd = [*base, "-C", str(dest), "remote", "update", "--prune"]
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            cmd = [*base, "clone", "--mirror", "--no-tags", "--", url, str(dest)]
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise MirrorError(f"git timed out mirroring {url}") from exc
        if p.returncode != 0:
            err = p.stderr.replace(token, "****") if token else p.stderr
            raise MirrorError(f"git failed mirroring {url}: {err.strip().splitlines()[-1] if err.strip() else ''}")
        return dest
    finally:
        shutil.rmtree(work, ignore_errors=True)
