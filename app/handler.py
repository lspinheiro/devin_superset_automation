"""
Internal event handler + routing table (DESIGN.md §4).

One entry point — handle_event(event_name, payload, source) — fed by all three
ingestion paths (webhook, reconcile drift scan, /simulate replay). Per-issue
asyncio locks give the single-writer guarantee; store.transition() enforces
legal state moves; idempotency is registry lookups (Devin tags, review GET)
backstopped by the workflows row.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re

from app import policy, projection, prompts, store
from app.devin import DevinClient
from app.gh import GitHubClient
from app.revision import compute_revision_hash

logger = logging.getLogger(__name__)

DEVIN_REVIEW_BOT = "devin-ai-integration[bot]"
AUTHORISED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
MAX_REVIEW_CYCLES = int(os.getenv("MAX_REVIEW_CYCLES", "1"))
ACTIVE_STATES = {
    "new", "triaging", "needs_information", "awaiting_approval",
    "ready_for_implementation", "implementing", "waiting_for_human",
    "pull_request_open", "reviewing", "changes_requested", "ready_for_human_review",
}

_locks: dict[tuple[str, int], asyncio.Lock] = {}

# Workflows whose GitHub projection (labels/status comment) last failed; the
# reconcile loop retries these each pass until a write succeeds.
projection_dirty: set[tuple[str, int]] = set()

# Lazily constructed so tests can inject fakes via set_clients().
_gh: GitHubClient | None = None
_devin: DevinClient | None = None


def set_clients(gh: GitHubClient | None = None, devin: DevinClient | None = None):
    global _gh, _devin
    _gh, _devin = gh, devin


def clients() -> tuple[GitHubClient, DevinClient]:
    global _gh, _devin
    if _gh is None:
        _gh = GitHubClient()
    if _devin is None:
        _devin = DevinClient()
    return _gh, _devin


def _self_login() -> str:
    return os.getenv("SELF_LOGIN", "")


def _lock(repo: str, issue_number: int) -> asyncio.Lock:
    return _locks.setdefault((repo, issue_number), asyncio.Lock())


def _issue_hash(issue: dict) -> str:
    return compute_revision_hash(
        issue.get("title", ""),
        issue.get("body") or "",
        [lbl["name"] if isinstance(lbl, dict) else lbl for lbl in issue.get("labels", [])],
        [a["login"] for a in issue.get("assignees", [])],
        (issue.get("milestone") or {}).get("title") if issue.get("milestone") else None,
    )


def _tags(repo: str, issue_number: int, role: str, rev: str | None = None) -> list[str]:
    tags = [f"repo:{repo}", f"issue:{issue_number}", f"role:{role}"]
    if rev:
        tags.append(f"rev:{rev}")
    return tags


# ---------------------------------------------------------------- projection

def project(repo: str, issue_number: int, issue: dict | None = None) -> None:
    """Reconcile status label + status comment to the workflows row.

    Best-effort by design: canonical state is already committed to SQLite by
    the time this runs, and the reconcile loop re-projects every pass — so a
    GitHub write failure (e.g. a PAT missing Issues write) is logged as an
    event, never raised into the handler."""
    gh, _ = clients()
    workflow = store.get_workflow(repo, issue_number)
    if workflow is None:
        return
    try:
        issue = issue or gh.get_issue(issue_number)
        labels = [lbl["name"] for lbl in issue.get("labels", [])]
        gh.set_status_label(issue_number, projection.status_label_for(workflow["state"]), labels)
        comment_id = gh.upsert_status_comment(
            issue_number, workflow.get("status_comment_id"), projection.render_status_comment(workflow)
        )
        if comment_id != workflow.get("status_comment_id"):
            store.update_workflow(repo, issue_number, status_comment_id=comment_id)
        projection_dirty.discard((repo, issue_number))
    except Exception as exc:
        logger.exception("projection failed for %s#%s", repo, issue_number)
        projection_dirty.add((repo, issue_number))
        store.record_event(source="controller", kind="projection_error", repo=repo,
                           issue_number=issue_number, detail={"error": str(exc)[:200]})


# ------------------------------------------------------------------ triage

def start_triage(repo: str, issue: dict, source: str) -> str:
    """Idempotently start a triage session for the issue's current revision."""
    _, devin = clients()
    number = issue["number"]
    rev = _issue_hash(issue)
    workflow = store.ensure_workflow(repo, number, revision_hash=rev)

    if workflow["state"] not in ("new", "triaging", "needs_information") and workflow["revision_hash"] == rev:
        return "skipped: not in a triageable state"
    if workflow["state"] == "triaging" and workflow["revision_hash"] == rev and workflow["triage_session_id"]:
        return "skipped: triage already running for this revision"
    if devin.find_session(tags=_tags(repo, number, "triage", rev)):
        return "skipped: session already exists for this revision (registry)"

    session = devin.create_session(
        prompt=prompts.render_triage_prompt(repo=repo, issue=issue, revision_hash=rev),
        playbook_id=policy.PLAYBOOKS["triage"],
        tags=_tags(repo, number, "triage", rev),
        max_acu_limit=policy.ACU_LIMITS["triage"],
        resumable=False,
        structured_output_schema="triage_result",
        repo=repo,
    )
    store.transition(
        repo, number, None, "triaging",
        source=source, kind="triage_started",
        updates={"revision_hash": rev, "triage_session_id": session.get("session_id") or session.get("id")},
        detail={"rev": rev},
    )
    project(repo, number, issue)
    return "triage started"


