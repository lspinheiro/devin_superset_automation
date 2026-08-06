"""
Triage policy, allowlists, classification→playbook routing
"""

# Recommendation → controller action mapping
RECOMMENDATION_ACTIONS = {
    "implement": "start_implementation",
    "review": "request_review",
    "pause": "pause_workflow",
    "cancel": "cancel_workflow",
}

# Risk gates
RISK_GATES = {
    "high": ["needs-human", "awaiting-approval"],
    "medium": ["review"],
    "low": ["implement"],
}

# Auto-implement allowlist (issue numbers)
AUTO_IMPLEMENT_ALLOWLIST = []

# Classification → playbook routing
PLAYBOOKS = {
    "triage": "playbook-triage",
    "bug": "playbook-implementation",
    "documentation": "playbook-implementation",
    "feature": "playbook-implementation",
}

# Unmapped classification → require human approval
