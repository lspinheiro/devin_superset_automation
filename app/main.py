"""
FastAPI app: /webhook, /simulate, /status, /report, dashboard (DESIGN.md §4, §9).

Three ingestion paths feed handler.handle_event: verified webhooks, the
reconciliation loop (started here as a background task), and /simulate replay.
Observability reads only the workflows and events tables.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

from app import handler, reconcile, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_background: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init_db()
    if os.getenv("DISABLE_RECONCILE") != "1":
        task = asyncio.create_task(reconcile.reconcile_loop())
        _background.add(task)
    yield
    for task in _background:
        task.cancel()


app = FastAPI(title="devin-superset-automation", lifespan=lifespan)


# ------------------------------------------------------------------ ingestion

def _verify_signature(raw_body: bytes, signature_header: str | None) -> None:
    """HMAC-SHA256 check per GitHub's webhook validation docs."""
    secret = os.getenv("WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "webhook ingestion disabled: WEBHOOK_SECRET not configured")
    if not signature_header or not signature_header.startswith("sha256="):
        raise HTTPException(401, "missing X-Hub-Signature-256")
    expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header):
        raise HTTPException(401, "signature mismatch")


def _spawn(coro) -> None:
    """Run an event through the handler in the background (202 semantics);
    errors are recorded by the handler's own error events."""
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


@app.post("/webhook", status_code=202)
async def webhook(request: Request):
    raw = await request.body()
    _verify_signature(raw, request.headers.get("X-Hub-Signature-256"))
    event_name = request.headers.get("X-GitHub-Event", "")
    delivery_id = request.headers.get("X-GitHub-Delivery")
    payload = json.loads(raw)
    if event_name == "ping":
        return {"result": "pong"}
    _spawn(handler.handle_event(event_name, payload, source="webhook", delivery_id=delivery_id))
    return {"result": "accepted", "event": event_name, "delivery": delivery_id}


@app.post("/simulate")
async def simulate(request: Request):
    """Replay path (IMPLEMENTATION.md Phase 3). Two forms:
    {"event": "...", "payload": {...}}          — replay a recorded payload
    {"issue": N, "action": "opened"}            — synthesise from the live issue
    Runs synchronously so the caller sees the outcome."""
    body = await request.json()
    if "payload" in body:
        event_name, payload = body.get("event", "issues"), body["payload"]
    elif "issue" in body:
        gh, _ = handler.clients()
        issue = gh.get_issue(int(body["issue"]))
        payload = {
            "action": body.get("action", "opened"),
            "issue": issue,
            "repository": {"full_name": gh.repo},
            "sender": {"login": body.get("sender", "simulate")},
        }
        if body.get("label"):
            payload["label"] = {"name": body["label"]}
        event_name = "issues"
    else:
        raise HTTPException(422, "provide either 'payload' or 'issue'")
    result = await handler.handle_event(
        event_name, payload, source="replay", delivery_id=body.get("delivery_id")
    )
    return result


# --------------------------------------------------------------- observability

@app.get("/status")
async def status():
    workflows = store.list_workflows()
    by_state: dict[str, int] = {}
    for wf in workflows:
        by_state[wf["state"]] = by_state.get(wf["state"], 0) + 1
    return {
        "status": "ok",
        "tracked_issues": len(workflows),
        "by_state": by_state,
        "recent_events": store.list_events(10),
    }


@app.get("/status/{issue_number}")
async def status_issue(issue_number: int):
    gh_repo = os.getenv("GH_REPO", "")
    workflow = store.get_workflow(gh_repo, issue_number)
    if workflow is None:
        raise HTTPException(404, f"no workflow for issue {issue_number}")
    return workflow


# Every state that waits on a person, with the action a human must take.
# Used by the "Awaiting human action" panel — approval and merge are human
# actions too, not only escalations.
_HUMAN_ACTIONS = {
    "awaiting_approval": "awaiting approval",
    "needs_information": "needs information",
    "waiting_for_human": "answer needed",
    "human_only": "human only",
    "ready_for_human_review": "review & merge PR",
    "blocked": "blocked",
    "failed": "failed",
}
_HUMAN_ACTION_URGENT = {"blocked", "failed", "waiting_for_human", "human_only"}