def apply_triage_result(repo: str, issue_number: int, triage: dict, source: str) -> str:
    """Called by the reconciliation loop when a triage session exits with a
    validated structured result. Applies the deterministic policy."""
    gh, _ = clients()
    workflow = store.get_workflow(repo, issue_number)
    if workflow is None:
        return "no workflow"
    if triage.get("issue_revision") != workflow.get("revision_hash"):
        store.record_event(source=source, kind="triage_stale", repo=repo, issue_number=issue_number,
                           detail={"got": triage.get("issue_revision")})
        return "stale triage result rejected"

    decision = policy.decide(triage)
    updates = {"triage_result": json.dumps(triage)}
    to_state = {
        "request_info": "needs_information",
        "await_approval": "awaiting_approval",
        "human_only": "human_only",
        "propose_close": "waiting_for_human",
        "none": "ready_for_human_review",
        "start_implementation": "ready_for_implementation",
    }[decision.action]
    store.transition(repo, issue_number, {"triaging"}, to_state,
                     source=source, kind="triage_applied", updates=updates,
                     detail={"action": decision.action, "reason": decision.reason})

    if decision.labels_to_apply:
        gh.add_labels(issue_number, decision.labels_to_apply)
    if decision.action == "request_info" and triage.get("questions"):
        questions = "\n".join(f"- {q}" for q in triage["questions"])
        gh.create_comment(issue_number, f"To proceed, a maintainer needs to answer:\n\n{questions}")
        store.update_workflow(repo, issue_number, pending_question=triage["questions"][0])
    if decision.action == "propose_close":
        gh.create_comment(
            issue_number,
            f"Triage recommends closing this issue ({triage['classification']}). "
            "A maintainer must confirm; the agent will not close it.",
        )

    result = f"triage applied: {decision.action}"
    if decision.action == "start_implementation":
        issue = gh.get_issue(issue_number)
        result += "; " + start_implementation(repo, issue, source=source, authorised_by="policy")
    project(repo, issue_number)
    return result


# -------------------------------------------------------------- implementation

