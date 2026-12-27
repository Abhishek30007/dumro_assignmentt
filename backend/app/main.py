"""FastAPI app: identity, signed messages, discovery, reviews, reputation, audit, operator boundary.

Start (PowerShell, from backend\\):  python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import audit, crypto, db, discovery, registry, reviews, seed, trust
from .config import load_params

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "runtime"
MAX_PAYLOAD_BYTES = 8192
MESSAGE_ACTIONS = frozenset({"bid", "deliver", "read_corpus"})

Handler = Callable[[sqlite3.Connection, dict[str, Any], dict[str, Any]], tuple[int, dict[str, Any]]]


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


class Adjustment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str
    skill: str
    weight: float | None = Field(default=None, gt=0, le=10)
    reason: str = Field(min_length=1, max_length=200)


def create_app(data_dir: Path | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("AGENTMESH_DATA_DIR") or DEFAULT_DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "agentmesh.db"
    params = load_params()

    conn = db.connect(db_path)
    db.init_schema(conn)
    seed.seed_agents(conn, data_dir / "keys")
    conn.close()
    server_key = seed.load_or_create_key(data_dir / "keys", "server")
    server_pub = crypto.public_key_hex(server_key)

    operator_token = secrets.token_urlsafe(32)
    (data_dir / "operator_token").write_text(operator_token, encoding="ascii")

    app = FastAPI(title="AgentMesh", version="0.2.0")
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.operator_token = operator_token
    app.state.params = params
    app.state.server_key = server_key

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

    def handle_signed(conn: sqlite3.Connection, envelope: Envelope, allowed: frozenset[str], route: str,
                      on_accept: Handler) -> JSONResponse:
        """Authenticate, then run `on_accept` in the same transaction. Its (status, body) is committed either way,
        so a rejected review is still stored as evidence."""
        env = envelope.model_dump()
        try:
            with db.transaction(conn):
                agent = registry.authenticate(conn, env, allowed, crypto.utc_now())
                status, result = on_accept(conn, agent, env)
        except registry.Rejected as rej:
            ev = registry.record_rejection(conn, rej, route, params)
            raise HTTPException(rej.status, {"reason": rej.reason, "audit_seq": ev["seq"]}) from None
        return JSONResponse(result, status_code=status)

    def accept_message(conn: sqlite3.Connection, agent: dict[str, Any], env: dict[str, Any]) -> tuple[int, dict]:
        ev = audit.append(conn, "MESSAGE_ACCEPTED",
                          {"route": "POST /messages", "action": env["payload"]["action"], "nonce": env["nonce"],
                           "payload": env["payload"]},
                          actor_id=agent["agent_id"])
        return 200, {"accepted": True, "sender_id": agent["agent_id"], "audit_seq": ev["seq"]}

    def run_discovery(conn: sqlite3.Connection, agent: dict[str, Any], env: dict[str, Any]) -> tuple[int, dict]:
        payload, requester = env["payload"], agent["agent_id"]
        capability, run_id, step_index = payload.get("capability"), payload.get("run_id"), payload.get("step_index")
        if capability not in registry.CAPABILITIES:
            return 422, {"reason": f"capability must be one of {sorted(registry.CAPABILITIES)}"}
        if step_index is not None and (not isinstance(step_index, int) or isinstance(step_index, bool)):
            return 422, {"reason": "step_index must be an integer"}
        participants, slot_open = {requester}, False
        if run_id is not None:
            run = conn.execute("SELECT stakes FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                return 404, {"reason": "unknown run_id"}
            participants |= {r[0] for r in conn.execute("SELECT agent_id FROM attempts WHERE run_id = ?", (run_id,))}
            participants |= {r[0] for r in conn.execute(
                "SELECT selected_id FROM discoveries WHERE run_id = ? AND selected_id IS NOT NULL", (run_id,))}
            # One newcomer step per probation run. Once used, every later pick (including failover) is standard.
            slot_open = run["stakes"] == "probation" and conn.execute(
                "SELECT 1 FROM discoveries WHERE run_id = ? AND mode = 'probation'", (run_id,)).fetchone() is None
        owners = tuple(sorted({r[0] for r in conn.execute(
            f"SELECT owner_principal FROM agents WHERE agent_id IN ({','.join('?' * len(participants))})",
            sorted(participants))}))
        t0 = time.perf_counter()
        cands = trust.candidates(conn, capability, params, time.time())
        req = discovery.Request(capability, requester, tuple(sorted(participants)), owners, slot_open)
        rationale = discovery.rank(cands, req, params.trust_threshold, params.probation_max_successes)
        latency_ms = (time.perf_counter() - t0) * 1000
        inputs = {"request": asdict(req), "candidates": [asdict(c) for c in cands], "params": asdict(params)}
        cur = conn.execute(
            "INSERT INTO discoveries (run_id, step_index, requester_id, capability, mode, selected_id, inputs_json, "
            "rationale_json, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, step_index, requester, capability, rationale["mode"], rationale["selected"],
             crypto.canonical_json(inputs).decode(), crypto.canonical_json(rationale).decode(), latency_ms,
             crypto.utc_now().isoformat()))
        audit.append(conn, "DISCOVERY", {
            "discovery_id": cur.lastrowid, "capability": capability, "mode": rationale["mode"],
            "selected": rationale["selected"],
            "excluded": {c["agent_id"]: c["reasons"] for c in rationale["candidates"] if c["reasons"]}},
            actor_id=requester, run_id=run_id)
        return 200, {"discovery_id": cur.lastrowid, "latency_ms": round(latency_ms, 3), **rationale}

    def accept_review(conn: sqlite3.Connection, agent: dict[str, Any], env: dict[str, Any]) -> tuple[int, dict]:
        return reviews.submit_review(conn, server_pub, agent["agent_id"], env["payload"], params)

    @app.get("/health")
    def health(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        count = conn.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"]
        head = conn.execute("SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
        return {"status": "ok", "llm_mode": os.environ.get("LLM_MODE", "local"), "agents": count,
                "audit_head": head["event_hash"] if head else audit.GENESIS_HASH, "server_public_key": server_pub}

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
    def messages(envelope: Envelope, conn: sqlite3.Connection = Depends(get_conn)) -> JSONResponse:
        return handle_signed(conn, envelope, MESSAGE_ACTIONS, "POST /messages", accept_message)

    @app.post("/discover")
    def discover(envelope: Envelope, conn: sqlite3.Connection = Depends(get_conn)) -> JSONResponse:
        return handle_signed(conn, envelope, frozenset({"discover"}), "POST /discover", run_discovery)

    @app.post("/reviews")
    def submit_review(envelope: Envelope, conn: sqlite3.Connection = Depends(get_conn)) -> JSONResponse:
        return handle_signed(conn, envelope, frozenset({"review"}), "POST /reviews", accept_review)

    @app.get("/reputation")
    def reputation_view(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict[str, Any]]:
        return trust.snapshot(conn, params)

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
        try:
            adj = Adjustment.model_validate(body)
        except ValidationError as err:
            raise HTTPException(422, err.errors(include_url=False, include_context=False)) from None
        if registry.get_agent(conn, adj.agent_id) is None:
            raise HTTPException(404, "unknown agent")
        try:
            with db.transaction(conn):
                result = trust.operator_adjust(conn, adj.agent_id, adj.skill, adj.weight or params.bad_work_penalty,
                                               adj.reason, params)
        except ValueError as err:
            raise HTTPException(422, str(err)) from None
        result["reputation"] = next(a for a in trust.snapshot(conn, params) if a["agent_id"] == adj.agent_id)
        return result

    return app
