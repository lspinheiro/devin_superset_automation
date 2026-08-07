# Devin Superset Automation

An event-driven controller that remediates GitHub issues in an Apache Superset
fork using [Devin](https://devin.ai) cloud agents. Issues are triaged by a
disposable Devin session, held for human approval, implemented by a resumable
session that opens a draft PR, reviewed by Devin Review, and released back to a
human to merge. A built-in dashboard and report show throughput, success rate,
escalations and ACU spend.

The controller is one Docker container. State lives in SQLite on a volume;
GitHub labels and one status comment per issue are the human interface. Agents
propose; the controller validates and executes every state change.

```
issue opened ──► triage session ──► awaiting approval ──► implementation session
                (structured output)   (human: label/comment)   (draft PR, Closes #n)
                                                                    │
human merges ◄── ready for human review ◄── Devin Review ◄──────────┘
                 (clean pass)   (findings: max 1 auto-fix cycle, then escalate)
```

## Prerequisites

- Docker + Docker Compose
- A GitHub account/org with a fork of `apache/superset`
- A Devin **Team or Enterprise** organisation (API access)
- `gh` CLI authenticated (for seeding and setup commands)

## One-time setup

### 1. Devin organisation

1. Create an API key (Settings → API). A service user with `ManageOrgSessions`
   and `UseReviewManual` is recommended; note the `org_id`.
2. Connect the fork under Settings → Integrations → GitHub so sessions can
   clone and push. Devin's GitHub App opens the draft PRs; the controller
   never pushes code.
3. **Environment blueprint** (Settings → Environment → Blueprints → add the
   fork): install system libraries and toolchains in `initialize`, dependencies
   in `maintenance`, and test/lint commands as `knowledge`. Wait for a green
   build, verify with one throwaway session that a scoped frontend test and a
   scoped pytest run pass, then pin the snapshot (Settings → Environment →
   Snapshots) so nightly rebuilds can't drift under a demo.
4. **Playbooks** (Settings → Playbooks): create five, one each for
   issue triage, bug fix, test addition, small enhancement and documentation.
   Get their IDs
   (`GET /v3/organizations/{org_id}/playbooks`) and paste them into
   `PLAYBOOKS` in `app/policy.py`.

### 2. GitHub fork

1. Enable issues on the fork (forks disable them by default):

   ```bash
   gh api -X PATCH repos/<owner>/superset -f has_issues=true
   ```

2. Create a fine-grained PAT restricted to the fork with **Issues: read/write**
   and **Pull requests: read/write** only. If the fork is in an org, issue the
   token with the org as resource owner.
3. Create the label namespace:

   ```bash
   for l in implement review pause cancel; do
     gh label create "agent:$l" --repo <owner>/superset --color 0E8A16 --force
   done
   for l in triaging needs-info awaiting-approval implementing reviewing needs-human ready blocked; do
     gh label create "agent:$l" --repo <owner>/superset --color 5319E7 --force
   done
   ```

### 3. Configuration

```bash
cp .env.example .env
```

| Variable | Value |
| --- | --- |
| `DEVIN_API_KEY` | Devin API key |
| `DEVIN_ORG_ID` | Devin organisation id (`org-…`) |
| `GH_TOKEN` | the fine-grained PAT |
| `GH_REPO` | `<owner>/superset` |
| `SELF_LOGIN` | the GitHub login the PAT belongs to (loop protection) |
| `WEBHOOK_SECRET` | any random string; only needed if you configure a webhook |

Optional: `RECONCILE_INTERVAL` (seconds between polling passes, default 20),
`DRIFT_LOOKBACK_HOURS` (first-boot scan window, default 168),
`MAX_REVIEW_CYCLES` (automatic review-fix cycles, default 1).

## Run the workflow end to end

### Start the controller

```bash
docker compose up -d --build
```

Open the dashboard at <http://localhost:8000>. **No webhook is required**: a
reconciliation loop polls the fork and the Devin API every ~20s, so
`docker compose up` with a filled `.env` is a complete deployment. (A webhook
is a latency upgrade; see "Event delivery modes" below.)

### Seed issues

```bash
python3 scripts/seed_issues.py                        # full 10-issue set
python3 scripts/seed_issues.py devin/test_issues.json # 2-issue test set
```

Seeding is idempotent (`seeded_issues.json` records what exists). Within one
polling pass, each new issue appears on the dashboard in **Triaging** and a
Devin triage session starts (~5 ACU cap each).

### Triage → approval

Triage takes 2–10 minutes per issue. When it completes, the issue receives:

- one `agent:*` status label (usually `agent:awaiting-approval`), and
- a maintained **status comment** with the full assessment: classification,
  risk, confidence, root-cause reasoning, proposed implementation, acceptance
  criteria, planned validation commands, and a **How to act** section.

High-risk or security-classified issues go straight to `agent:human-only` and
the agent will not act on them. Nothing is ever implemented without approval.

**To approve**, as a repo owner/member/collaborator, either:

- add the **`agent:implement`** label to the issue, or
- comment **`/agent implement`**.

Both are picked up within ~30s. Other commands: `/agent cancel` (stop),
`/agent status` (post current state). Do not use Devin's sidebar
"Assign to Agent" button; it starts an unmanaged session outside this system.

### Implementation → review → merge

After approval, one resumable Devin session per issue:

1. Reproduces the defect, fixes it, runs scoped tests/lint, and opens a
   **draft PR** with `Closes #<issue>` (typically 5–15 minutes; ACU-capped).
2. The controller triggers **Devin Review** on the PR's head commit (once per
   commit). Review findings are forwarded back to the same session for at most
   `MAX_REVIEW_CYCLES` automatic fix rounds; anything beyond that escalates to
   `agent:needs-human`. A clean review moves the issue to `agent:ready`.
