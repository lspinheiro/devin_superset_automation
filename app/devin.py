"""
Devin API client
"""

import os
import httpx

DEVIN_API_KEY = os.getenv("DEVIN_API_KEY")
DEVIN_ORG_ID = os.getenv("DEVIN_ORG_ID")
BASE_URL = f"https://api.devin.ai/v3/organizations/{DEVIN_ORG_ID}"


class DevinClient:
    """Client for Devin Cloud API"""

    def __init__(self):
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {DEVIN_API_KEY}"}
        )

    def create_session(self, repo_url, playbook_id):
        """Create a new Devin session"""
        pass

    def get_session(self, session_id):
        """Get session status"""
        pass

    def cancel_session(self, session_id):
        """Cancel a running session"""
        pass
