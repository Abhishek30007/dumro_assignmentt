"""Database side of reputation: evidence, attempts and circuit breakers, and the snapshots fed to the pure modules.

All writes run inside the caller's db.transaction() and are audited. The maths lives in reputation.py and
discovery.py; this module only reads rows into plain data and writes results back.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime
from typing import Any

from . import audit, db, discovery, reputation
from .config import Params

# superseded: redone because an earlier step was rejected (not this agent's fault).
# discarded: thrown away because a stop arrived mid-step (not this agent's fault). Neither counts towards R.
ATTEMPT_STATUSES = frozenset({"accepted", "rejected", "timeout", "crashed", "superseded", "discarded"})
COUNTED_STATUSES = ("accepted", "rejected", "timeout", "crashed")
BREAKER_FAILURES = frozenset({"timeout", "crashed"})  # bad work is penalised, not retried; it does not trip the breaker


def _capabilities(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    row = conn.execute("SELECT card_json FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None:
        raise KeyError(agent_id)
    return list(json.loads(row["card_json"])["capabilities"])


# ---------- Evidence and skill trust ----------

def evidence_for(conn: sqlite3.Connection, agent_id: str, skill: str, now_s: float) -> list[reputation.Evidence]:
    rows = conn.execute("SELECT kind, weight, created_ts FROM skill_evidence WHERE agent_id = ? AND skill = ?",
                        (agent_id, skill))
    return [reputation.Evidence(r["kind"], r["weight"], (now_s - r["created_ts"]) / 86400) for r in rows]


def skill_trust(conn: sqlite3.Connection, agent_id: str, skill: str, params: Params, now_s: float) -> float:
    return reputation.skill_trust(evidence_for(conn, agent_id, skill, now_s), params.success_half_life_days)


def verified_successes(conn: sqlite3.Connection, agent_id: str, skill: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM skill_evidence WHERE agent_id = ? AND skill = ? AND kind = 'success'",
                        (agent_id, skill)).fetchone()[0]


def add_evidence(conn: sqlite3.Connection, agent_id: str, skill: str, kind: str, weight: float, reason: str,
                 params: Params, run_id: str | None = None, actor_id: str | None = None) -> dict[str, Any]:
    """Append one evidence row and audit the before/after T. Returns the audit event."""
    now_s = time.time()
    before = skill_trust(conn, agent_id, skill, params, now_s)
    cur = conn.execute(
        "INSERT INTO skill_evidence (agent_id, skill, kind, weight, run_id, reason, created_ts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)", (agent_id, skill, kind, weight, run_id, reason, now_s))
    after = skill_trust(conn, agent_id, skill, params, now_s)
    return audit.append(conn, "EVIDENCE_ADDED",
                        {"evidence_id": cur.lastrowid, "agent_id": agent_id, "skill": skill, "kind": kind,
                         "weight": weight, "reason": reason, "T_before": round(before, 6), "T_after": round(after, 6)},
                        actor_id=actor_id, run_id=run_id)


def penalise_all_skills(conn: sqlite3.Connection, agent_id: str, reason: str, params: Params,
                        run_id: str | None = None) -> list[dict[str, Any]]:
    """One penalty in every skill the agent claims. Used when a signature proves misconduct, not a single skill."""
    return [add_evidence(conn, agent_id, skill, "penalty", params.bad_work_penalty, reason, params, run_id)
            for skill in _capabilities(conn, agent_id)]


def operator_adjust(conn: sqlite3.Connection, agent_id: str, skill: str, weight: float, reason: str,
                    params: Params) -> dict[str, Any]:
    """Operator files an adverse finding. Only penalties: reputation is earned, never typed in."""
    if skill not in _capabilities(conn, agent_id):
        raise ValueError(f"agent has no {skill} capability")
    ev = add_evidence(conn, agent_id, skill, "penalty", weight, f"operator: {reason}", params)
    return {"agent_id": agent_id, "skill": skill, "weight": weight, "T_before": ev["body"]["T_before"],
            "T_after": ev["body"]["T_after"], "audit_seq": ev["seq"]}


# ---------- Attempts and circuit breaker ----------

def record_attempt(conn: sqlite3.Connection, agent_id: str, status: str, params: Params,
                   latency_ms: float | None = None, run_id: str | None = None, idempotency_key: str | None = None,
                   error: str | None = None, output: Any = None, now_s: float | None = None) -> dict[str, Any]:
    """Store one attempt and update the agent's breaker. Returns {attempt_id, breaker_open}."""
    if status not in ATTEMPT_STATUSES:
        raise ValueError(f"unknown attempt status {status!r}")
    now_s = time.time() if now_s is None else now_s
    attempt_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO attempts (attempt_id, run_id, idempotency_key, agent_id, status, output_json, latency_ms, "
        "error, created_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (attempt_id, run_id, idempotency_key, agent_id, status,
         json.dumps(output) if output is not None else None, latency_ms, error, now_s))
    row = conn.execute("SELECT consecutive_failures, open_until FROM circuit_breakers WHERE agent_id = ?",
                       (agent_id,)).fetchone()
    was_open = reputation.breaker_open(row["open_until"] if row else None, now_s)
    if status in BREAKER_FAILURES or status == "accepted":
        failures, open_until = reputation.breaker_after(row["consecutive_failures"] if row else 0,
                                                        status == "accepted", now_s, params.breaker_failures,
                                                        params.breaker_cooldown_s)
        conn.execute("INSERT INTO circuit_breakers (agent_id, consecutive_failures, open_until) VALUES (?, ?, ?) "
                     "ON CONFLICT(agent_id) DO UPDATE SET consecutive_failures = excluded.consecutive_failures, "
                     "open_until = excluded.open_until", (agent_id, failures, open_until))
        if open_until is not None and not was_open:
            audit.append(conn, "BREAKER_OPENED", {"agent_id": agent_id, "consecutive_failures": failures,
                                                  "open_until": open_until}, run_id=run_id)
    return {"attempt_id": attempt_id, "breaker_open": breaker_is_open(conn, agent_id, now_s)}


