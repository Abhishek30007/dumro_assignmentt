"""SQLite connection, schema and transactions.

WAL mode lets readers run while one writer commits. Every write goes through `transaction()`, which takes the
write lock up front (BEGIN IMMEDIATE) so the audit hash chain can never fork under concurrent requests.
Tables for later sections (runs, reviews, receipts, ...) are added by those sections.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id        TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    owner_principal TEXT NOT NULL,
    public_key      TEXT NOT NULL UNIQUE,
    card_json       TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'paused', 'quarantined', 'terminated')),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_permissions (
    agent_id   TEXT NOT NULL REFERENCES agents(agent_id),
    permission TEXT NOT NULL,
    PRIMARY KEY (agent_id, permission)
);

CREATE TABLE IF NOT EXISTS nonces (
    sender_id  TEXT NOT NULL,
    nonce      TEXT NOT NULL,
    expires_at INTEGER NOT NULL,  -- unix seconds
    PRIMARY KEY (sender_id, nonce)
);

CREATE TABLE IF NOT EXISTS system_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq        INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    type       TEXT NOT NULL,
    actor_id   TEXT,
    run_id     TEXT,
    body_json  TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    event_hash TEXT NOT NULL
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    """Autocommit connection (isolation_level=None) so `transaction()` controls BEGIN/COMMIT explicitly."""
    conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def get_state(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM system_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