def _stage_durations(events: list[dict]) -> dict:
    """Median/max seconds per stage, reconstructed from transition events.
    Pairs: triage_started->triage_applied, implementation_started->first PR,
    workflow start->pr_merged."""
    from statistics import median

    first_ts: dict[tuple[int, str], str] = {}
    for event in sorted(events, key=lambda e: e["ts"]):
        if event.get("issue_number") is not None:
            first_ts.setdefault((event["issue_number"], event["kind"]), event["ts"])

    def seconds(issue: int, start_kind: str, end_kinds: tuple[str, ...]) -> float | None:
        start = first_ts.get((issue, start_kind))
        ends = [first_ts[(issue, k)] for k in end_kinds if (issue, k) in first_ts]
        if not start or not ends:
            return None
        delta = (datetime.fromisoformat(min(ends)) - datetime.fromisoformat(start)).total_seconds()
        return delta if delta >= 0 else None

    issues = {e["issue_number"] for e in events if e.get("issue_number") is not None}
    stages = {
        "triage_seconds": ("triage_started", ("triage_applied",)),
        "implementation_to_pr_seconds": ("implementation_started",
                                         ("pr_opened", "pr_synchronize", "impl_reported_pr")),
        "issue_to_merged_seconds": ("triage_started", ("pr_merged",)),
    }
    out = {}
    for name, (start_kind, end_kinds) in stages.items():
        samples = [s for i in issues if (s := seconds(i, start_kind, end_kinds)) is not None]
        out[name] = {"count": len(samples),
                     "median": round(median(samples)) if samples else None,
                     "max": round(max(samples)) if samples else None}
    return out


def _report_data(since_iso: str) -> dict:
    events = store.list_events(limit=10_000, since=since_iso)
    workflows = store.list_workflows()
    kinds: dict[str, int] = {}
    for event in events:
        if event["kind"] == "drift_scan_completed":  # legacy heartbeat rows
            continue
        kinds[event["kind"]] = kinds.get(event["kind"], 0) + 1
    by_state: dict[str, int] = {}
    for wf in workflows:
        by_state[wf["state"]] = by_state.get(wf["state"], 0) + 1
    merged = [w for w in workflows if w["state"] == "merged"]
    terminal = [w for w in workflows
                if w["state"] in ("merged", "closed", "cancelled", "blocked", "failed")]
    waiting = [{"issue": w["issue_number"], "state": w["state"],
                "action": _HUMAN_ACTIONS[w["state"]]}
               for w in workflows if w["state"] in _HUMAN_ACTIONS]
    return {
        "since": since_iso,
        "tracked_issues": len(workflows),
        "by_state": by_state,
        "triaged": kinds.get("triage_applied", 0),
        "auto_implemented": kinds.get("implementation_started", 0),
        "prs_merged": kinds.get("pr_merged", 0),
        "reviews_triggered": kinds.get("review_triggered", 0),
        "review_findings_forwarded": kinds.get("review_forwarded", 0),
        "escalations": kinds.get("review_cap_reached", 0) + kinds.get("impl_needs_human", 0)
        + kinds.get("impl_blocked", 0),
        "unauthorised_commands_refused": kinds.get("command_unauthorised", 0),
        "acu_spent_total": round(sum(w.get("acu_spent") or 0 for w in workflows), 2),
        "success_rate": round(len(merged) / len(terminal), 2) if terminal else None,
        "sessions_created": kinds.get("triage_started", 0) + kinds.get("implementation_started", 0),
        "acu_note": "per-session ACU metering is not exposed by the API on this plan; "
                    "see the Devin portal (Settings > Usage & Limits) for spend",
        "needs_human_now": waiting,
        "cycle_times": _stage_durations(events),
        "event_counts": kinds,
    }


def _fmt_secs(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value / 60:.1f}m" if value >= 60 else f"{value:.0f}s"


# Lifecycle order for the pipeline chart (subset of projection.STATE_STATUS_LABELS).
_STATE_ORDER = [
    "new", "triaging", "needs_information", "awaiting_approval",
    "ready_for_implementation", "implementing", "waiting_for_human",
    "pull_request_open", "reviewing", "changes_requested",
    "ready_for_human_review", "human_only", "blocked", "failed",
    "merged", "closed", "cancelled",
]


def _bar_rows(pairs: list[tuple[str, int | float, str]], unit_fmt) -> str:
    """Horizontal single-series bars: ≤20px thick, 4px rounded data-end (square
    at baseline), value labelled at the tip in ink — never on the mark."""
    if not pairs:
        return '<p class="empty">no data in window</p>'
    peak = max(v for _, v, _ in pairs) or 1
    rows = []
    for label, value, note in pairs:
        width = max(1.5, value / peak * 100)
        note_html = f'<span class="note">{html.escape(note)}</span>' if note else ""
        rows.append(
            f'<div class="brow" title="{html.escape(label)}: {unit_fmt(value)}">'
            f'<span class="blabel">{html.escape(label)}</span>'
            f'<span class="btrack"><span class="bar" style="width:{width:.1f}%"></span>'
            f'<span class="bval">{unit_fmt(value)}</span>{note_html}</span></div>'
        )
    return "".join(rows)


