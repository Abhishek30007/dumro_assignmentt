"""Discovery as a service: builds the request from the database, ranks with discovery.py, records everything.

Shared by `POST /discover` (agents over HTTP) and the pipeline (in-process agents signing the same envelopes),
so both go through exactly the same checks and leave the same DISCOVERY audit events.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import asdict
from typing import Any

from . import audit, crypto, discovery, governance, registry, trust
from .config import Params

INTAKE = "intake"  # the platform's intake service; it finds the researcher for step 0
FAILED_STATUSES = ("rejected", "timeout", "crashed", "discarded")
# Work thrown away by the kill switch is not the agent's failure, so the same agent may take the step up again.
OWN_FAULT = "COALESCE(a.error, '') != ?"


def _batch_incumbent(conn: sqlite3.Connection, batch_id: str, skill: str) -> str | None:
    """The newcomer that took the probation slot in this batch's latest completed run and earned a success there."""
    row = conn.execute(
        "SELECT d.selected_id FROM discoveries d JOIN runs r ON r.run_id = d.run_id "
        "JOIN skill_evidence e ON e.run_id = d.run_id AND e.agent_id = d.selected_id "
        "WHERE r.batch_id = ? AND d.mode = 'probation' AND e.skill = ? AND e.kind = 'success' "
        "ORDER BY d.id DESC LIMIT 1", (batch_id, skill)).fetchone()
    return row["selected_id"] if row else None


def discover(conn: sqlite3.Connection, requester: str, payload: dict[str, Any], params: Params) -> tuple[int, dict]:
    """Run inside db.transaction(). `requester` is an authenticated agent_id, or INTAKE for the platform."""
    capability, run_id, step_index = payload.get("capability"), payload.get("run_id"), payload.get("step_index")
    if capability not in registry.CAPABILITIES:
        return 422, {"reason": f"capability must be one of {sorted(registry.CAPABILITIES)}"}
    if step_index is not None and (not isinstance(step_index, int) or isinstance(step_index, bool)):
        return 422, {"reason": "step_index must be an integer"}
    participants = {requester} - {INTAKE}
    failed: set[str] = set()
    slot_open, incumbent = False, None
    if run_id is not None:
        run = conn.execute("SELECT stakes, probation_skill, batch_id FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            return 404, {"reason": "unknown run_id"}
        key = f"{run_id}:{step_index}" if step_index is not None else None
        # Agents doing (or done with) other steps of this run. Superseded/discarded work does not count.
        participants |= {r[0] for r in conn.execute(
            "SELECT agent_id FROM attempts WHERE run_id = ? AND (? IS NULL OR idempotency_key IS NOT ?) "
            "AND status NOT IN ('superseded', 'discarded')", (run_id, key, key))}
        if key:
            failed = {r[0] for r in conn.execute(
                f"SELECT agent_id FROM attempts a WHERE idempotency_key = ? AND {OWN_FAULT} AND status IN "
                f"({','.join('?' * len(FAILED_STATUSES))})", (key, governance.KILL_REASON, *FAILED_STATUSES))}
        # One newcomer step per probation run, in its probation skill. The slot is used once the chosen newcomer has
        # attempted work, not when someone merely asks: otherwise any agent could burn it by calling /discover.
        slot_open = (run["stakes"] == "probation" and capability == (run["probation_skill"] or "author")
                     and conn.execute("SELECT 1 FROM discoveries d JOIN attempts a ON a.run_id = d.run_id "
                                      f"AND a.agent_id = d.selected_id WHERE d.run_id = ? AND d.mode = 'probation' "
                                      f"AND {OWN_FAULT}", (run_id, governance.KILL_REASON)).fetchone() is None)
        if slot_open and run["batch_id"]:
            incumbent = _batch_incumbent(conn, run["batch_id"], capability)
    owners = tuple(sorted({r[0] for r in conn.execute(
        f"SELECT owner_principal FROM agents WHERE agent_id IN ({','.join('?' * len(participants))})",
        sorted(participants))})) if participants else ()
    t0 = time.perf_counter()
    now_s = time.time()
    cands = trust.candidates(conn, capability, params, now_s)
    req = discovery.Request(capability, requester, run_participants=tuple(sorted(participants)),
                            participant_owners=owners, failed_this_step=tuple(sorted(failed)),
                            probation_slot_open=slot_open, probation_incumbent=incumbent)
    rationale = discovery.rank(cands, req, params.trust_threshold, params.probation_max_successes)
    latency_ms = (time.perf_counter() - t0) * 1000
    inputs = {"request": asdict(req), "candidates": [asdict(c) for c in cands], "params": asdict(params),
              "as_of": {"now_s": now_s, **{f"{name}_id": conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}")
                                           .fetchone()[0]
                                           for name, table in (("evidence", "skill_evidence"), ("review", "reviews"))}}}
    cur = conn.execute(
        "INSERT INTO discoveries (run_id, step_index, requester_id, capability, mode, selected_id, inputs_json, "
        "rationale_json, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, step_index, requester, capability, rationale["mode"], rationale["selected"],
         crypto.canonical_json(inputs).decode(), crypto.canonical_json(rationale).decode(), latency_ms,
         crypto.utc_now().isoformat()))
    audit.append(conn, "DISCOVERY", {
        "discovery_id": cur.lastrowid, "requester": requester, "capability": capability, "step_index": step_index,
        "mode": rationale["mode"], "selected": rationale["selected"],
        "excluded": {c["agent_id"]: c["reasons"] for c in rationale["candidates"] if c["reasons"]}},
        actor_id=None if requester == INTAKE else requester, run_id=run_id)
    return 200, {"discovery_id": cur.lastrowid, "latency_ms": round(latency_ms, 3), **rationale}
