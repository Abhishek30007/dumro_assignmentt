"""Append-only, hash-chained audit log.

    event_hash = SHA256(prev_hash + canonical_json({seq, ts, type, actor_id, run_id, body}))

`seq` is inside the hash, so swapping two rows' positions breaks the chain. `append()` must be called inside the
caller's `db.transaction()`, in the same transaction as the change it records.

Limit: someone with full database access can rewrite the whole chain or cut off its end. `verify_chain()` takes an
`expected_head` that a judge noted earlier to catch the second case.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from . import crypto

GENESIS_HASH = "0" * 64


def compute_hash(prev_hash: str, seq: int, ts: str, type_: str, actor_id: str | None, run_id: str | None,
                 body: dict[str, Any]) -> str:
    event = {"seq": seq, "ts": ts, "type": type_, "actor_id": actor_id, "run_id": run_id, "body": body}
    return crypto.sha256_hex(prev_hash.encode("ascii") + crypto.canonical_json(event))


def append(conn: sqlite3.Connection, type_: str, body: dict[str, Any], actor_id: str | None = None,
           run_id: str | None = None) -> dict[str, Any]:
    """Write one event chained to the current head. Returns the event as stored."""
    if not conn.in_transaction:
        raise RuntimeError("audit.append must run inside db.transaction()")
    last = conn.execute("SELECT seq, event_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
    seq = (last["seq"] + 1) if last else 1
    prev_hash = last["event_hash"] if last else GENESIS_HASH
    ts = crypto.utc_now().isoformat()
    event_hash = compute_hash(prev_hash, seq, ts, type_, actor_id, run_id, body)
    conn.execute(
        "INSERT INTO audit_events (seq, ts, type, actor_id, run_id, body_json, prev_hash, event_hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (seq, ts, type_, actor_id, run_id, crypto.canonical_json(body).decode("utf-8"), prev_hash, event_hash),
    )
    return {"seq": seq, "ts": ts, "type": type_, "actor_id": actor_id, "run_id": run_id, "body": body,
            "prev_hash": prev_hash, "event_hash": event_hash}


def row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    return {"seq": row["seq"], "ts": row["ts"], "type": row["type"], "actor_id": row["actor_id"],
            "run_id": row["run_id"], "body": json.loads(row["body_json"]), "prev_hash": row["prev_hash"],
            "event_hash": row["event_hash"]}


def list_events(conn: sqlite3.Connection, after_seq: int = 0, limit: int = 200,
                type_: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM audit_events WHERE seq > ?"
    args: list[Any] = [after_seq]
    if type_:
        sql += " AND type = ?"
        args.append(type_)
    sql += " ORDER BY seq LIMIT ?"
    args.append(limit)
    return [row_to_event(r) for r in conn.execute(sql, args)]


@dataclass(frozen=True)
class ChainReport:
    ok: bool
    checked: int
    head: str
    broken_at_seq: int | None = None
    reason: str | None = None


def verify_chain(events: list[dict[str, Any]], expected_head: str | None = None) -> ChainReport:
    """Pure check over events in seq order. Reports the first row where the chain breaks."""
    prev_hash, expected_seq = GENESIS_HASH, 1
    for ev in events:
        if ev["seq"] != expected_seq:
            return ChainReport(False, expected_seq - 1, prev_hash, ev["seq"],
                               f"sequence gap: expected {expected_seq}, found {ev['seq']}")
        if ev["prev_hash"] != prev_hash:
            return ChainReport(False, expected_seq - 1, prev_hash, ev["seq"], "prev_hash does not match previous row")
        recomputed = compute_hash(prev_hash, ev["seq"], ev["ts"], ev["type"], ev["actor_id"], ev["run_id"], ev["body"])
        if recomputed != ev["event_hash"]:
            return ChainReport(False, expected_seq - 1, prev_hash, ev["seq"], "row content does not match its hash")
        prev_hash, expected_seq = ev["event_hash"], expected_seq + 1
    checked = expected_seq - 1
    if expected_head is not None and expected_head != prev_hash and \
            expected_head not in {ev["event_hash"] for ev in events}:
        return ChainReport(False, checked, prev_hash, None, "the noted hash is not in the log, so the log was cut or rewritten")
    return ChainReport(True, checked, prev_hash)


def verify_db(conn: sqlite3.Connection, expected_head: str | None = None) -> ChainReport:
    rows = conn.execute("SELECT * FROM audit_events ORDER BY seq").fetchall()
    return verify_chain([row_to_event(r) for r in rows], expected_head)