_BASE_CSS = """
:root {
  color-scheme: light;
  --plane:#f9f9f7; --surface:#fcfcfb; --ink:#0b0b0b; --ink-2:#52514e;
  --muted:#898781; --grid:#e1e0d9; --border:rgba(11,11,11,.10);
  --series:#2a78d6; --warn:#ec835a; --good:#0ca30c;
}
@media (prefers-color-scheme: dark) { :root {
  color-scheme: dark;
  --plane:#0d0d0d; --surface:#1a1a19; --ink:#ffffff; --ink-2:#c3c2b7;
  --muted:#898781; --grid:#2c2c2a; --border:rgba(255,255,255,.10);
  --series:#3987e5; --warn:#ec835a; --good:#0ca30c;
} }
* { box-sizing:border-box; margin:0 }
body { font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:var(--plane);
       color:var(--ink); padding:24px; max-width:1160px; margin:0 auto }
header { display:flex; align-items:baseline; gap:16px; flex-wrap:wrap; margin-bottom:6px }
h1 { font-size:1.15rem; font-weight:650 }
a { color:var(--ink-2) }
.sub { color:var(--muted); font-size:.8rem }
.sub a { color:var(--ink-2); text-decoration:none; margin-right:8px }
.sub a.on { color:var(--ink); font-weight:650 }
.kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:10px; margin:16px 0 }
.tile { background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:12px 14px }
.tlabel { color:var(--ink-2); font-size:.75rem; margin-bottom:4px }
.tvalue { font-size:1.6rem; font-weight:600 }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:12px }
@media (max-width:760px) { .grid { grid-template-columns:1fr } }
.card { background:var(--surface); border:1px solid var(--border); border-radius:10px;
        padding:14px 16px; margin-bottom:12px }
.card h2 { font-size:.8rem; font-weight:650; color:var(--ink-2); margin-bottom:10px }
.brow { display:flex; align-items:center; gap:10px; padding:3px 0 }
.blabel { flex:0 0 150px; color:var(--ink-2); font-size:.78rem; text-align:right;
          white-space:nowrap; overflow:hidden; text-overflow:ellipsis }
.btrack { flex:1; display:flex; align-items:center; gap:8px;
          border-left:1px solid var(--grid); padding-left:2px; min-height:20px }
.bar { height:16px; background:var(--series); border-radius:0 4px 4px 0 }
.bval { font-size:.78rem; font-weight:600; font-variant-numeric:tabular-nums }
.note { font-size:.72rem; color:var(--muted) }
.chip { display:inline-block; background:var(--surface); border:1px solid var(--warn);
        color:var(--ink); border-radius:999px; padding:4px 12px; margin:0 6px 6px 0;
        font-size:.78rem; text-decoration:none }
.empty { color:var(--muted); font-size:.8rem }
footer { color:var(--muted); font-size:.72rem; margin-top:10px }
/* pipeline board */
.board { display:grid; grid-template-columns:repeat(5,1fr); gap:10px; margin-bottom:12px }
@media (max-width:900px) { .board { grid-template-columns:repeat(2,1fr) } }
.col { background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:10px }
.col h3 { font-size:.75rem; font-weight:650; color:var(--ink-2); margin-bottom:8px }
.col h3 .count { color:var(--muted); font-weight:500 }
.icard { background:var(--plane); border:1px solid var(--border); border-radius:8px;
         padding:8px 10px; margin-bottom:8px; font-size:.82rem }
.icard a { text-decoration:none; font-weight:650; color:var(--ink) }
.icard .istate { display:block; color:var(--muted); font-size:.72rem; margin-top:2px }
.icard .ilinks { margin-top:4px; font-size:.74rem }
.icard .ilinks a { color:var(--series); font-weight:500; margin-right:8px }
.feed { list-style:none; font-size:.8rem }
.feed li { padding:3px 0; border-bottom:1px solid var(--grid) }
.feed .ts { color:var(--muted); font-variant-numeric:tabular-nums; margin-right:8px }
.feed .src { color:var(--muted); font-size:.72rem; margin-right:8px }
.feed .kind { font-weight:600 }
.feed .kind.good { color:var(--good) }
.feed .kind.warn { color:var(--warn) }
"""


