"""Read-only AAP API client. It has a GET method and nothing else, by design."""

from __future__ import annotations

from typing import Any

import httpx


class AapError(Exception):
    pass


class AapClient:
    def __init__(
        self, base_url: str, token: str, verify: bool | str = True, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            verify=verify,
            timeout=60,
            follow_redirects=False,
            transport=transport,
        )

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise AapError(f"AAP is not reachable: {type(exc).__name__}") from exc
        if r.status_code in (401, 403):
            raise AapError(f"AAP rejected the token (HTTP {r.status_code}).")
        if r.status_code >= 400:
            raise AapError(f"AAP returned HTTP {r.status_code} for {path}")
        data = r.json()
        return data if isinstance(data, dict) else {"results": data}

    def get_all(self, path: str, params: dict[str, Any] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while page <= limit:
            data = self.get(path, {**(params or {}), "page": page, "page_size": 200})
            out.extend(data.get("results") or [])
            if not data.get("next"):
                break
            page += 1
        return out

    def close(self) -> None:
        self._client.close()
