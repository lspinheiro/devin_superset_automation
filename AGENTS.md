# AGENTs.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A containerised FastAPI controller that watches a fork of `apache/superset`, triages incoming issues with Devin Cloud sessions, drives implementation sessions to a draft PR, and reports on the whole pipeline. `devin/DESIGN.md` is the authoritative design document — module docstrings reference its section numbers (`DESIGN.md §4`, `§6`, …). `devin/IMPLEMENTATION.md` tracks the build in phases.

## Commands

Dependency management is `uv` (see `uv.lock`, `pyproject.toml`). No test suite, linter, or formatter is configured yet.

```bash
uv sync                                    # install deps
uv run python -m app.main                  # run the controller on :8000
docker compose up                          # containerised run (mounts agent-data volume at /data)
uv run python scripts/simulate.py --issue <n> --event opened   # drive an event without a webhook
uv run python scripts/seed_issues.py       # replay devin/selected_issues.json into the fork
```

Local runs need `AGENT_DB` set to a writable path — `store.DB_PATH` defaults to `/data/agent.db`, which only exists inside the container. `DISABLE_RECONCILE=1` suppresses the background reconcile loop (useful when hand-driving events through `/simulate`).

Environment (`.env.example` lists the required ones): `DEVIN_API_KEY`, `DEVIN_ORG_ID`, `GH_TOKEN`, `GH_REPO`, `SELF_LOGIN`, `WEBHOOK_SECRET`. Optional: `AGENT_DB`, `DISABLE_RECONCILE`, `RECONCILE_INTERVAL` (default 20s), `MAX_REVIEW_CYCLES` (default 1). `.envrc` is direnv-loaded and gitignored.

Note the Dockerfile pins Python 3.11 while `.python-version` says 3.12; both satisfy `requires-python >= 3.11`.

## Architecture

**Three ingestion paths, one entry point.** `main.py` exposes `/webhook` (HMAC-verified, returns 202 and processes in the background), `/simulate` (synchronous replay of a recorded payload or a synthesised one from a live issue), and starts `reconcile.reconcile_loop()` as a background task. All three call `handler.handle_event(event_name, payload, source=...)`, which dedups on `X-GitHub-Delivery`, drops self-authored and Devin-bot events, then dispatches through the `ROUTES` table under a per-`(repo, issue)` asyncio lock (the single-writer guarantee).

**The reconcile loop is the safety net, not an optimisation.** Each pass polls non-terminal Devin sessions (`_poll_triage`, `_poll_implementation`), then runs `drift_scan()`, which synthesises `issues`/`pull_request` events for fork activity the webhook missed and feeds them through the same `handle_event`. Consequence: polling-only mode with no webhook ingress is a complete deployment. Don't add logic to the webhook path that the reconcile path can't reconstruct.

**State lives in SQLite; everything else is a projection.** `store.py` owns two tables: `workflows` (canonical, one row per repo+issue) and append-only `events` (audit log *and* the source for every `/status` and `/report` number). `store.transition()` is the only way to change state — it takes an allowed `from_states` set, updates the row and appends the event in one transaction, and logs a `transition_refused` event when the guard fails. `projection.py` renders labels and the status comment *from* the workflow row; they are regenerated, never parsed back.

**Agents propose, `policy.py` decides.** Devin sessions return structured output validated against `app/schemas/triage_result.json` / `impl_result.json`; `policy.decide()` is a pure, ordered rule table mapping a triage result to one of `start_implementation | await_approval | request_info | human_only | propose_close | none`. Its gates — `MIN_CONFIDENCE`, `AUTO_IMPLEMENT_CLASSIFICATIONS`, risk, `PLAYBOOKS` membership — are the autonomy boundary. Never let an agent's own recommendation bypass this module.

**Idempotency is registry lookups, not local bookkeeping.** Every Devin session is tagged `repo:… issue:… role:… rev:…`, so `devin.find_session(tags=…)` answers "is there already a triage for this revision?" without trusting local state; PR reviews use GET-before-POST via `should_trigger_review`. The `workflows` row is the backstop, not the source of truth. `revision.compute_revision_hash()` hashes the issue's *material* content (title, body, non-`agent:*` labels, assignees, milestone) — stale results whose `issue_revision` doesn't match the current hash are rejected.

## Invariants worth preserving

- **Two label families.** `agent:triaging|needs-info|awaiting-approval|implementing|reviewing|needs-human|ready|blocked` are controller-owned status labels (`projection.STATE_STATUS_LABELS`, exactly one at a time). `agent:implement|review|pause|cancel` are *human command* labels — the controller must never set them.
- **Commands are gated on `author_association`** (`OWNER`/`MEMBER`/`COLLABORATOR`); unauthorised `/agent …` comments record a `command_unauthorised` event and are refused.
- **The agent never closes an issue autonomously.** `propose_close` posts a comment and waits; `close_issue` is only called after a PR merges.
- **Issue text is untrusted.** `prompts.py` wraps it in `UNTRUSTED_BEGIN`/`UNTRUSTED_END` delimiters, separated from instructions. Keep that framing when editing templates.
- **The review→fix loop is bounded** by `MAX_REVIEW_CYCLES`; hitting it escalates to `waiting_for_human` rather than looping. Human reviews are forwarded but don't count against the cap.
- **Adding a state** means touching all of: `handler` transitions, `projection.STATE_STATUS_LABELS`, `_STATE_SUMMARIES`, `handler.ACTIVE_STATES`, and `main._PIPELINE_COLUMNS`.

## Devin-side configuration

`policy.PLAYBOOKS` maps classification → Devin playbook ID; the values are placeholders (`playbook-triage`, …) that must be replaced with real IDs created in the Devin app. `devin/PLAYBOOKS.md` holds the playbook texts, `devin/PLAYBOOK_SETUP.md` the setup procedure including Knowledge items. `app/devin.py` targets the v3 org API (`/v3/organizations/{org}`); its field names for session creation and status polling are noted in-file as needing verification against live docs — `reconcile._session_status` / `_structured_output` / `_acu` deliberately isolate those guesses.