def start_implementation(repo: str, issue: dict, *, source: str, authorised_by: str) -> str:
    gh, devin = clients()
    number = issue["number"]
    workflow = store.get_workflow(repo, number)
    if workflow is None or not workflow.get("triage_result"):
        return "refused: no triage result to implement from"
    triage = json.loads(workflow["triage_result"])

    playbook = policy.implementation_playbook(triage["classification"])
    if playbook is None:
        store.transition(repo, number, None, "human_only", source=source,
                         kind="implementation_refused",
                         detail={"reason": f"no playbook for {triage['classification']}"})
        project(repo, number, issue)
        return f"refused: no playbook for classification {triage['classification']}"

    if workflow.get("impl_session_id"):
        return "skipped: implementation session already recorded"
    existing = devin.find_session(tags=_tags(repo, number, "implement"))
    if existing:
        store.update_workflow(repo, number,
                              impl_session_id=existing.get("session_id") or existing.get("id"))
        return "skipped: active implementation session found (registry)"

    rev = workflow["revision_hash"]
    session = devin.create_session(
        prompt=prompts.render_implementation_prompt(
            repo=repo, issue=issue, revision_hash=rev, triage=triage),
        playbook_id=playbook,
        tags=_tags(repo, number, "implement"),
        max_acu_limit=policy.ACU_LIMITS.get(triage["classification"], 20),
        resumable=True,
        structured_output_schema="impl_result",
        repo=repo,
    )
    store.transition(
        repo, number,
        {"ready_for_implementation", "awaiting_approval", "needs_information",
         "waiting_for_human", "changes_requested"},
        "implementing",
        source=source, kind="implementation_started",
        updates={"impl_session_id": session.get("session_id") or session.get("id")},
        detail={"authorised_by": authorised_by, "playbook": playbook},
    )
    try:  # the command label is consumed by starting; leave the issue clean
        gh.remove_label(number, "agent:implement")
    except Exception:
        logger.warning("could not remove agent:implement from #%s", number)
    project(repo, number, issue)
    return "implementation started"


# ------------------------------------------------------------- event handlers

async def _on_issue_event(payload: dict, source: str) -> str:
    issue = payload["issue"]
    repo = payload["repository"]["full_name"]
    action = payload["action"]
    number = issue["number"]

    if action in ("opened", "reopened"):
        return start_triage(repo, issue, source)

    if action == "edited":
        workflow = store.get_workflow(repo, number)
        rev = _issue_hash(issue)
        if workflow and workflow["revision_hash"] == rev:
            return "skipped: revision unchanged"
        if workflow and workflow["state"] == "implementing":
            # DESIGN §6: changed content mid-implementation pauses for a human.
            store.transition(repo, number, {"implementing"}, "waiting_for_human",
                             source=source, kind="issue_changed_mid_implementation",
                             updates={"revision_hash": rev})
            project(repo, number, issue)
            return "paused: issue changed during implementation"
        return start_triage(repo, issue, source)

    if action == "labeled":
        label = payload.get("label", {}).get("name", "")
        if label == "agent:implement":
            return start_implementation(repo, issue, source=source,
                                        authorised_by=payload.get("sender", {}).get("login", "label"))
        return f"ignored label {label}"

    if action == "closed":
        workflow = store.get_workflow(repo, number)
        if workflow and workflow["state"] in ACTIVE_STATES:
            _, devin = clients()
            if workflow.get("impl_session_id"):
                try:
                    devin.archive_session(workflow["impl_session_id"])
                except Exception:  # session may already be terminal
                    logger.warning("archive failed for %s", workflow["impl_session_id"])
            store.transition(repo, number, None, "cancelled", source=source, kind="issue_closed")
            project(repo, number, issue)
            return "workflow cancelled (issue closed)"
        return "ignored: no active workflow"

    return f"ignored issues.{action}"


COMMAND_RE = re.compile(r"^/agent\s+(implement|review|retry|pause|cancel|status)\b", re.MULTILINE)


async def _on_issue_comment(payload: dict, source: str) -> str:
    repo = payload["repository"]["full_name"]
    issue = payload["issue"]
    number = issue["number"]
    comment = payload["comment"]
    author = comment.get("user", {}).get("login", "")
    body = comment.get("body", "") or ""

    match = COMMAND_RE.search(body)
    workflow = store.get_workflow(repo, number)

    if match:
        if comment.get("author_association") not in AUTHORISED_ASSOCIATIONS:
            store.record_event(source=source, kind="command_unauthorised", repo=repo,
                               issue_number=number, detail={"author": author, "command": match.group(1)})
            return "refused: unauthorised command"
        command = match.group(1)
        gh, devin = clients()
        if command == "implement":
            return start_implementation(repo, issue, source=source, authorised_by=author)
        if command == "status":
            if workflow:
                gh.create_comment(number, projection.render_status_comment(workflow))
            return "status posted"
        if command in ("pause", "cancel"):
            if workflow and workflow.get("impl_session_id") and command == "cancel":
                try:
                    devin.archive_session(workflow["impl_session_id"])
                except Exception:
                    logger.warning("archive failed")
            store.transition(repo, number, None,
                             "cancelled" if command == "cancel" else "waiting_for_human",
                             source=source, kind=f"command_{command}", detail={"author": author})
            project(repo, number, issue)
            return f"{command} applied"
        if command in ("review", "retry"):
            store.record_event(source=source, kind=f"command_{command}", repo=repo,
                               issue_number=number, detail={"author": author})
            return f"{command} recorded (handled by PR flow / reconcile)"

    # Not a command: a human answer while the session waits resumes it.
    if (workflow and workflow["state"] == "waiting_for_human"
            and workflow.get("impl_session_id")
            and comment.get("author_association") in AUTHORISED_ASSOCIATIONS):
        _, devin = clients()
        devin.send_message(workflow["impl_session_id"],
                           f"Answer from {author} on the issue:\n\n{body}")
        store.transition(repo, number, {"waiting_for_human"}, "implementing",
                         source=source, kind="human_answer_forwarded",
                         updates={"pending_question": None})
        project(repo, number)
        return "answer forwarded; session resumed"
    return "ignored comment"