def _render_report_html(data: dict, since_hours: int) -> str:
    tiles = [
        ("Tracked issues", data["tracked_issues"]),
        ("Triaged", data["triaged"]),
        ("Implementations", data["auto_implemented"]),
        ("PRs merged", data["prs_merged"]),
        ("Success rate", "-" if data["success_rate"] is None else f"{data['success_rate'] * 100:.0f}%"),
        ("Escalations", data["escalations"]),
        ("Devin sessions", data["sessions_created"]),
    ]
    tile_html = "".join(
        f'<div class="tile"><div class="tlabel">{label}</div><div class="tvalue">{value}</div></div>'
        for label, value in tiles
    )

    states = [(s.replace("_", " "), n, "") for s in _STATE_ORDER
              if (n := data["by_state"].get(s, 0)) > 0]
    state_bars = _bar_rows(states, lambda v: str(v))

    cycles = [(name.replace("_seconds", "").replace("_", " "), v["median"],
               f"max {_fmt_secs(v['max'])}")
              for name, v in data["cycle_times"].items() if v["median"] is not None]
    cycle_bars = _bar_rows(cycles, _fmt_secs)

    top_events = sorted(data["event_counts"].items(), key=lambda kv: -kv[1])[:10]
    event_bars = _bar_rows([(k, v, "") for k, v in top_events], lambda v: str(v))

    repo = os.getenv("GH_REPO", "")

    def chip(item: dict) -> str:
        urgent = item["state"] in _HUMAN_ACTION_URGENT
        icon = "&#9888;&#65039; " if urgent else ""
        style = "" if urgent else ' style="border-color:var(--grid)"'
        return (f'<a class="chip"{style} href="https://github.com/{repo}/issues/{item["issue"]}">'
                f'{icon}#{item["issue"]} — {html.escape(item["action"])}</a>')

    chips = "".join(chip(i) for i in data["needs_human_now"]) \
        or '<span class="empty">none — nothing waiting on a person</span>'

    windows = " ".join(
        f'<a class="{"on" if h == since_hours else ""}" href="/report?since_hours={h}">{label}</a>'
        for h, label in [(24, "24h"), (168, "7d"), (720, "30d")]
    )
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Agent workflow report</title>
<meta http-equiv="refresh" content="30">
<style>{_BASE_CSS}</style></head><body>
<header><h1>Agent workflow report</h1>
<span class="sub">window: {windows}</span>
<span class="sub"><a href="/">live pipeline</a>
<a href="/report?format=md&since_hours={since_hours}">md</a>
<a href="/report?format=json&since_hours={since_hours}">json</a></span></header>
<div class="sub">since {html.escape(data["since"])} &middot; {os.getenv("GH_REPO", "")}</div>
<div class="kpis">{tile_html}</div>
<div class="grid">
  <div class="card"><h2>Pipeline by lifecycle state</h2>{state_bars}</div>
  <div class="card"><h2>Cycle times (median, with max)</h2>{cycle_bars}</div>
