"""
Labels + status comment rendering
"""

def render_status_comment(state, context):
    """Render status comment based on current state and context"""
    templates = {
        "new": "Issue is being triaged.",
        "triaging": "Triage in progress.",
        "needs-info": "Additional information needed.",
        "awaiting-approval": "Awaiting human approval.",
        "implementing": "Implementation in progress.",
        "reviewing": "Review in progress.",
        "needs-human": "Human intervention required.",
        "ready": "Ready for merge.",
        "blocked": "Workflow blocked.",
        "completed": "Issue completed.",
    }
    return templates.get(state, "Unknown state")


def get_labels_for_state(state):
    """Get agent:* labels for a given state"""
    label_map = {
        "new": ["agent:triaging"],
        "triaging": ["agent:triaging"],
        "needs-info": ["agent:needs-info"],
        "awaiting-approval": ["agent:awaiting-approval"],
        "implementing": ["agent:implement"],
        "reviewing": ["agent:review"],
        "needs-human": ["agent:needs-human"],
        "ready": ["agent:ready"],
        "blocked": ["agent:blocked"],
        "completed": [],
    }
    return label_map.get(state, [])
