"""
Material revision hash
"""

import hashlib
import json


def compute_revision_hash(title, body, labels, assignees, milestone):
    """
    Hash over title, body, non-agent:* labels, assignees, milestone.
    Returns first 12 hex chars of SHA-256.
    """
    # Filter out agent:* labels
    filtered_labels = [l for l in labels if not l.startswith("agent:")]

    data = {
        "title": title,
        "body": body,
        "labels": sorted(filtered_labels),
        "assignees": sorted(assignees) if assignees else [],
        "milestone": milestone
    }

    # Sort keys for deterministic JSON
    json_str = json.dumps(data, sort_keys=True)
    hash_obj = hashlib.sha256(json_str.encode())
    return hash_obj.hexdigest()[:12]