CLOSES_RE = re.compile(r"(?:close[sd]?|fixe?[sd]?|resolve[sd]?)\s+#(\d+)", re.IGNORECASE)


def _linked_issue(pr: dict) -> int | None:
    match = CLOSES_RE.search(pr.get("body") or "")
    return int(match.group(1)) if match else None


async def _on_pull_request(payload: dict, source: str) -> str:
    repo = payload["repository"]["full_name"]
    pr = payload["pull_request"]
    action = payload["action"]
    number = _linked_issue(pr)
    if number is None or store.get_workflow(repo, number) is None:
        return "ignored: PR not linked to a tracked issue"
    head_sha = pr["head"]["sha"]

    if action in ("opened", "ready_for_review", "synchronize"):
        store.transition(repo, number, {"implementing", "pull_request_open", "changes_requested"},
                         "pull_request_open", source=source, kind=f"pr_{action}",
                         updates={"pr_number": pr["number"], "pr_url": pr["html_url"],
                                  "pr_head_sha": head_sha})
        _, devin = clients()
        if devin.should_trigger_review(pr_url=pr["html_url"], commit_sha=head_sha):
            devin.trigger_pr_review(pr["html_url"])
            store.transition(repo, number, {"pull_request_open"}, "reviewing",
                            source=source, kind="review_triggered", detail={"sha": head_sha})
        project(repo, number)
        return "PR linked; review triggered or already present"

    if action == "closed":
        merged = pr.get("merged", False)
        gh, devin = clients()
        workflow = store.get_workflow(repo, number)
        if merged:
            store.transition(repo, number, None, "merged", source=source, kind="pr_merged")
            gh.close_issue(number)
            if workflow and workflow.get("impl_session_id"):
                try:
                    devin.archive_session(workflow["impl_session_id"])
                except Exception:
                    logger.warning("archive failed")
            project(repo, number)
            return "merged; issue closed; session archived"
        store.transition(repo, number, None, "blocked", source=source, kind="pr_closed_unmerged")
        project(repo, number)
        return "PR closed without merge; workflow blocked"

    return f"ignored pull_request.{action}"


