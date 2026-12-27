"""Task receipts, peer reviews and the clique scan (docs/HLD.md section 5.3).

Layer 1, receipts: a review counts only with an unused, server-signed receipt naming that exact
    (run_id, reviewer_id, subject_id) for a completed run. Redeeming it is a single conditional UPDATE, so two
    concurrent reviews cannot both use it.
Layer 2, EigenTrust: in reputation.py.
Layer 3, clique detector: reputation.detect_cliques over the review attempts that had no valid receipt. Members are
    quarantined and penalised; praised outsiders only if the framing check proves they took part.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import audit, crypto, reputation, trust
from .config import Params

RECEIPT_FIELDS = ("receipt_id", "run_id", "reviewer_id", "subject_id", "issued_at")


def issue_receipts(conn: sqlite3.Connection, server_key: Ed25519PrivateKey, run_id: str,
                   participants: list[str]) -> list[dict[str, Any]]:
    """One receipt per ordered pair of distinct participants of a completed run. Run inside db.transaction().

    Called by the pipeline (Section 3) after the platform re-check passes.
    """
    run = conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if run is None or run["status"] != "completed":
        raise ValueError("receipts are issued only for completed runs")
    issued = []
    for reviewer in participants:
        for subject in participants:
            if reviewer == subject:
                continue
            body = {"receipt_id": uuid.uuid4().hex, "run_id": run_id, "reviewer_id": reviewer,
                    "subject_id": subject, "issued_at": crypto.utc_now().isoformat()}
            receipt = {**body, "server_signature": crypto.sign(server_key, body)}
            conn.execute("INSERT INTO receipts (receipt_id, run_id, reviewer_id, subject_id, issued_at, "
                         "server_signature) VALUES (?, ?, ?, ?, ?, ?)",
                         (*[body[k] for k in RECEIPT_FIELDS], receipt["server_signature"]))
            issued.append(receipt)
    audit.append(conn, "RECEIPTS_ISSUED", {"count": len(issued), "participants": participants}, run_id=run_id)
    return issued


def _receipt_problem(conn: sqlite3.Connection, server_pub: str, receipt: Any, reviewer_id: str,
                     subject_id: str) -> str | None:
    if not isinstance(receipt, dict):
        return "no receipt"
    if set(receipt) != {*RECEIPT_FIELDS, "server_signature"}:
        return "malformed receipt"
    if not crypto.verify(server_pub, {k: receipt[k] for k in RECEIPT_FIELDS}, str(receipt["server_signature"])):
        return "receipt signature invalid"
    row = conn.execute("SELECT * FROM receipts WHERE receipt_id = ?", (receipt["receipt_id"],)).fetchone()
    if row is None or any(row[k] != receipt[k] for k in RECEIPT_FIELDS):
        return "receipt not issued by this server"
    if row["reviewer_id"] != reviewer_id:
        return "receipt names a different reviewer"
    if row["subject_id"] != subject_id:
        return "receipt names a different subject"
    if row["used_at"] is not None:
        return "receipt already used"
    run = conn.execute("SELECT status FROM runs WHERE run_id = ?", (row["run_id"],)).fetchone()
    if run is None or run["status"] != "completed":
        return "run not completed"
    return None


def submit_review(conn: sqlite3.Connection, server_pub: str, reviewer_id: str, payload: dict[str, Any],
                  params: Params) -> tuple[int, dict[str, Any]]:
    """Run inside db.transaction() after the envelope is authenticated. Returns (http_status, body).

    Rejected reviews are stored too: they are the clique detector's evidence.
    """
    subject_id, rating, receipt = payload.get("subject_id"), payload.get("rating"), payload.get("receipt")
    if not isinstance(subject_id, str) or not isinstance(rating, int) or isinstance(rating, bool) \
            or not 1 <= rating <= 5:
        return 422, {"status": "rejected", "reason": "subject_id (string) and rating (1-5) are required"}
    problem = _receipt_problem(conn, server_pub, receipt, reviewer_id, subject_id)
    if problem is None:
        used = conn.execute("UPDATE receipts SET used_at = ? WHERE receipt_id = ? AND used_at IS NULL",
                            (crypto.utc_now().isoformat(), receipt["receipt_id"])).rowcount
        problem = None if used == 1 else "receipt already used"
    now = crypto.utc_now().isoformat()
    if problem:
        conn.execute("INSERT INTO reviews (receipt_id, reviewer_id, subject_id, rating, status, reason, created_at) "
                     "VALUES (NULL, ?, ?, ?, 'rejected', ?, ?)", (reviewer_id, subject_id, rating, problem, now))
        ev = audit.append(conn, "REVIEW_REJECTED", {"subject_id": subject_id, "rating": rating, "reason": problem},
                          actor_id=reviewer_id)
        findings = scan_cliques(conn, params)
        return 403, {"status": "rejected", "reason": problem, "audit_seq": ev["seq"], "cliques_flagged": findings}
    conn.execute("INSERT INTO reviews (receipt_id, reviewer_id, subject_id, rating, status, reason, created_at) "
                 "VALUES (?, ?, ?, ?, 'accepted', 'valid receipt', ?)",
                 (receipt["receipt_id"], reviewer_id, subject_id, rating, now))
    ev = audit.append(conn, "REVIEW_ACCEPTED", {"subject_id": subject_id, "rating": rating,
                                                "receipt_id": receipt["receipt_id"]},
                      actor_id=reviewer_id, run_id=receipt["run_id"])
    return 201, {"status": "accepted", "audit_seq": ev["seq"]}


def scan_cliques(conn: sqlite3.Connection, params: Params) -> list[dict[str, Any]]:
    """Run the detector on current data and act on anyone newly flagged. Run inside db.transaction()."""
    agents = {r["agent_id"]: reputation.AgentInfo(r["owner_principal"], trust.created_ts(r["created_at"]))
              for r in conn.execute("SELECT agent_id, owner_principal, created_at FROM agents")}
    status = dict(conn.execute("SELECT agent_id, status FROM agents").fetchall())
    suspect = [(r["reviewer_id"], r["subject_id"]) for r in conn.execute(
        "SELECT reviewer_id, subject_id FROM reviews WHERE status IN ('rejected', 'quarantined') ORDER BY id")]
    trusted = [(r["reviewer_id"], r["subject_id"]) for r in conn.execute(
        "SELECT reviewer_id, subject_id FROM reviews WHERE status = 'accepted' AND rating >= ?",
        (trust.POSITIVE_RATING,))]
    acted = []
    for f in reputation.detect_cliques(agents, suspect, trusted, trust.anchors(conn)):
        targets = sorted(a for a in f.members | f.penalise_outsiders if status.get(a) != "quarantined")
        if not targets:
            continue
        ev = audit.append(conn, "CLIQUE_FLAGGED", {
            "members": sorted(f.members), "reasons": list(f.reasons), "internal_ratio": round(f.internal_ratio, 3),
            "penalised_outsiders": sorted(f.penalise_outsiders), "spared_outsiders": sorted(f.spared_outsiders)})
        for agent_id in targets:
            conn.execute("UPDATE agents SET status = 'quarantined' WHERE agent_id = ?", (agent_id,))
            conn.execute("UPDATE reviews SET status = 'quarantined' WHERE reviewer_id = ? AND status = 'accepted'",
                         (agent_id,))
            audit.append(conn, "AGENT_QUARANTINED", {"agent_id": agent_id, "clique_event_seq": ev["seq"]})
            trust.penalise_all_skills(conn, agent_id, f"clique member (event {ev['seq']})", params)
        acted.append({"members": sorted(f.members), "quarantined": targets,
                      "spared_outsiders": sorted(f.spared_outsiders), "audit_seq": ev["seq"]})
    return acted
