"""The worker's side of the protocol in QUEUE-006 and QUEUE-007."""
from typing import Any, Dict, List

import httpx

from loseme_core.version import PROTOCOL


class ServerUnavailable(Exception):
    """The server could not be reached or did not answer as expected; the
    worker waits and retries (WORKER-003)."""


class IdentityRefused(Exception):
    """The server refused the worker's model, chunker (409, QUEUE-003) or
    protocol (VER-002). `server` names the server's model, chunker and,
    since VER-002, its version, commit and protocol."""

    def __init__(self, server: Dict[str, Any], detail: str = ""):
        super().__init__(f"{detail or 'refused'}; server uses {server}")
        self.server = server
        self.detail = detail


class EmbeddingClient:
    """Calls POST /embedding/claim and /embedding/results.

    Takes an `httpx.Client` with the server's base URL, so tests can pass
    FastAPI's test client of the real app.
    """

    def __init__(self, http: httpx.Client, api_key: str, identity: Dict[str, Any],
                 protocol: int = PROTOCOL):
        self.http = http
        self.identity = identity
        self.protocol = protocol
        self.headers = {"X-API-Key": api_key} if api_key else {}

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            resp = self.http.post(path, json={**self.identity, "protocol": self.protocol, **body},
                                  headers=self.headers)
        except httpx.HTTPError as e:
            raise ServerUnavailable(f"{path}: {e!r}") from e
        if resp.status_code == 409:
            payload = resp.json()
            raise IdentityRefused(payload.get("server", {}), payload.get("detail", ""))
        if resp.status_code != 200:
            raise ServerUnavailable(f"{path}: HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    def claim(self, limit: int, lease_seconds: int) -> Dict[str, Any]:
        """{"parts": [...], "vectors": {"dense", "sparse", "colbert"}}"""
        return self._post("/embedding/claim", {"limit": limit, "lease_seconds": lease_seconds})

    def submit(self, document_part_id: str, lease_token: str, chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
        """{"accepted": [...], "refused": [{"document_part_id", "reason"}]}"""
        return self._post("/embedding/results", {"parts": [
            {"document_part_id": document_part_id, "lease_token": lease_token, "chunks": chunks},
        ]})
