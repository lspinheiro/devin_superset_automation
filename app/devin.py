"""
Devin API client (v3).

Endpoints per docs.devin.ai/api-reference; field names for create_session follow
the Create Session reference — verify against the live docs before first use
(IMPLEMENTATION.md Phase 5), as that surface moves.

Conventions from devin/DESIGN.md:
- Every session is tagged (role:*, repo:*, issue:*, rev:*) so Devin doubles as a
  queryable registry; idempotency checks are lookups, not local bookkeeping.
- Structured output schemas come from app/schemas/*.json.
- 429s honour Retry-After; other 4xx/5xx raise after logging.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

SCHEMAS_DIR = Path(__file__).parent / "schemas"


def load_schema(name: str) -> dict:
    """Load a structured-output schema by basename, e.g. 'triage_result'."""
    return json.loads((SCHEMAS_DIR / f"{name}.json").read_text())


class DevinClient:
    """Client for the Devin Cloud v3 organisation API."""

    def __init__(self, api_key: str | None = None, org_id: str | None = None):
        api_key = api_key or os.environ["DEVIN_API_KEY"]
        self.org_id = org_id or os.environ["DEVIN_ORG_ID"]
        self.base_url = f"https://api.devin.ai/v3/organizations/{self.org_id}"
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30.0,
        )

    def _request(self, method: str, path: str, *, retries: int = 3, **kwargs) -> httpx.Response:
        for attempt in range(retries + 1):
            resp = self.client.request(method, f"{self.base_url}{path}", **kwargs)
            if resp.status_code == 429 and attempt < retries:
                delay = float(resp.headers.get("Retry-After", 2 ** attempt))
                logger.warning("devin 429 on %s %s; retrying in %.1fs", method, path, delay)
                time.sleep(delay)
                continue
            if resp.is_error:
                logger.error("devin %s %s -> %s: %s", method, path, resp.status_code, resp.text[:500])
            resp.raise_for_status()
            return resp
        raise RuntimeError("unreachable")

    # ------------------------------------------------------------- sessions

    def create_session(
        self,
        *,
        prompt: str,
        playbook_id: str,
        tags: list[str],
        max_acu_limit: int,
        resumable: bool,
        structured_output_schema: str,
        repo: str | None = None,
    ) -> dict:
        """Create a session. structured_output_schema is a basename under
        app/schemas (e.g. 'triage_result')."""
        payload = {
            "prompt": prompt,
            "playbook_id": playbook_id,
            "tags": tags,
            "max_acu_limit": max_acu_limit,
            "resumable": resumable,
            "structured_output_required": True,
            "structured_output_schema": load_schema(structured_output_schema),
        }
        if repo:
            payload["repos"] = [repo]
        return self._request("POST", "/sessions", json=payload).json()

    def list_sessions(self, *, tags: list[str] | None = None, limit: int = 50) -> list[dict]:
        params: dict = {"limit": limit}
        if tags:
            params["tags"] = ",".join(tags)
        data = self._request("GET", "/sessions", params=params).json()
        sessions = data.get("items") or data.get("sessions") \
            or (data if isinstance(data, list) else [])
        if tags:
            # Defensive client-side filter: AND semantics regardless of how the
            # API interprets multi-tag queries.
            sessions = [s for s in sessions if set(tags) <= set(s.get("tags", []))]
        return sessions

    def find_session(self, *, tags: list[str], active_only: bool = True) -> dict | None:
        """Registry lookup: the session matching all tags, or None. Backstops
        the workflows table for idempotency checks (one session per issue/role,
        one triage per revision)."""
        terminal = {"exit", "error", "cancelled", "archived"}
        for session in self.list_sessions(tags=tags):
            if active_only and session.get("status") in terminal:
                continue
            return session
        return None

    def get_session(self, session_id: str) -> dict:
        return self._request("GET", f"/sessions/{session_id}").json()

    def get_messages(self, session_id: str) -> list[dict]:
        data = self._request("GET", f"/sessions/{session_id}/messages").json()
        return (data.get("items") or data.get("messages")
                or (data if isinstance(data, list) else []))

    def send_message(self, session_id: str, message: str) -> dict:
        """Post a message; resumes a suspended session."""
        return self._request(
            "POST", f"/sessions/{session_id}/messages", json={"message": message}
        ).json()

    def archive_session(self, session_id: str) -> dict:
        return self._request("POST", f"/sessions/{session_id}/archive").json()

    # ------------------------------------------------------------ pr reviews

    def trigger_pr_review(self, pr_url: str) -> dict:
        return self._request("POST", "/pr-reviews", json={"pr_url": pr_url}).json()

    def get_pr_review(self, *, pr_url: str, commit_sha: str) -> dict | None:
        """Review registry lookup for the GET-before-POST idempotency check.
        None means no review exists for this (pr_url, commit_sha) — the API
        signals that with a 404, not an empty list."""
        try:
            data = self._request(
                "GET", "/pr-reviews", params={"pr_url": pr_url, "commit_sha": commit_sha}
            ).json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        # Observed live: a single review object, not a list. Handle both.
        if isinstance(data, dict) and "status" in data:
            reviews = [data]
        else:
            reviews = (data.get("items") or data.get("reviews")
                       or (data if isinstance(data, list) else []))
        usable = [r for r in reviews if r.get("status") != "errored"]
        return usable[0] if usable else None

    def should_trigger_review(self, *, pr_url: str, commit_sha: str) -> bool:
        return self.get_pr_review(pr_url=pr_url, commit_sha=commit_sha) is None
