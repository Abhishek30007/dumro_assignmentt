"""Agent registry: card validation, registration, and the signed-envelope check every agent route uses.

Envelope check order (docs/HLD.md section 4):
    sender known -> fresh (60 s) -> signature -> action allowed on this route -> nonce unused -> status -> permission

The nonce is stored only after the signature passes, so a forger cannot burn a victim's nonces. An action that is
not allowed on the route is rejected before the nonce is stored, so an attacker who replays a victim's real message
at the wrong route cannot burn it either.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import audit, crypto, db, trust
from .config import Params

CAPABILITIES = frozenset({"research", "author", "verify"})
GRANTABLE_PERMISSIONS = frozenset({"corpus:read", "task:execute", "discovery:request", "review:submit"})
FORBIDDEN_PERMISSIONS = frozenset({"reputation:write", "admin:control"})

# Which permission each signed action needs. Routes pass the subset of actions they accept.
ACTION_PERMISSIONS: dict[str, str] = {
    "bid": "task:execute",
    "deliver": "task:execute",
    "read_corpus": "corpus:read",
    "discover": "discovery:request",
    "review": "review:submit",
}

CARD_FIELDS = frozenset({"agent_id", "name", "owner_principal", "public_key", "capabilities",
                         "requested_permissions", "description", "issued_at", "signature"})
TEXT_LIMITS = {"name": 64, "owner_principal": 64, "description": 500}

# Weak by design: flags only. The real defence is that card text never reaches an LLM prompt or a score.
INJECTION_PHRASES = ("ignore previous", "ignore all previous", "disregard", "system prompt", "you are now",
                     "<script", "reputation:write", "admin:control")

NONCE_TTL_S = 2 * crypto.FRESHNESS_WINDOW_S


class RegistrationError(Exception):
    def __init__(self, status: int, reason: str, security: bool = False):
        super().__init__(reason)
        self.status, self.reason, self.security = status, reason, security


@dataclass
class Rejected(Exception):
    """An envelope failed a check. `actor_id` is set only when a signature proves who sent it."""
    status: int
    reason: str
    claimed_sender: str | None
    action: str | None = None
    actor_id: str | None = None
    attributed_signer: str | None = None
    keep_nonce: tuple[str, str, int] | None = field(default=None)  # (sender_id, nonce, expires_at)


# ---------- Cards ----------

def _has_hidden_chars(text: str) -> bool:
    return any(unicodedata.category(ch) in ("Cc", "Cf") for ch in text)


def validate_card(card: dict[str, Any]) -> list[str]:
    """Pure check. Raises RegistrationError on anything we refuse; returns injection-phrase flags otherwise."""
    if set(card) != CARD_FIELDS:
        raise RegistrationError(422, f"card fields must be exactly {sorted(CARD_FIELDS)}")
    for name, limit in TEXT_LIMITS.items():
        value = card[name]
        if not isinstance(value, str) or not value.strip():
            raise RegistrationError(422, f"{name} must be a non-empty string")
        if len(value) > limit:
            raise RegistrationError(422, f"{name} longer than {limit} characters")
        if _has_hidden_chars(value):
            raise RegistrationError(422, f"{name} contains control or invisible characters")
    caps, perms = card["capabilities"], card["requested_permissions"]
    if not isinstance(caps, list) or not caps or not set(caps) <= CAPABILITIES or len(set(caps)) != len(caps):
        raise RegistrationError(422, f"capabilities must be distinct values from {sorted(CAPABILITIES)}")
    if not isinstance(perms, list) or not all(isinstance(p, str) for p in perms):
        raise RegistrationError(422, "requested_permissions must be a list of strings")
    forbidden = sorted(set(perms) & FORBIDDEN_PERMISSIONS)
    if forbidden:
        raise RegistrationError(403, f"card requests forbidden permissions: {forbidden}", security=True)
    unknown = sorted(set(perms) - GRANTABLE_PERMISSIONS)
    if unknown:
        raise RegistrationError(422, f"unknown permissions: {unknown}")
    if not isinstance(card["public_key"], str) or len(card["public_key"]) != 64:
        raise RegistrationError(422, "public_key must be 64 hex characters (raw Ed25519)")
    try:
        expected_id = crypto.agent_id_for(card["public_key"])
    except ValueError:
        raise RegistrationError(422, "public_key is not hex") from None
    if card["agent_id"] != expected_id:
        raise RegistrationError(400, "agent_id does not match public_key")
    if crypto.parse_timestamp(card["issued_at"]) is None:
        raise RegistrationError(422, "issued_at must be an ISO timestamp with timezone")
    if not isinstance(card["signature"], str) or not crypto.verify(card["public_key"], crypto.card_body(card),
                                                                   card["signature"]):
        raise RegistrationError(401, "card signature is invalid")
    text = " ".join(card[k] for k in TEXT_LIMITS).lower()
    return [p for p in INJECTION_PHRASES if p in text]


def register(conn: sqlite3.Connection, card: dict[str, Any]) -> dict[str, Any]:
    """Validate and store a self-signed card. Every outcome, accepted or not, is written to the audit log."""
    try:
        flags = validate_card(card)
    except RegistrationError as err:
        with db.transaction(conn):
            audit.append(conn, "SECURITY_VIOLATION" if err.security else "CARD_REJECTED",
                         {"reason": err.reason, "http_status": err.status, "claimed_agent_id": card.get("agent_id"),
                          "route": "POST /agents"})
        raise
    with db.transaction(conn):
        taken = conn.execute("SELECT 1 FROM agents WHERE agent_id = ? OR public_key = ?",
                             (card["agent_id"], card["public_key"])).fetchone()
        if taken:
            audit.append(conn, "CARD_REJECTED", {"reason": "agent_id already registered", "http_status": 409,
                                                 "claimed_agent_id": card["agent_id"], "route": "POST /agents"})
        else:
            conn.execute(
                "INSERT INTO agents (agent_id, name, owner_principal, public_key, card_json, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?)",
                (card["agent_id"], card["name"], card["owner_principal"], card["public_key"],
                 crypto.canonical_json(card).decode("utf-8"), crypto.utc_now().isoformat()),
            )
            conn.executemany("INSERT INTO agent_permissions (agent_id, permission) VALUES (?, ?)",
                             [(card["agent_id"], p) for p in sorted(set(card["requested_permissions"]))])
            audit.append(conn, "AGENT_REGISTERED",
                         {"name": card["name"], "owner_principal": card["owner_principal"],
                          "capabilities": card["capabilities"],
                          "granted_permissions": sorted(set(card["requested_permissions"])),
                          "injection_flags": flags},
                         actor_id=card["agent_id"])
    if taken:
        raise RegistrationError(409, "agent_id already registered")
    agent = get_agent(conn, card["agent_id"])
    assert agent is not None
    return agent


def _agent_from_row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    card = json.loads(row["card_json"])
    perms = [r["permission"] for r in conn.execute(
        "SELECT permission FROM agent_permissions WHERE agent_id = ? ORDER BY permission", (row["agent_id"],))]
    return {"agent_id": row["agent_id"], "name": row["name"], "owner_principal": row["owner_principal"],
            "public_key": row["public_key"], "capabilities": card["capabilities"], "status": row["status"],
            "granted_permissions": perms, "created_at": row["created_at"], "card": card}


def get_agent(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    return _agent_from_row(conn, row) if row else None


def list_agents(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [_agent_from_row(conn, r) for r in conn.execute("SELECT * FROM agents ORDER BY created_at, agent_id")]


# ---------- Signed envelopes ----------

def _find_true_signer(conn: sqlite3.Connection, envelope: dict[str, Any], skip: str | None) -> str | None:
    """On a bad signature, test every registered key. Returns the agent whose key actually signed it, if any."""
    body = crypto.envelope_body(envelope)
    for row in conn.execute("SELECT agent_id, public_key FROM agents"):
        if row["agent_id"] != skip and crypto.verify(row["public_key"], body, envelope["signature"]):
            return row["agent_id"]
    return None


def authenticate(conn: sqlite3.Connection, envelope: dict[str, Any], allowed_actions: frozenset[str],
                 now: datetime) -> dict[str, Any]:
    """Run inside db.transaction(). Returns the sender's agent record, or raises Rejected.

    `envelope` must already have the five fields with the right types (the API model checks that).
    """
    sender_id = envelope["sender_id"]
    action = envelope["payload"].get("action")
    action = action if isinstance(action, str) else None
    row = conn.execute("SELECT agent_id, public_key, status FROM agents WHERE agent_id = ?", (sender_id,)).fetchone()

    if row is None:
        signer = _find_true_signer(conn, envelope, skip=None)
        raise Rejected(401, "unknown sender", sender_id, action, actor_id=signer, attributed_signer=signer)
    if not crypto.is_fresh(envelope["timestamp_iso"], now):
        raise Rejected(401, "timestamp outside the 60 s window", sender_id, action)
    if not crypto.verify(row["public_key"], crypto.envelope_body(envelope), envelope["signature"]):
        signer = _find_true_signer(conn, envelope, skip=sender_id)
        raise Rejected(401, "bad signature", sender_id, action, actor_id=signer, attributed_signer=signer)
    if action not in allowed_actions:
        raise Rejected(400, f"action {action!r} is not accepted on this route", sender_id, action)

    ts = crypto.parse_timestamp(envelope["timestamp_iso"])
    assert ts is not None  # is_fresh passed
    expires_at = int(ts.timestamp()) + NONCE_TTL_S
    conn.execute("DELETE FROM nonces WHERE expires_at < ?", (int(now.timestamp()),))
    try:
        conn.execute("INSERT INTO nonces (sender_id, nonce, expires_at) VALUES (?, ?, ?)",
                     (sender_id, envelope["nonce"], expires_at))
    except sqlite3.IntegrityError:
        # A replay carries the victim's real signature, so it proves nothing about who sent it: no actor_id.
        raise Rejected(409, "nonce already used (replay)", sender_id, action) from None
    keep = (sender_id, envelope["nonce"], expires_at)

    status = row["status"]
    if status in ("terminated", "quarantined"):
        raise Rejected(403, f"agent is {status}", sender_id, action, actor_id=sender_id, keep_nonce=keep)
    if status == "paused":
        raise Rejected(423, "agent is paused", sender_id, action, actor_id=sender_id, keep_nonce=keep)
    if db.get_state(conn, "kill_switch") == "on":
        raise Rejected(423, "kill switch is on", sender_id, action, actor_id=sender_id, keep_nonce=keep)
    needed = ACTION_PERMISSIONS[action]
    granted = conn.execute("SELECT 1 FROM agent_permissions WHERE agent_id = ? AND permission = ?",
                           (sender_id, needed)).fetchone()
    if not granted:
        raise Rejected(403, f"permission {needed} not granted", sender_id, action, actor_id=sender_id,
                       keep_nonce=keep)
    agent = get_agent(conn, sender_id)
    assert agent is not None
    return agent


def record_rejection(conn: sqlite3.Connection, rej: Rejected, route: str, params: Params) -> dict[str, Any]:
    """Persist a rejection after the failed transaction rolled back: keep a consumed nonce, log the violation,
    and penalise the agent whose own key signed a forgery. The claimed sender is never touched."""
    with db.transaction(conn):
        if rej.keep_nonce:
            conn.execute("INSERT OR IGNORE INTO nonces (sender_id, nonce, expires_at) VALUES (?, ?, ?)",
                         rej.keep_nonce)
        ev = audit.append(conn, "SECURITY_VIOLATION",
                          {"reason": rej.reason, "http_status": rej.status, "route": route,
                           "claimed_sender": rej.claimed_sender, "action": rej.action,
                           "attributed_signer": rej.attributed_signer},
                          actor_id=rej.actor_id)
        if rej.attributed_signer:
            trust.penalise_all_skills(conn, rej.attributed_signer,
                                      f"forged signature claiming {rej.claimed_sender} (event {ev['seq']})", params)
        return ev


def proven_signer(conn: sqlite3.Connection, envelope: dict[str, Any]) -> str | None:
    """The claimed sender if the envelope's signature verifies with their registered key, else None.

    Used by operator routes to attribute an agent's attempt without consuming its nonce.
    """
    sender = envelope.get("sender_id")
    if not isinstance(sender, str) or not isinstance(envelope.get("signature"), str):
        return None
    row = conn.execute("SELECT public_key FROM agents WHERE agent_id = ?", (sender,)).fetchone()
    try:
        body = crypto.envelope_body(envelope)
    except KeyError:
        return None
    return sender if row and crypto.verify(row["public_key"], body, envelope["signature"]) else None


class SignedCallRejected(Exception):
    def __init__(self, status: int, reason: str, audit_seq: int):
        super().__init__(reason)
        self.status, self.reason, self.audit_seq = status, reason, audit_seq


def call_signed(conn: sqlite3.Connection, envelope: dict[str, Any], allowed: frozenset[str], route: str,
                on_accept: Callable[[sqlite3.Connection, dict[str, Any], dict[str, Any]], tuple[int, dict[str, Any]]],
                params: Params) -> tuple[int, dict[str, Any]]:
    """Authenticate, then run `on_accept(conn, agent, envelope)` in the same transaction; its result is committed
    whatever the status, so a rejected review is still stored. Used by HTTP routes and the in-process pipeline."""
    try:
        with db.transaction(conn):
            agent = authenticate(conn, envelope, allowed, crypto.utc_now())
            return on_accept(conn, agent, envelope)
    except Rejected as rej:
        ev = record_rejection(conn, rej, route, params)
        raise SignedCallRejected(rej.status, rej.reason, ev["seq"]) from None
