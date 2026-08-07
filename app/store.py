"""
SQLite: workflows + events, transactions (DESIGN.md §3).

`workflows` is the canonical record; every transition updates the row and
appends to `events` in one transaction. `events` is append-only: audit log and
the source for observability queries.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.getenv("AGENT_DB", "/data/agent.db"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workflows (
                repo                TEXT NOT NULL,
                issue_number        INTEGER NOT NULL,
                state               TEXT NOT NULL,
                revision_hash       TEXT,
                triage_session_id   TEXT,
                impl_session_id     TEXT,
                triage_result       TEXT,              -- JSON, last validated triage output
                pr_number           INTEGER,
                pr_url              TEXT,
                pr_head_sha         TEXT,
                review_iteration    INTEGER NOT NULL DEFAULT 0,
                forwarded_findings  TEXT NOT NULL DEFAULT '[]',  -- JSON list of hashes
                pending_question    TEXT,
                status_comment_id   INTEGER,
                acu_spent           REAL,
                created_at          TEXT NOT NULL,
                updated_at          TEXT NOT NULL,
                PRIMARY KEY (repo, issue_number)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                ts            TEXT NOT NULL,
                source        TEXT NOT NULL,           -- webhook | reconcile | command | devin | replay
                delivery_id   TEXT UNIQUE,             -- X-GitHub-Delivery when applicable
                repo          TEXT,
                issue_number  INTEGER,
                kind          TEXT NOT NULL,
                from_state    TEXT,
                to_state      TEXT,
                detail        TEXT                     -- JSON
            )
        """)
        conn.commit()


def record_event(
    *,
    source: str,
    kind: str,
    repo: str | None = None,
    issue_number: int | None = None,
    delivery_id: str | None = None,
    from_state: str | None = None,
    to_state: str | None = None,
    detail: dict | None = None,
) -> bool:
    """Append an event. Returns False when delivery_id was already recorded
    (webhook redelivery / replay) — callers must treat that as 'skip'."""
    with get_db() as conn:
        cur = conn.execute(
            """INSERT OR IGNORE INTO events
               (ts, source, delivery_id, repo, issue_number, kind, from_state, to_state, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (_now(), source, delivery_id, repo, issue_number, kind,
             from_state, to_state, json.dumps(detail or {})),
        )
        conn.commit()
        return cur.rowcount == 1


def get_workflow(repo: str, issue_number: int) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM workflows WHERE repo=? AND issue_number=?",
            (repo, issue_number),
        ).fetchone()
        return dict(row) if row else None


def ensure_workflow(repo: str, issue_number: int, *, revision_hash: str | None = None) -> dict:
    """Create the workflow row in state 'new' if absent; return current row."""
    with get_db() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO workflows
               (repo, issue_number, state, revision_hash, created_at, updated_at)
               VALUES (?, ?, 'new', ?, ?, ?)""",
            (repo, issue_number, revision_hash, _now(), _now()),
        )
        conn.commit()
    return get_workflow(repo, issue_number)  # type: ignore[return-value]


def update_workflow(repo: str, issue_number: int, **fields) -> None:
    """Update non-state fields (session ids, PR linkage, counters…)."""
    if not fields:
        return
    assignments = ", ".join(f"{k}=?" for k in fields)
    with get_db() as conn:
        conn.execute(
            f"UPDATE workflows SET {assignments}, updated_at=? WHERE repo=? AND issue_number=?",
            (*fields.values(), _now(), repo, issue_number),
        )
        conn.commit()


def transition(
    repo: str,
    issue_number: int,
    from_states: set[str] | None,
    to_state: str,
    *,
    source: str = "controller",
    kind: str = "transition",
    updates: dict | None = None,
    detail: dict | None = None,
) -> dict | None:
    """Atomically move a workflow to to_state, refusing when the current state
    is not in from_states (None = any). Returns the updated row, or None when
    refused (a 'transition_refused' event is logged either way)."""
    updates = updates or {}
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM workflows WHERE repo=? AND issue_number=?",
            (repo, issue_number),
        ).fetchone()
        current = row["state"] if row else None
        if row is None or (from_states is not None and current not in from_states):
            conn.execute(
                """INSERT INTO events (ts, source, repo, issue_number, kind, from_state, to_state, detail)
                   VALUES (?, ?, ?, ?, 'transition_refused', ?, ?, ?)""",
                (_now(), source, repo, issue_number, current, to_state,
                 json.dumps({"expected": sorted(from_states or []), **(detail or {})})),
            )
            conn.commit()
            return None
        assignments = "".join(f", {k}=?" for k in updates)
        conn.execute(
            f"UPDATE workflows SET state=?, updated_at=?{assignments} WHERE repo=? AND issue_number=?",
            (to_state, _now(), *updates.values(), repo, issue_number),
        )
        conn.execute(
            """INSERT INTO events (ts, source, repo, issue_number, kind, from_state, to_state, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (_now(), source, repo, issue_number, kind, current, to_state, json.dumps(detail or {})),
        )
        conn.commit()
    return get_workflow(repo, issue_number)


def list_workflows(states: set[str] | None = None) -> list[dict]:
    with get_db() as conn:
        if states:
            marks = ",".join("?" for _ in states)
            rows = conn.execute(
                f"SELECT * FROM workflows WHERE state IN ({marks})", tuple(states)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM workflows").fetchall()
        return [dict(r) for r in rows]


def get_meta(key: str) -> str | None:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None


def set_meta(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()


def latest_event(kind: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM events WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)
        ).fetchone()
        return dict(row) if row else None


def list_events(limit: int = 100, since: str | None = None) -> list[dict]:
    with get_db() as conn:
        if since:
            rows = conn.execute(
                "SELECT * FROM events WHERE ts >= ? ORDER BY id DESC LIMIT ?", (since, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