def breaker_is_open(conn: sqlite3.Connection, agent_id: str, now_s: float) -> bool:
    row = conn.execute("SELECT open_until FROM circuit_breakers WHERE agent_id = ?", (agent_id,)).fetchone()
    return reputation.breaker_open(row["open_until"] if row else None, now_s)


def _availability_and_latency(conn: sqlite3.Connection, agent_id: str) -> tuple[float, float]:
    rows = conn.execute("SELECT status, latency_ms FROM attempts WHERE agent_id = ? AND status IN (?, ?, ?, ?) "
                        "ORDER BY created_ts DESC LIMIT ?", (agent_id, *COUNTED_STATUSES, reputation.WINDOW)).fetchall()
    rows = rows[::-1]
    outcomes = [r["status"] == "accepted" for r in rows]
    latencies = [r["latency_ms"] for r in rows if r["status"] == "accepted" and r["latency_ms"] is not None]
    return reputation.availability(outcomes), reputation.latency_score(latencies)


# ---------- Network trust ----------

POSITIVE_RATING = 4


def anchors(conn: sqlite3.Connection) -> set[str]:
    """The pre-trusted anchor, pinned by agent_id at seeding. Never by name: names are not unique."""
    anchor = db.get_state(conn, "anchor_id")
    return {anchor} if anchor else set()


def network_trust(conn: sqlite3.Connection, params: Params, include_unreceipted: bool = False) -> dict[str, float]:
    """E for every agent from accepted positive reviews. `include_unreceipted=True` is the what-if with receipts off:
    rejected (unreceipted) reviews count too. It never feeds discovery."""
    statuses = ("accepted", "rejected") if include_unreceipted else ("accepted",)
    edges: dict[tuple[str, str], float] = {}
    q = f"SELECT reviewer_id, subject_id FROM reviews WHERE rating >= ? AND status IN ({','.join('?' * len(statuses))})"
    for r in conn.execute(q, (POSITIVE_RATING, *statuses)):
        key = (r["reviewer_id"], r["subject_id"])
        edges[key] = edges.get(key, 0.0) + 1.0
    nodes = [r["agent_id"] for r in conn.execute("SELECT agent_id FROM agents ORDER BY agent_id")]
    return reputation.eigentrust(nodes, edges, anchors(conn), params.eigentrust_anchor)


# ---------- Snapshots ----------

def candidates(conn: sqlite3.Connection, capability: str, params: Params, now_s: float) -> list[discovery.Candidate]:
    """Every registered agent as a discovery candidate. Filtering happens in discovery.py so reasons are recorded."""
    E = network_trust(conn, params)
    out = []
    for row in conn.execute("SELECT agent_id, name, owner_principal, status, card_json, created_at FROM agents "
                            "ORDER BY agent_id"):
        aid = row["agent_id"]
        perms = tuple(r["permission"] for r in conn.execute(
            "SELECT permission FROM agent_permissions WHERE agent_id = ? ORDER BY permission", (aid,)))
        R, S = _availability_and_latency(conn, aid)
        out.append(discovery.Candidate(
            agent_id=aid, name=row["name"], owner=row["owner_principal"],
            capabilities=tuple(json.loads(row["card_json"])["capabilities"]), permissions=perms,
            status=row["status"], breaker_open=breaker_is_open(conn, aid, now_s),
            T=round(skill_trust(conn, aid, capability, params, now_s), 6), E=round(E.get(aid, 0.0), 6),
            R=round(R, 6), S=round(S, 6), verified_successes=verified_successes(conn, aid, capability),
            created_ts=created_ts(row["created_at"])))
    return out


def snapshot(conn: sqlite3.Connection, params: Params) -> list[dict[str, Any]]:
    """Per-agent reputation for GET /reputation and operator responses."""
    now_s = time.time()
    E, E_off = network_trust(conn, params), network_trust(conn, params, include_unreceipted=True)
    out = []
    for row in conn.execute("SELECT agent_id, name, status, card_json FROM agents ORDER BY created_at, agent_id"):
        aid = row["agent_id"]
        R, S = _availability_and_latency(conn, aid)
        skills = {}
        for skill in json.loads(row["card_json"])["capabilities"]:
            counts = dict(conn.execute("SELECT kind, COUNT(*) FROM skill_evidence WHERE agent_id = ? AND skill = ? "
                                       "GROUP BY kind", (aid, skill)).fetchall())
            skills[skill] = {"T": round(skill_trust(conn, aid, skill, params, now_s), 6),
                             "successes": counts.get("success", 0), "penalties": counts.get("penalty", 0)}
        out.append({"agent_id": aid, "name": row["name"], "status": row["status"], "skills": skills,
                    "E": round(E[aid], 6), "E_if_receipts_off": round(E_off[aid], 6), "R": round(R, 6),
                    "S": round(S, 6), "breaker_open": breaker_is_open(conn, aid, now_s)})
    return out


def created_ts(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()
