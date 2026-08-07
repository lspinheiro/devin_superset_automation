"""
Labels + status comment rendering.

Projections of the workflows row — regenerated, never parsed back. Status
labels come from this map only; agent:implement / agent:review / agent:pause /
agent:cancel are HUMAN COMMAND labels and must never be set by the controller.
"""

from __future__ import annotations

import json

# lifecycle_state → the single controller-owned agent:* status label.
# Terminal states carry no label.
STATE_STATUS_LABELS = {
    "new": "agent:triaging",
    "triaging": "agent:triaging",
    "needs_information": "agent:needs-info",
    "awaiting_approval": "agent:awaiting-approval",
    "ready_for_implementation": "agent:ready",
    "implementing": "agent:implementing",
    "waiting_for_human": "agent:needs-human",
    "pull_request_open": "agent:reviewing",
    "reviewing": "agent:reviewing",
    "changes_requested": "agent:implementing",
    "ready_for_human_review": "agent:ready",
    "human_only": "agent:needs-human",
    "blocked": "agent:blocked",
    "failed": "agent:blocked",
    "merged": None,
    "closed": None,
    "cancelled": None,
}

_STATE_SUMMARIES = {
    "new": "Queued for triage.",
    "triaging": "Triage in progress.",
    "needs_information": "Additional information requested from a human.",
    "awaiting_approval": "Awaiting human approval before implementation.",
    "ready_for_implementation": "Approved; implementation will start.",
    "implementing": "Implementation session in progress.",
    "waiting_for_human": "Waiting on a human answer.",
    "pull_request_open": "Draft PR open; review pending.",
    "reviewing": "Devin Review in progress.",
    "changes_requested": "Review findings forwarded to the implementation session.",
    "ready_for_human_review": "Automated review complete; ready for human review.",
    "human_only": "Marked for humans only; no agent work will start.",
    "blocked": "Blocked; human intervention required.",
    "failed": "Failed; human intervention required.",
    "merged": "Pull request merged.",
    "closed": "Issue closed.",
    "cancelled": "Workflow cancelled.",
}


def status_label_for(state: str) -> str | None:
    return STATE_STATUS_LABELS.get(state)


# Per-state instructions for the human — the approval process must be readable
# from the issue itself, not from documentation.
_NEXT_ACTIONS = {
    "awaiting_approval": (
        "- **Approve:** add the `agent:implement` label (or an authorised maintainer "
        "comments `/agent implement`). Implementation starts within ~30s.\n"
        "- **Decline / park:** comment `/agent cancel`.\n"
        "- Do **not** use Devin's sidebar \"Assign to Agent\" button — it starts an "
        "unmanaged session outside this workflow."
    ),
    "ready_for_implementation": "Implementation is approved and will start automatically.",
    "needs_information": (
        "Answer the questions in a comment. (Current limitation: also make any "
        "clarifying edit in the issue body — body edits are what re-trigger triage.)"
    ),
    "waiting_for_human": (
        "Reply in a comment — an authorised maintainer's reply is forwarded to the "
        "running session and work resumes automatically."
    ),
    "ready_for_human_review": (
        "The automated pipeline is done and the review came back clean. Review the "
        "draft PR, mark it ready, and merge when satisfied — merging closes this "
        "issue and archives the session automatically."
    ),
    "human_only": (
        "The agent will not act on this issue (risk/classification gate). Handle it "
        "manually; if that assessment is wrong, edit the issue body to re-trigger triage."
    ),
    "blocked": "Automated work stopped. Inspect the session log (link below) and handle manually.",
    "failed": "Automated work failed. Inspect the session log (link below) and handle manually.",
}


def render_status_comment(workflow: dict) -> str:
    """The single maintained status comment (DESIGN.md §8), rendered from the
    workflows row. Must give a maintainer enough to act without leaving the issue."""
    state = workflow["state"]
    triage = json.loads(workflow["triage_result"]) if workflow.get("triage_result") else None
    lines = ["## Agent workflow", "",
             f"**State:** `{state}` — {_STATE_SUMMARIES.get(state, '')}"]

    if triage:
        lines += [
            "", "### Triage assessment",
            f"**{triage.get('classification', '?')}** · risk **{triage.get('risk', '?')}** · "
            f"confidence **{triage.get('confidence', '?')}** · priority {triage.get('priority', '?')} · "
            f"areas: {', '.join(triage.get('affected_areas', []) or ['?'])}",
        ]
        if triage.get("reasoning_summary"):
            lines += ["", triage["reasoning_summary"]]
        if state in ("awaiting_approval", "ready_for_implementation",
                     "needs_information", "human_only"):
            if triage.get("implementation_brief"):
                lines += ["", "### Proposed implementation", triage["implementation_brief"]]
            if triage.get("acceptance_criteria"):
                lines += ["", "**Acceptance criteria**"] + \
                         [f"- {c}" for c in triage["acceptance_criteria"]]
            if triage.get("test_expectations"):
                lines += ["", "**Planned validation**"] + \
                         [f"- `{t}`" for t in triage["test_expectations"]]

    if workflow.get("pr_url"):
        sha = (workflow.get("pr_head_sha") or "")[:10]
        lines += ["", f"**Pull request:** {workflow['pr_url']}" + (f" (`{sha}`)" if sha else "")]
    if workflow.get("pending_question"):
        lines += ["", "**Question for a maintainer:**", f"> {workflow['pending_question']}"]

    if action := _NEXT_ACTIONS.get(state):
        lines += ["", "### How to act", action]

    meta = [f"revision `{workflow.get('revision_hash') or 'n/a'}`",
            f"review iteration {workflow.get('review_iteration', 0)}/1"]
    for role, sid in (("implementation", workflow.get("impl_session_id")),
                      ("triage", workflow.get("triage_session_id"))):
        if sid:
            meta.append(f"[{role} session](https://app.devin.ai/sessions/{sid})")
            break
    lines += ["", "<sub>" + " · ".join(meta) + "</sub>"]
    return "\n".join(lines)
