"""
GitHub API client for the Superset fork.

Fine-grained PAT: Issues read/write + Pull requests read/write (Metadata
auto-included). The controller never writes repo contents.
"""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "agent:triaging", "agent:needs-info", "agent:awaiting-approval",
    "agent:implementing", "agent:reviewing", "agent:needs-human",
    "agent:ready", "agent:blocked",
}


class GitHubClient:
    """Thin client for the fork's Issues/PR APIs."""

    def __init__(self, token: str | None = None, repo: str | None = None):
        token = token or os.environ["GH_TOKEN"]
        self.repo = repo or os.environ["GH_REPO"]  # e.g. "org/superset"
        self.base_url = f"https://api.github.com/repos/{self.repo}"
        self.client = httpx.Client(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30.0,
        )

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        resp = self.client.request(method, f"{self.base_url}{path}", **kwargs)
        if resp.is_error:
            logger.error("github %s %s -> %s: %s", method, path, resp.status_code, resp.text[:500])
        resp.raise_for_status()
        return resp

    # -------------------------------------------------------------- issues

    def get_issue(self, issue_number: int) -> dict:
        return self._request("GET", f"/issues/{issue_number}").json()

    def list_recent_issues(self, since_iso: str) -> list[dict]:
        """Issues (and PRs — GitHub mixes them; filter on 'pull_request' key)
        updated since the given ISO timestamp. Used by the drift scan."""
        return self._request(
            "GET", "/issues",
            params={"state": "all", "since": since_iso, "per_page": 100, "sort": "updated"},
        ).json()

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> dict:
        return self._request(
            "POST", "/issues", json={"title": title, "body": body, "labels": labels}
        ).json()

    def add_labels(self, issue_number: int, labels: list[str]) -> None:
        if labels:
            self._request("POST", f"/issues/{issue_number}/labels", json={"labels": labels})

    def remove_label(self, issue_number: int, label: str) -> None:
        try:
            self._request("DELETE", f"/issues/{issue_number}/labels/{label}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:  # already absent = fine
                raise

    def set_status_label(self, issue_number: int, label: str | None, current_labels: list[str]) -> None:
        """Reconcile to exactly one agent:* status label (None = none)."""
        for existing in current_labels:
            if existing in STATUS_LABELS and existing != label:
                self.remove_label(issue_number, existing)
        if label and label not in current_labels:
            self.add_labels(issue_number, [label])

    def close_issue(self, issue_number: int) -> None:
        self._request("PATCH", f"/issues/{issue_number}", json={"state": "closed"})

    # ------------------------------------------------------------ comments

    def create_comment(self, issue_number: int, body: str) -> dict:
        return self._request("POST", f"/issues/{issue_number}/comments", json={"body": body}).json()

    def update_comment(self, comment_id: int, body: str) -> dict:
        return self._request("PATCH", f"/issues/comments/{comment_id}", json={"body": body}).json()

    def upsert_status_comment(self, issue_number: int, comment_id: int | None, body: str) -> int:
        """Update the maintained status comment in place, creating it once.
        Returns the comment id for storage."""
        if comment_id:
            try:
                self.update_comment(comment_id, body)
                return comment_id
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:  # deleted by a human: recreate
                    raise
        return self.create_comment(issue_number, body)["id"]

    # ----------------------------------------------------------------- prs

    def get_pull_request(self, pr_number: int) -> dict:
        return self._request("GET", f"/pulls/{pr_number}").json()

    def list_pr_reviews(self, pr_number: int) -> list[dict]:
        return self._request("GET", f"/pulls/{pr_number}/reviews").json()

    def list_issue_comments(self, issue_number: int, since_iso: str | None = None) -> list[dict]:
        params: dict = {"per_page": 100}
        if since_iso:
            params["since"] = since_iso
        return self._request("GET", f"/issues/{issue_number}/comments", params=params).json()