async def _on_pr_review(payload: dict, source: str) -> str:
    repo = payload["repository"]["full_name"]
    pr = payload["pull_request"]
    review = payload["review"]
    author = review.get("user", {}).get("login", "")
    number = _linked_issue(pr)
    if number is None or (workflow := store.get_workflow(repo, number)) is None:
        return "ignored: PR not linked to a tracked issue"

    findings = [review["body"]] if review.get("body") else []
    if not findings:
        return "ignored: empty review"

    # Devin Review signals a clean pass in its body template ("No Issues
    # Found"), with review state COMMENTED either way — a clean pass releases
    # the workflow instead of being forwarded as a "finding".
    if author == DEVIN_REVIEW_BOT and re.search(
            r"no (potential )?(issues|bugs) (found|to report)", findings[0], re.IGNORECASE):
        store.transition(repo, number, {"reviewing", "pull_request_open", "changes_requested"},
                         "ready_for_human_review", source=source, kind="review_clean")
        project(repo, number)
        return "clean review; ready for human review"

    if author == DEVIN_REVIEW_BOT:
        if workflow["review_iteration"] >= MAX_REVIEW_CYCLES:
            store.transition(repo, number, None, "waiting_for_human", source=source,
                             kind="review_cap_reached",
                             updates={"pending_question": "Automatic review-fix cap reached; unresolved findings need a human."})
            project(repo, number)
            return "review cap reached; escalated"
        forwarded = json.loads(workflow["forwarded_findings"])
        fresh = [f for f in findings
                 if hashlib.sha256(f.encode()).hexdigest()[:16] not in forwarded]
        if not fresh:
            return "skipped: findings already forwarded"
        _, devin = clients()
        devin.send_message(workflow["impl_session_id"],
                           prompts.render_feedback_prompt(source="Devin Review", items=fresh))
        forwarded += [hashlib.sha256(f.encode()).hexdigest()[:16] for f in fresh]
        store.transition(repo, number, {"reviewing", "pull_request_open"}, "changes_requested",
                         source=source, kind="review_forwarded",
                         updates={"review_iteration": workflow["review_iteration"] + 1,
                                  "forwarded_findings": json.dumps(forwarded)})
        project(repo, number)
        return f"forwarded {len(fresh)} finding(s); iteration {workflow['review_iteration'] + 1}"

    if payload["review"].get("author_association") in AUTHORISED_ASSOCIATIONS and workflow.get("impl_session_id"):
        _, devin = clients()
        devin.send_message(workflow["impl_session_id"],
                           prompts.render_feedback_prompt(source=f"human review by {author}", items=findings))
        store.record_event(source=source, kind="human_review_forwarded", repo=repo,
                           issue_number=number, detail={"author": author})
        return "human review forwarded (not counted against cap)"
    return "ignored review"


ROUTES = {
    "issues": _on_issue_event,
    "issue_comment": _on_issue_comment,
    "pull_request": _on_pull_request,
    "pull_request_review": _on_pr_review,
}


async def handle_event(event_name: str, payload: dict, *,
                       source: str = "webhook", delivery_id: str | None = None) -> dict:
    """Single entry point for all ingestion paths. Returns a summary dict."""
    sender = payload.get("sender", {}).get("login", "")

    repo = payload.get("repository", {}).get("full_name")
    issue_number = (payload.get("issue") or {}).get("number") \
        or _linked_issue(payload.get("pull_request") or {})

    # Delivery dedup (webhook redeliveries and replays are no-ops).
    if not store.record_event(source=source, kind=f"{event_name}.{payload.get('action')}",
                              repo=repo, issue_number=issue_number, delivery_id=delivery_id,
                              detail={"sender": sender}):
        return {"result": "skipped: duplicate delivery", "event": event_name}

    # Actor guard: our own writes come back as events; drop them. Devin's PR
    # lifecycle events (it opens the draft PRs) and its reviews are data; its
    # comments are the loop risk and are never processed as commands.
    # Exception: command labels (agent:implement/review/pause/cancel) are only
    # ever applied by humans — process them even when SELF_LOGIN is a personal
    # account shared with the operator.
    command_label = (event_name == "issues" and payload.get("action") == "labeled"
                     and payload.get("label", {}).get("name") in
                     ("agent:implement", "agent:review", "agent:pause", "agent:cancel"))
    command_comment = (event_name == "issue_comment" and payload.get("action") == "created"
                       and (payload.get("comment", {}).get("body") or "").lstrip()
                       .startswith("/agent"))
    if sender and sender == _self_login() and not (command_label or command_comment):
        return {"result": "skipped: self-authored event", "event": event_name}
    if sender == DEVIN_REVIEW_BOT and event_name == "issue_comment":
        return {"result": "skipped: bot comment", "event": event_name}

    handler = ROUTES.get(event_name)
    if handler is None:
        return {"result": f"ignored: no route for {event_name}", "event": event_name}
    if repo is None or issue_number is None:
        return {"result": "ignored: no issue context", "event": event_name}

    async with _lock(repo, issue_number):
        try:
            result = await handler(payload, source)
        except Exception:
            logger.exception("handler failed for %s#%s %s", repo, issue_number, event_name)
            store.record_event(source=source, kind="handler_error", repo=repo,
                               issue_number=issue_number, detail={"event": event_name})
            raise
    logger.info("event %s #%s -> %s", event_name, issue_number, result)
    return {"result": result, "event": event_name, "issue": issue_number}
