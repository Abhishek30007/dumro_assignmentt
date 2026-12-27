"""FastAPI app: Section 1 routes (identity, signed messages, audit, operator boundary).

Start (PowerShell, from backend\\):  python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import audit, crypto, db, registry, seed

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "runtime"
MAX_PAYLOAD_BYTES = 8192
MESSAGE_ACTIONS = frozenset({"bid", "deliver", "read_corpus"})


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_id: str = Field(max_length=80)
    timestamp_iso: str = Field(max_length=64)
    nonce: str = Field(pattern=r"^[0-9a-f]{16,128}$")
    payload: dict[str, Any]
    signature: str = Field(pattern=r"^[0-9a-f]{128}$")

    @field_validator("payload")
    @classmethod
    def _payload_size(cls, v: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(v).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError(f"payload larger than {MAX_PAYLOAD_BYTES} bytes")
        return v


def create_app(data_dir: Path | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("AGENTMESH_DATA_DIR") or DEFAULT_DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "agentmesh.db"

    conn = db.connect(db_path)
    db.init_schema(conn)
    seed.seed_agents(conn, data_dir / "keys")
    conn.close()

    operator_token = secrets.token_urlsafe(32)
    (data_dir / "operator_token").write_text(operator_token, encoding="ascii")

    app = FastAPI(title="AgentMesh", version="0.1.0")
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.operator_token = operator_token

    def get_conn() -> Iterator[sqlite3.Connection]:
        c = db.connect(db_path)
        try:
            yield c
        finally:
            c.close()

    def require_operator(conn: sqlite3.Connection, request: Request, body: Any, route: str) -> None:
        """Operator routes: any agent identity -> 403; missing or wrong token -> 401. Both are audited."""
        envelope_like = isinstance(body, dict) and "sender_id" in body and "signature" in body
        header_agent = request.headers.get("x-agent-id")
        if envelope_like or header_agent:
            proven = registry.proven_signer(conn, body) if envelope_like else None
            claimed = body.get("sender_id") if envelope_like else header_agent
            reason = "agents may not call operator routes"
            status = 403
        else:
            token = request.headers.get("x-operator-token", "")
            if secrets.compare_digest(token.encode(), operator_token.encode()):
                return
            proven, claimed = None, None
            reason = "missing operator token" if not token else "wrong operator token"
            status = 401
        with db.transaction(conn):
            ev = audit.append(conn, "SECURITY_VIOLATION",
                              {"reason": reason, "http_status": status, "route": route,
                               "claimed_sender": claimed, "attributed_signer": proven},
                              actor_id=proven)
        raise HTTPException(status, {"reason": reason, "audit_seq": ev["seq"]})

    def handle_signed(conn: sqlite3.Connection, envelope: Envelope, allowed: frozenset[str],
                      route: str) -> dict[str, Any]:
        env = envelope.model_dump()
        try:
            with db.transaction(conn):
                agent = registry.authenticate(conn, env, allowed, crypto.utc_now())
                ev = audit.append(conn, "MESSAGE_ACCEPTED",
                                  {"route": route, "action": env["payload"]["action"], "nonce": env["nonce"],
                                   "payload": env["payload"]},
                                  actor_id=agent["agent_id"])
        except registry.Rejected as rej:
            ev = registry.record_rejection(conn, rej, route)
            raise HTTPException(rej.status, {"reason": rej.reason, "audit_seq": ev["seq"]}) from None
        return {"accepted": True, "sender_id": agent["agent_id"], "audit_seq": ev["seq"]}

    @app.get("/health")
    def health(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        count = conn.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"]
        head = conn.execute("SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
        return {"status": "ok", "llm_mode": os.environ.get("LLM_MODE", "local"), "agents": count,
                "audit_head": head["event_hash"] if head else audit.GENESIS_HASH}

    @app.get("/agents")
    def agents(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict[str, Any]]:
        return [{k: v for k, v in a.items() if k != "card"} for a in registry.list_agents(conn)]

    @app.get("/agents/{agent_id}/.well-known/agent-card.json")
    def agent_card(agent_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        agent = registry.get_agent(conn, agent_id)
        if agent is None:
            raise HTTPException(404, "unknown agent")
        return agent["card"]

    @app.post("/agents", status_code=201)
    def register_agent(card: dict[str, Any] = Body(...),
                       conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        try:
            agent = registry.register(conn, card)
        except registry.RegistrationError as err:
            raise HTTPException(err.status, err.reason) from None
        return {k: v for k, v in agent.items() if k != "card"}

    @app.post("/messages")
    def messages(envelope: Envelope, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return handle_signed(conn, envelope, MESSAGE_ACTIONS, "POST /messages")

    @app.get("/audit")
    def audit_list(after_seq: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000),
                   type: str | None = None, conn: sqlite3.Connection = Depends(get_conn)) -> list[dict[str, Any]]:
        return audit.list_events(conn, after_seq, limit, type)

    @app.get("/audit/verify")
    def audit_verify(expected_head: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
                     conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        report = audit.verify_db(conn, expected_head)
        return report.__dict__

    @app.post("/reputation/adjust")
    def reputation_adjust(request: Request, body: Any = Body(None),
                          conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        require_operator(conn, request, body, "POST /reputation/adjust")
        # The access boundary is Section 1; the reputation math behind it lands in Section 2.
        raise HTTPException(501, "reputation adjustment is implemented in Section 2")

    return app

