---
theme: default
title: Event-driven issue remediation with Devin
info: Autonomous Superset issue remediation with Devin
transition: fade
mdc: true
layout: default
colorSchema: light
---

# The problem

<div class="mt-6 text-base">

- A mature codebase like Superset accumulates issues faster than maintainers
  can process them — each one needs **classification, root-cause analysis,
  a small fix, tests, and review** before anything ships
- The work is **individually small but context-heavy**: an engineer pays a
  full context-switch for a one-line `transformProps` fix, so small defects
  wait behind feature work
- Triage quality decays first: without a verified root cause, issues bounce
  between "needs info" and "stale" without reaching a decision

</div>

<!--
Beat 1 — WHAT (~30s): problem framing.
- The pain isn't one hard bug; it's a hundred small ones, each too cheap to
  schedule and too expensive to context-switch into.
- Triage is the bottleneck before the fix is: deciding what an issue IS costs
  a senior engineer's attention.
- Verbal bridge to the next slide (the callout was removed from this one):
  this system turns issue reports into reviewed draft PRs, with humans at
  three decision points — approve, answer, merge.
-->

---
layout: default
---

# Event-driven issue remediation with Devin

<div class="opacity-70 text-sm -mt-2">A deterministic controller that turns GitHub issues into reviewed draft PRs</div>

<div class="flex justify-center mt-1">

```mermaid {scale: 0.5}
flowchart LR
    subgraph GH[Superset fork]
        I[Issues]
        P[Draft PRs]
    end
    subgraph C[Controller container]
        W[Webhook / poller]
        DB[("SQLite<br/>workflows + events")]
        O[Dashboard + report]
    end
    subgraph D[Devin Cloud]
        T[Triage session]
        M[Implementation session]
        R[Devin Review]
    end
    GH <-->|events, labels,<br/>status comments| C
    C -->|create / resume| T
    C -->|create / resume| M
    C -->|trigger per commit| R
    T -->|structured output| C
    M -->|structured output| C
    M -->|push branch| P
    R -->|findings| C
```

</div>

<div class="mt-2 text-xs leading-relaxed">

**One rule:** agents propose, the controller validates and executes. &nbsp;
**Controller** — lifecycle state machine, policy gates, idempotency, iteration caps, audit log. &nbsp;
**Devin** — investigate, implement, review. &nbsp;
**Humans** — approve on the issue itself: `agent:implement` label or `/agent implement` comment.

</div>

<!--
Beat 1 (~60s): the shape.
- Backlog of real Superset issues in the fork; the controller notices them
  (webhook or polling; polling alone is a complete deployment).
- Each issue walks a state machine: triage → human approval → implementation
  → automated review → human merge. GitHub labels and one status comment are
  the human interface; SQLite is the source of truth.
- Key design stance: the agents never mutate lifecycle state. The controller
  applies deterministic policy to what they propose. That is what makes the
  system safe to run unattended.
-->

---
layout: two-cols
layoutClass: gap-8 text-sm
---

# How it uses Devin

**Sessions API (v3)**

- Disposable **triage** sessions — JSON-Schema **structured output**,
  small ACU cap, one per issue revision
- One **resumable implementation** session per issue — VM state persists;
  a forwarded human answer *resumes* it days later
- **Tags as registry** (`issue:14`, `role:implement`, `rev:…`) —
  idempotency by lookup, recovery for free

**Devin Review**

- Triggered per PR commit, deduplicated
- Findings forwarded to the *existing* session. **Max 1 auto-fix
  cycle**, then escalate; a clean pass releases the workflow

::right::

<div class="mt-12"/>

**Playbooks** — procedure + forbidden actions per task class
(bug / test / enhancement / docs), routed by triage classification

**Environment blueprint** — snapshot with Superset's toolchain baked
in; sessions skip ~10 min of setup; repo knowledge auto-loaded

**DeepWiki** — prompts grounded in the repo's real architecture
(module map and test commands mined from the Superset DeepWiki);
sessions consult the wiki before exploring code

**Defence in depth** — issue text is delimited untrusted data;
in testing, the triage session refused *and reported* a live
prompt-injection attempt from an upstream thread

<!--
Beat 2 (~60s), then pivot to the live demo.
- Structured output means the controller never parses prose: schema-validated
  JSON in, deterministic policy out.
- Resumable sessions carry the design: approval, questions and review
  feedback all land in ONE session that keeps its VM state.
- The injection story is real: an upstream issue comment told agents to
  install a third-party CLI. The session ignored it and flagged it in its
  triage report. Audit trail proves it.

DEMO (leave slides):
1. GitHub: the two issues. #13 is already done e2e, so walk its status
   comment (triage assessment → approval → PR → clean review).
2. On #14: add the `/agent implement` comment live.
3. Show the Devin session starting (org sessions view), the draft PR arriving.
4. Dashboard: pipeline board + activity feed, then /report for the numbers.
Then return for the last slide.
-->

---

# Why Devin for this system

- **Parallelism without seats** — ten bounded cloud VMs triaged the whole
  backlog concurrently; a desktop agent is one machine, one context, one seat
- **Resumability as a workflow primitive** — sessions pause on questions and
  resume on human replies with full VM state; the only thing that blocks
  progress is a pending human decision
- **An API an orchestrator can own** — sessions, tags, structured output,
  ACU budgets, review-by-commit: a deterministic control plane with a full
  audit trail
- **Safety by construction** — playbook forbidden actions × policy gates ×
  iteration caps × untrusted-input handling. It refused a real injection
  attempt during testing
- **Measured** — median 6 min to a triage decision, ~6 min from
  approval to draft PR, every number traceable to an event row

<!--
Beat 4 — WHY (~40s).
- The contrast to land: a desktop agent helps a person code faster; Devin's
  API surface lets you build a SYSTEM, orchestrated and budgeted and audited,
  that runs a backlog while the team sleeps.
- Numbers from the pre-run, not projections.
-->

---
layout: two-cols
layoutClass: gap-8 text-sm
---

# Next steps

**Discovery**

- We sit with your developer teams: where issues arrive (Jira,
  ServiceNow, GitHub), who approves, what "done" requires
- We map your infrastructure: repos, CI gates, identity, compliance
- Output: **playbooks, policy gates and environment blueprints in
  your conventions**

**Pilot**

- Shadow triage on a slice of your backlog, checked against your
  engineers' decisions
- Then approved draft PRs on one narrow task class; your engineers
  review and merge
- Success criteria agreed up front: cycle time, escalation rate,
  cost per remediation

::right::

<div class="mt-12"/>

**Adaptation**

- Swappable integration points: your tracker, your SCM, your identity
  provider; the events stream feeds your dashboards
- Policy gates encode your risk taxonomy; playbooks per team
- Webhook ingress, GitHub App identity, Postgres + queue and a
  multi-repo fleet as volume grows

**Measurement**

- The report is the shared artifact: throughput, cycle times, success
  rate, cost per remediation — on your backlog, in your numbers
- Scope decisions come from that data: wider task classes, looser
  policy gates

<!--
Beat 5 — WHEN (~35s), closing. Address the customer directly.
- Today's demo is the demonstrator; the engagement starts with discovery.
  We sit with your developer teams and learn your process — the system
  encodes your triage vocabulary, approval authority and definition of done.
- Pilot on a slice of your backlog with success criteria agreed up front;
  your engineers keep every merge decision.
- Every integration point is swappable — tracker, SCM, identity,
  dashboards; the state machine and policy layer are the stable core.
- Close: the report you saw runs on your backlog, and scope decisions
  come from that data.
-->

