"""
Reconciliation loop (DESIGN.md §6): the periodic trigger and the safety net.

Every pass: (1) poll non-terminal Devin sessions and apply completions,
questions and errors; (2) scan the fork for drift the webhook path missed and
feed it through the same handle_event entry point; (3) repair projections.
Because a pass can reconstruct everything, polling-only mode (no webhook
ingress) is a complete deployment.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from app import handler, store

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = int(os.getenv("RECONCILE_INTERVAL", "20"))

SESSION_TERMINAL = {"exit", "error", "cancelled", "archived"}
SESSION_WAITING = {"waiting_for_user", "waiting_for_approval"}

# Field names per the v3 SessionResponse schema: status is an enum
# (new/claimed/running/exit/error/suspended/resuming); the waiting states
# (waiting_for_user / waiting_for_approval) surface in status_detail.
def _session_status(session: dict) -> str:
    return session.get("status") or ""


def _session_waiting(session: dict) -> bool:
    return session.get("status_detail") in SESSION_WAITING


def _structured_output(session: dict) -> dict | None:
    out = session.get("structured_output")
    if isinstance(out, str):
        try:
            return json.loads(out)
        except ValueError:
            return None
    return out


def _acu(session: dict) -> float | None:
    return session.get("acus_consumed")


# ------------------------------------------------------------ session polling

async def _poll_triage(workflow: dict) -> None:
    _, devin = handler.clients()
    repo, number = workflow["repo"], workflow["issue_number"]
    session = devin.get_session(workflow["triage_session_id"])
    status = _session_status(session)

    # Sessions deliver structured_output and then park in waiting_for_user
    # rather than exiting (observed live) — completion is keyed on the output
    # being present, not on status == "exit".
    triage = _structured_output(session)
    if triage is not None:
        if acu := _acu(session):
            store.update_workflow(repo, number, acu_spent=(workflow.get("acu_spent") or 0) + acu)
        async with handler._lock(repo, number):
            result = handler.apply_triage_result(repo, number, triage, source="reconcile")
        try:  # disposable session: tidy the registry once the result is banked
            devin.archive_session(workflow["triage_session_id"])
        except Exception:
            logger.warning("archive failed for triage session %s", workflow["triage_session_id"])
        logger.info("triage #%s: %s", number, result)
    elif status == "error":
        store.transition(repo, number, {"triaging"}, "failed", source="reconcile",
                         kind="triage_error", detail={"session": workflow["triage_session_id"]})
        handler.project(repo, number)


async def _poll_implementation(workflow: dict) -> None:
    gh, devin = handler.clients()
    repo, number = workflow["repo"], workflow["issue_number"]
    session = devin.get_session(workflow["impl_session_id"])
    status = _session_status(session)

    # Final structured output wins even while the session sits in
    # waiting_for_user — sessions park rather than exit after finishing.
    if _session_waiting(session) and _structured_output(session) is None:
        question = _last_question(devin, workflow["impl_session_id"]) or \
            "The implementation session is waiting for input."
        if workflow.get("pending_question") != question:  # idempotent question posting
            gh.create_comment(number, f"The agent needs an answer to continue:\n\n> {question}")
            store.transition(repo, number, {"implementing", "changes_requested"},
                             "waiting_for_human", source="reconcile", kind="question_surfaced",
                             updates={"pending_question": question})
            handler.project(repo, number)
        return

    if status == "exit" or _structured_output(session) is not None:
        result = _structured_output(session) or {}
        if acu := _acu(session):
            store.update_workflow(repo, number, acu_spent=(workflow.get("acu_spent") or 0) + acu)
        outcome = result.get("outcome")
        if outcome in ("pr_opened", "pr_updated"):
            if workflow["state"] != "implementing" and result.get("pr_url") == workflow.get("pr_url"):
                return  # already banked this result; avoid re-recording every pass
            # The PR webhook/drift path does the linking; just record the result.
            store.record_event(source="reconcile", kind="impl_finished", repo=repo,
                               issue_number=number, detail={"outcome": outcome,
                                                            "pr_url": result.get("pr_url")})
            if workflow["state"] == "implementing" and result.get("pr_url"):
                store.transition(repo, number, {"implementing"}, "pull_request_open",
                                 source="reconcile", kind="impl_reported_pr",
                                 updates={"pr_url": result["pr_url"]})
        elif outcome == "needs_human":
            questions = "\n".join(f"- {q}" for q in result.get("questions", [])) or "- (unspecified)"
            gh.create_comment(number, f"The agent needs a human decision:\n\n{questions}")
            store.transition(repo, number, {"implementing"}, "waiting_for_human",
                             source="reconcile", kind="impl_needs_human",
                             updates={"pending_question": (result.get("questions") or ["unspecified"])[0]})
        else:  # blocked | stale_revision | failed | missing
            store.transition(repo, number, {"implementing", "changes_requested"}, "blocked",
                             source="reconcile", kind="impl_blocked",
                             detail={"outcome": outcome, "reason": result.get("blocking_reason")})
        handler.project(repo, number)
    elif status == "error":
        store.transition(repo, number, {"implementing", "changes_requested"}, "blocked",
                         source="reconcile", kind="impl_error")
        handler.project(repo, number)


def _last_question(devin, session_id: str) -> str | None:
    try:
        messages = devin.get_messages(session_id)
    except Exception:
        return None
    for message in reversed(messages):
        if message.get("type") in ("devin_message", "message") and message.get("message"):
            return message["message"]
    return None


async def poll_reviews() -> None:
    """Polling-mode substitute for pull_request_review webhooks: when a Devin
    Review completes, feed its GitHub review through the normal event path, or
    release the workflow if the review came back clean."""
    gh, devin = handler.clients()
    for wf in store.list_workflows({"reviewing"}):
        if not (wf.get("pr_url") and wf.get("pr_head_sha")):
            continue
        review = devin.get_pr_review(pr_url=wf["pr_url"], commit_sha=wf["pr_head_sha"])
        status = (review or {}).get("status")
        if status not in ("completed", "errored", "cancelled"):
            continue
        repo, number = wf["repo"], wf["issue_number"]
        pr = gh.get_pull_request(wf["pr_number"])
        bot_reviews = [r for r in gh.list_pr_reviews(wf["pr_number"])
                       if r.get("user", {}).get("login") == handler.DEVIN_REVIEW_BOT
                       and (r.get("body") or "").strip()]
        if status == "completed" and bot_reviews:
            for r in bot_reviews:
                await handler.handle_event(
                    "pull_request_review",
                    {"action": "submitted", "review": r, "pull_request": pr,
                     "repository": {"full_name": repo},
                     "sender": {"login": handler.DEVIN_REVIEW_BOT}},
                    source="reconcile",
                )
        else:  # clean review, errored, or cancelled: hand to humans either way
            store.transition(repo, number, {"reviewing"}, "ready_for_human_review",
                             source="reconcile", kind=f"review_{status}",
                             detail={"findings": 0})
            handler.project(repo, number)


async def poll_sessions() -> None:
    for workflow in store.list_workflows({"triaging"}):
        if workflow.get("triage_session_id"):
            await _poll_triage(workflow)
    for workflow in store.list_workflows({"implementing", "changes_requested", "waiting_for_human"}):
        if workflow.get("impl_session_id") and workflow["state"] != "waiting_for_human":
            await _poll_implementation(workflow)


# ----------------------------------------------------------------- drift scan

_last_scan: datetime | None = None


def _initial_scan_window() -> datetime:
    """First pass after boot: resume just before the last completed scan's
    cursor (a meta key — the cursor is state, not audit history), falling back
    to the legacy event marker, then to DRIFT_LOOKBACK_HOURS (default 7 days).
    A 1-hour window here once made a fresh container silently ignore issues
    seeded earlier the same day."""
    cursor = store.get_meta("drift_cursor")
    if cursor:
        return datetime.fromisoformat(cursor) - timedelta(minutes=10)
    marker = store.latest_event("drift_scan_completed")
    if marker:
        return datetime.fromisoformat(marker["ts"]) - timedelta(minutes=10)
    lookback = int(os.getenv("DRIFT_LOOKBACK_HOURS", "168"))
    return datetime.now(timezone.utc) - timedelta(hours=lookback)


async def drift_scan() -> None:
    """Synthesise events for fork activity the webhook path missed. Makes
    polling-only mode complete. The scan cursor advances only when a pass
    completes: a mid-pass failure must not shrink the window and strand the
    unprocessed remainder."""
    global _last_scan
    gh, _ = handler.clients()
    # Overlap each window: the issues list API is eventually consistent, and an
    # item indexed a few seconds late must not fall between two cursors.
    # Replays are no-ops (revision hash, session registry, delivery dedup).
    since = (_last_scan - timedelta(minutes=2)) if _last_scan else _initial_scan_window()
    pass_started = datetime.now(timezone.utc)

    for item in gh.list_recent_issues(since.isoformat(timespec="seconds")):
        number = item["number"]
        sender = {"login": "reconcile"}
        base = {"repository": {"full_name": gh.repo}, "sender": sender}
        if "pull_request" in item:
            # PR facts come from the PR endpoint; reuse the PR route. Skip when
            # nothing changed (same head SHA, already in a post-review state) so
            # the overlap window doesn't re-synthesize events every pass.
            pr = gh.get_pull_request(number)
            linked = handler._linked_issue(pr)
            wf = store.get_workflow(gh.repo, linked) if linked else None
            if wf is None:
                continue  # PR for an untracked issue: nothing to do, no event
            if (pr.get("state") != "closed"
                    and wf.get("pr_head_sha") == pr["head"]["sha"]
                    and wf["state"] in ("reviewing", "changes_requested",
                                        "ready_for_human_review", "waiting_for_human")):
                continue
            if pr.get("state") == "closed" and wf["state"] not in handler.ACTIVE_STATES:
                continue  # closure already processed; don't re-record on every window
            action = "closed" if pr.get("state") == "closed" else "synchronize"
            await handler.handle_event(
                "pull_request", {**base, "action": action, "pull_request": pr},
                source="reconcile",
            )
            continue
        workflow = store.get_workflow(gh.repo, number)
        if item.get("state") == "closed":
            if workflow and workflow["state"] in handler.ACTIVE_STATES:
                await handler.handle_event("issues", {**base, "action": "closed", "issue": item},
                                           source="reconcile")
            continue
        if workflow is None:
            await handler.handle_event("issues", {**base, "action": "opened", "issue": item},
                                       source="reconcile")
        elif handler._issue_hash(item) != workflow["revision_hash"]:
            await handler.handle_event("issues", {**base, "action": "edited", "issue": item},
                                       source="reconcile")
        elif any(l["name"] == "agent:implement" for l in item.get("labels", [])) \
                and workflow["state"] in ("awaiting_approval", "ready_for_implementation"):
            await handler.handle_event(
                "issues", {**base, "action": "labeled", "issue": item,
                           "label": {"name": "agent:implement"}},
                source="reconcile",
            )
        elif workflow["state"] in ("awaiting_approval", "ready_for_implementation",
                                   "waiting_for_human", "needs_information"):
            # The issue's updated_at moved without a material change or command
            # label — likely a new comment. Comments are how commands and human
            # answers arrive; without a webhook this scan is their only path.
            # Dedup by comment id so overlap replays are no-ops.
            for cm in gh.list_issue_comments(number, since.isoformat(timespec="seconds")):
                author = cm.get("user", {}).get("login", "")
                if author == handler.DEVIN_REVIEW_BOT:
                    continue
                await handler.handle_event(
                    "issue_comment",
                    {**base, "action": "created", "issue": item, "comment": cm,
                     "sender": {"login": author}},
                    source="reconcile", delivery_id=f"comment-{cm['id']}",
                )
    _last_scan = pass_started
    store.set_meta("drift_cursor", pass_started.isoformat(timespec="seconds"))


# ----------------------------------------------------------------------- loop

async def reconcile_once() -> None:
    await poll_sessions()
    await poll_reviews()
    await drift_scan()
    for repo, number in list(handler.projection_dirty):
        handler.project(repo, number)


def _mark_all_projections_dirty() -> None:
    """On boot, queue every non-terminal workflow for one re-projection —
    heals labels/comments missed while e.g. the GitHub token lacked write
    permission in a previous run."""
    for wf in store.list_workflows():
        if wf["state"] in handler.ACTIVE_STATES:
            handler.projection_dirty.add((wf["repo"], wf["issue_number"]))


async def reconcile_loop() -> None:
    logger.info("reconcile loop starting (interval %ss)", INTERVAL_SECONDS)
    _mark_all_projections_dirty()
    while True:
        try:
            await reconcile_once()
        except Exception:
            logger.exception("reconcile pass failed")
            store.record_event(source="reconcile", kind="reconcile_error")
        await asyncio.sleep(INTERVAL_SECONDS)
