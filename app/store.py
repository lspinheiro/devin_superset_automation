"""
SQLite: workflows + events, transactions
"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path("/data/agent.db")


@contextmanager
def get_db():
    """Get database connection with WAL mode"""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    """Initialize workflows and events tables"""
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workflows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo TEXT NOT NULL,
                issue_number INTEGER NOT NULL,
                state TEXT NOT NULL,
                revision_hash TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(repo, issue_number)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                delivery_id TEXT NOT NULL UNIQUE,
                repo TEXT NOT NULL,
                issue_number INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def transition(repo, issue, from_states, to_state, mutate_fn):
    """Run row-update + event-append in one transaction"""
    pass


def record_event(delivery_id, repo, issue_number, event_type, payload):
    """Record event with delivery_id unique-constraint dedup"""
    pass
