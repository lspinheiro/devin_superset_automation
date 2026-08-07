"""
Triage policy: deterministic interpretation of triage results.

Agents propose; this module decides. Vocabulary matches
app/schemas/triage_result.json exactly — `recommended_action` and
`classification` values here are the schema enums.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Classification → Devin playbook ID (devin/PLAYBOOKS.md).
# IDs are created in the Devin app (Library → Playbooks) and pasted here.
# Classifications absent from this dict never auto-route to a playbook.
PLAYBOOKS = {
    "triage": "playbook-94e64447e489455e8aece88152e3988e",        # issue triage
    "bug": "playbook-db39d0a649c74b3d89d8c024c2673912",           # bug fix
    "test": "playbook-e0e03b6af6714cb7a15514354abd129d",          # test addition
    "feature": "playbook-db595ddb8d414d338a5b622f84285cd8",       # small enhancement
    "documentation": "playbook-db975aedd8474328bc5010eacc7b437f", # documentation
}

# Classifications eligible for automatic implementation (no human approval)
# when risk and confidence gates also pass. Empty for the demo (DEMO_PLAN.md §2):
# every implementation start is an explicit human agent:implement label.
# Production candidates: {"bug", "test", "documentation"}.
AUTO_IMPLEMENT_CLASSIFICATIONS: set[str] = set()

# Below this confidence, any recommendation escalates to a human.
MIN_CONFIDENCE = 0.7

# suggested_labels are applied only if present here (topical labels on the fork).
LABEL_ALLOWLIST = {
    "viz", "dashboard", "explore", "sqllab", "i18n", "mcp-service",
    "frontend", "backend", "api", "export", "testing", "docs",
}

# ACU budgets per session role/classification.
ACU_LIMITS = {
    "triage": 5,
    "bug": 20,
    "test": 15,
    "feature": 25,
    "documentation": 10,
}


@dataclass
class TriageDecision:
    """What the controller does with a triage result."""

    action: str               # start_implementation | await_approval | request_info
                              # | human_only | propose_close | none
    status_label: str         # the single agent:* label to set
    playbook_id: str | None = None
    max_acu_limit: int | None = None
    labels_to_apply: list[str] = field(default_factory=list)
    reason: str = ""


def decide(triage: dict) -> TriageDecision:
    """Deterministic mapping from a validated triage result to a controller
    action (DESIGN.md §5 policy table). Checked in order; first match wins."""
    classification = triage["classification"]
    recommended = triage["recommended_action"]
    risk = triage["risk"]
    confidence = triage["confidence"]
    labels = sorted(set(triage.get("suggested_labels", [])) & LABEL_ALLOWLIST)

    def decision(action: str, status: str, reason: str, playbook: bool = False):
        return TriageDecision(
            action=action,
            status_label=status,
            playbook_id=PLAYBOOKS.get(classification) if playbook else None,
            max_acu_limit=ACU_LIMITS.get(classification) if playbook else None,
            labels_to_apply=labels,
            reason=reason,
        )

    # 1. Sensitive or high-risk work never auto-proceeds.
    if classification == "security" or risk in ("high", "critical"):
        return decision("human_only", "agent:human-only",
                        f"risk={risk}, classification={classification}")

    # 2. Triage wants human input.
    if recommended == "request_information":
        return decision("request_info", "agent:needs-info",
                        "triage requested missing information")

    # 3. Duplicate/invalid: propose, never close autonomously.
    if recommended == "close" or classification in ("duplicate", "invalid"):
        return decision("propose_close", "agent:needs-human",
                        "close recommended; requires human confirmation")

    # 4. Explicit human-only or no-action recommendations.
    if recommended == "human_only":
        return decision("human_only", "agent:human-only", "triage recommended human_only")
    if recommended == "no_action":
        return decision("none", "agent:ready", "triage recommended no action")

    # 5. Low confidence escalates regardless of recommendation.
    if confidence < MIN_CONFIDENCE:
        return decision("await_approval", "agent:awaiting-approval",
                        f"confidence {confidence:.2f} below {MIN_CONFIDENCE}")

    # 6. Implementation path: gate on risk, classification allowlist, playbook.
    if recommended in ("implement", "await_approval"):
        eligible = (
            recommended == "implement"
            and risk == "low"
            and classification in AUTO_IMPLEMENT_CLASSIFICATIONS
            and classification in PLAYBOOKS
        )
        if eligible:
            return decision("start_implementation", "agent:ready",
                            "low-risk allowlisted classification", playbook=True)
        return decision("await_approval", "agent:awaiting-approval",
                        f"requires approval (risk={risk}, classification={classification})",
                        playbook=True)

    # 7. Anything unrecognised is a controller bug surfaced to a human.
    return decision("human_only", "agent:needs-human",
                    f"unmapped recommendation {recommended!r}")


def implementation_playbook(classification: str) -> str | None:
    """Playbook for a human-authorised implementation (e.g. /agent implement on a
    'feature' issue). None means refuse and label agent:needs-human."""
    return PLAYBOOKS.get(classification)
