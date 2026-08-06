"""
GitHub API client (fork)
"""

import os
import httpx

GH_TOKEN = os.getenv("GH_TOKEN")
GH_REPO = os.getenv("GH_REPO")


class GitHubClient:
    """Client for GitHub API"""

    def __init__(self):
        self.client = httpx.Client(
            headers={
                "Authorization": f"token {GH_TOKEN}",
                "Accept": "application/vnd.github.v3+json"
            }
        )

    def get_issue(self, issue_number):
        """Get issue details"""
        pass

    def create_issue(self, title, body, labels):
        """Create an issue in the fork"""
        pass

    def add_label(self, issue_number, label):
        """Add a label to an issue"""
        pass

    def remove_label(self, issue_number, label):
        """Remove a label from an issue"""
        pass

    def create_comment(self, issue_number, body):
        """Create a comment on an issue"""
        pass

    def get_pull_request(self, pr_number):
        """Get pull request details"""
        pass