3. **A human reviews and merges** the draft PR. On merge the controller closes
   the issue and archives the session. The agent never merges.

If the session needs a decision mid-flight, the issue moves to
`agent:needs-human` with the question posted as a comment. An authorised
maintainer's reply is forwarded to the session, which resumes automatically.

### Watch it

| Surface | URL | What it answers |
| --- | --- | --- |
| Dashboard | `http://localhost:8000/` | live pipeline board, KPIs, activity feed (10s refresh) |
| Report | `http://localhost:8000/report` | throughput, success rate, escalations, ACU spend, per-stage cycle times (`?since_hours=24`, `?format=md`/`json`) |
| Status API | `http://localhost:8000/status`, `/status/<issue>` | machine-readable state |
| Logs | `docker compose logs -f` | one line per event |

Every number derives from an append-only `events` table in SQLite; the Devin
side is visible in the org's sessions view (sessions are tagged
`repo:…`, `issue:…`, `role:…`).

## Event delivery modes

1. **Polling (default).** The reconciliation loop discovers new issues, edits,
   approval labels, command comments, PR activity and review results by
   polling. Zero ingress required.
2. **Webhook (optional, faster).** Point a repository webhook (events: issues,
   issue_comment, pull_request, pull_request_review; secret = `WEBHOOK_SECRET`)
   at `POST /webhook`. For local demos:

   ```bash
   gh webhook forward --repo <owner>/superset \
     --events issues,issue_comment,pull_request,pull_request_review \
     --url http://localhost:8000/webhook --secret $WEBHOOK_SECRET
   ```

3. **Simulation.** Replay or synthesise events without touching webhook
   config. Useful for testing handlers:

   ```bash
   curl -X POST localhost:8000/simulate -H 'Content-Type: application/json' \
     -d '{"issue": 13, "action": "opened"}'
   ```

## Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Nothing happens after seeding | Check `docker compose logs` for GitHub/Devin auth errors; verify both `.env` keys with `curl -H "Authorization: Bearer $DEVIN_API_KEY" https://api.devin.ai/v3/organizations/$DEVIN_ORG_ID/sessions?limit=1` |
| `projection_error` events on the dashboard | The PAT lacks Issues/PR write on the fork; fix the token; the controller retries the writes automatically |
| Approval label/comment ignored | The actor must be an owner/member/collaborator; comments must start with `/agent` |
| Session hits its ACU cap / errors | Issue moves to `agent:blocked` with an event; inspect the linked session log |
| Triage sessions slow on first run | The environment blueprint snapshot isn't built/pinned, so sessions are paying setup cost |
| Container restarted mid-run | Safe: state is on the `agent-data` volume and the loop reconciles from GitHub + Devin on boot |

## Reset

```bash
docker compose down
docker volume rm devin_superset_automation_agent-data   # wipe controller state
rm -f seeded_issues.json                                # allow re-seeding
```

Close (or delete) the previously seeded issues and PRs in the fork, then start
again from "Run the workflow end to end". Controller state is always
re-derivable from GitHub + the Devin API. A reset never loses source data.

## Layout

```
app/            controller: FastAPI app, event handlers, reconcile loop,
                Devin/GitHub clients, policy, prompts, SQLite store
app/schemas/    JSON Schemas enforced on session structured output
scripts/        seed_issues.py (create issues in the fork), simulate.py
devin/          issue datasets (selected_issues.json, test_issues.json)
slides/         presentation deck (npx @slidev/cli slides/slides.md --open)
```