</div>
<div class="card"><h2>Awaiting human action</h2>{chips}</div>
<div class="card"><h2>Activity by event kind</h2>{event_bars}</div>
<footer>Every number derives from the append-only events table &middot; refreshes every 30s
&middot; unauthorised commands refused: {data["unauthorised_commands_refused"]}</footer>
</body></html>"""


@app.get("/report")
async def report(request: Request, since_hours: int = 168, format: str | None = None):
    since = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).isoformat(timespec="seconds")
    data = _report_data(since)
    if format is None:  # content negotiation: browsers get the dashboard, scripts get JSON
        format = "html" if "text/html" in request.headers.get("accept", "") else "json"
    if format == "html":
        return HTMLResponse(_render_report_html(data, since_hours))
    if format != "md":
        return JSONResponse(data)
    lines = [
        "# Agent workflow report",
        f"Window: last {since_hours}h (since {data['since']})",
        "",
        f"- Tracked issues: {data['tracked_issues']}",
        f"- Triaged: {data['triaged']}",
        f"- Implementations started: {data['auto_implemented']}",
        f"- Reviews triggered: {data['reviews_triggered']} "
        f"(findings forwarded: {data['review_findings_forwarded']})",
        f"- PRs merged: {data['prs_merged']} (success rate: {data['success_rate']})",
        f"- Escalations to humans: {data['escalations']}",
        f"- Devin sessions created: {data['sessions_created']} ({data['acu_note']})",
        "- Awaiting human action now: "
        + (", ".join(f"#{i['issue']} ({i['action']})" for i in data["needs_human_now"]) or "none"),
        "",
        "| Stage | Samples | Median | Max |", "|---|---|---|---|",
        *[
            f"| {name.replace('_seconds', '').replace('_', ' ')} | {v['count']} | "
            f"{_fmt_secs(v['median'])} | {_fmt_secs(v['max'])} |"
            for name, v in data["cycle_times"].items()
        ],
        "",
        "| State | Issues |", "|---|---|",
        *[f"| {s} | {n} |" for s, n in sorted(data["by_state"].items())],
    ]
    return PlainTextResponse("\n".join(lines), media_type="text/markdown")


_PIPELINE_COLUMNS = [
    ("Triaging", {"new", "triaging"}),
    ("Needs human", {"needs_information", "awaiting_approval", "waiting_for_human", "human_only"}),
    ("Implementing", {"ready_for_implementation", "implementing", "changes_requested"}),
    ("Reviewing", {"pull_request_open", "reviewing"}),
    ("Done / terminal", {"ready_for_human_review", "merged", "closed", "cancelled", "blocked", "failed"}),
]


_GOOD_KINDS = {"pr_merged", "review_clean", "triage_applied", "implementation_started"}
_WARN_KINDS = {"review_cap_reached", "impl_blocked", "impl_needs_human", "handler_error",
               "reconcile_error", "projection_error", "command_unauthorised", "triage_error"}


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    workflows = store.list_workflows()
    events = [e for e in store.list_events(60) if e["kind"] != "drift_scan_completed"][:20]
    repo = os.getenv("GH_REPO", "")
    since = (datetime.now(timezone.utc) - timedelta(hours=168)).isoformat(timespec="seconds")
    data = _report_data(since)

    tiles = [
        ("Tracked issues", data["tracked_issues"]),
        ("Triaged", data["triaged"]),
        ("Implementations", data["auto_implemented"]),
        ("PRs merged", data["prs_merged"]),
        ("Escalations", data["escalations"]),
        ("Median triage", _fmt_secs(data["cycle_times"]["triage_seconds"]["median"])),
        ("Median to PR", _fmt_secs(data["cycle_times"]["implementation_to_pr_seconds"]["median"])),
    ]
    tile_html = "".join(
        f'<div class="tile"><div class="tlabel">{label}</div><div class="tvalue">{value}</div></div>'
        for label, value in tiles
    )

    def card(wf: dict) -> str:
        n = wf["issue_number"]
        links = [f'<a href="https://github.com/{repo}/issues/{n}">issue</a>']
        if wf.get("pr_url"):
            links.append(f'<a href="{html.escape(wf["pr_url"])}">PR</a>')
        sid = wf.get("impl_session_id") or wf.get("triage_session_id")
        if sid:
            links.append(f'<a href="https://app.devin.ai/sessions/{sid}">session</a>')
        return (f'<div class="icard"><a href="https://github.com/{repo}/issues/{n}">#{n}</a>'
                f'<span class="istate">{html.escape(wf["state"].replace("_", " "))}</span>'
                f'<span class="ilinks">{" ".join(links)}</span></div>')

    columns = "".join(
        f'<div class="col"><h3>{title} <span class="count">'
        f'{sum(1 for w in workflows if w["state"] in states)}</span></h3>'
        + "".join(card(w) for w in workflows if w["state"] in states) + "</div>"
        for title, states in _PIPELINE_COLUMNS
    )

    def feed_row(e: dict) -> str:
        cls = "good" if e["kind"] in _GOOD_KINDS else "warn" if e["kind"] in _WARN_KINDS else ""
        issue = f'#{e["issue_number"]}' if e.get("issue_number") else "—"
        return (f'<li><span class="ts">{html.escape(e["ts"][11:19])}</span>'
                f'<span class="src">{html.escape(e["source"])}</span>'
                f'{issue} <span class="kind {cls}">{html.escape(e["kind"])}</span></li>')

    feed = "".join(feed_row(e) for e in events) or '<li class="empty">no activity yet</li>'

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Agent pipeline — {html.escape(repo)}</title>
<meta http-equiv="refresh" content="10">
<style>{_BASE_CSS}</style></head><body>
<header><h1>Agent pipeline</h1>
<span class="sub">{html.escape(repo)}</span>
<span class="sub"><a href="/report">report</a>
<a href="/report?format=md">md</a> <a href="/status">status</a></span></header>
<div class="kpis">{tile_html}</div>
<div class="board">{columns}</div>
<div class="card"><h2>Activity</h2><ul class="feed">{feed}</ul></div>
<footer>Live view &middot; refreshes every 10s &middot; every event is an append-only row
in the controller's audit log</footer>
</body></html>"""


@app.get("/healthz")
async def healthz():
    return Response(status_code=200)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
