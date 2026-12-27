"""FastAPI app: identity, signed messages, discovery, reviews, reputation, runs, governance, attacks, replay, audit.

Start (PowerShell, from backend\\):  python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import (attacks, audit, control, crypto, db, demo, llm, matchmaker, metrics, pipeline, registry, replay, reviews,
               seed, trust)
from .config import Params, load_params

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "runtime"
MAX_PAYLOAD_BYTES = 8192
# Local names only. Stops a web page from reaching the API through DNS rebinding.
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]
WS_BATCH, WS_POLL_S = 200, 0.2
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


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str
    stakes: str = Field(default="standard", pattern="^(standard|probation)$")
    batch_count: int = Field(default=1, ge=1, le=3)
    probation_skill: str = Field(default="author", pattern="^(research|author|verify)$")


class NewAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    capabilities: list[str] = Field(default=["author"], min_length=1, max_length=3)


class SimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    threshold: float = Field(ge=0, le=1)
    anchor: float = Field(ge=0.01, le=1)
    penalty: float = Field(ge=0, le=20)
    run_id: str | None = None


def _parse(model: type[BaseModel], body: Any) -> Any:
    """Validate an operator body. Done by hand because the access check must come first."""
    try:
        return model.model_validate(body)
    except ValidationError as err:
        raise HTTPException(422, err.errors(include_url=False, include_context=False)) from None


def _spawn(fn: Callable[..., Any], *args: Any) -> threading.Thread:
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()
    return t


def create_app(data_dir: Path | None = None, params: Params | None = None, auto_resume: bool = True) -> FastAPI:
    """`auto_resume` finishes interrupted runs in the background, and gives a brand-new network its bootstrap runs."""
    data_dir = Path(data_dir or os.environ.get("AGENTMESH_DATA_DIR") or DEFAULT_DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "agentmesh.db"
    params = params or load_params()

    conn = db.connect(db_path)
    db.init_schema(conn)
    seed.seed_agents(conn, data_dir / "keys")
    conn.close()
    server_key = seed.load_or_create_key(data_dir / "keys", "server")
    server_pub = crypto.public_key_hex(server_key)

    operator_token = secrets.token_urlsafe(32)
    (data_dir / "operator_token").write_text(operator_token, encoding="ascii")

    env = pipeline.Env(db_path, data_dir / "keys", params, server_key, pipeline.load_corpus(),
                       llm.config_from_env(dict(os.environ)))

    app = FastAPI(title="AgentMesh", version="0.3.0")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    demo_lock = threading.Lock()   # bootstrap, attacks and reset run one at a time
    app.state.db_path = db_path
    app.state.data_dir = data_dir
    app.state.operator_token = operator_token
    app.state.params = params
    app.state.server_key = server_key
    app.state.pipeline = env
    # Held open for the app's lifetime. Otherwise each request closes the last connection, and SQLite then
    # checkpoints and deletes the WAL file every time.
    app.state.keepalive = db.connect(db_path)

    def start_up() -> None:
        with demo_lock:
            pipeline.resume_unfinished(env)
            demo.bootstrap_if_empty(env)

    if auto_resume:
        _spawn(start_up)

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
        try:
            status, result = registry.call_signed(conn, envelope.model_dump(), allowed, route, on_accept, params)
        except registry.SignedCallRejected as rej:
            raise HTTPException(rej.status, {"reason": rej.reason, "audit_seq": rej.audit_seq}) from None
        return JSONResponse(result, status_code=status)

    def accept_message(conn: sqlite3.Connection, agent: dict[str, Any], env: dict[str, Any]) -> tuple[int, dict]:
        ev = audit.append(conn, "MESSAGE_ACCEPTED",
                          {"route": "POST /messages", "action": env["payload"]["action"], "nonce": env["nonce"],
                           "payload": env["payload"]},
                          actor_id=agent["agent_id"])
        return 200, {"accepted": True, "sender_id": agent["agent_id"], "audit_seq": ev["seq"]}

    def run_discovery(conn: sqlite3.Connection, agent: dict[str, Any], env_: dict[str, Any]) -> tuple[int, dict]:
        return matchmaker.discover(conn, agent["agent_id"], env_["payload"], params)

    def accept_review(conn: sqlite3.Connection, agent: dict[str, Any], env: dict[str, Any]) -> tuple[int, dict]:
        return reviews.submit_review(conn, server_pub, agent["agent_id"], env["payload"], params)

    @app.get("/health")
    def health(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        count = conn.execute("SELECT COUNT(*) AS n FROM agents").fetchone()["n"]
        head = conn.execute("SELECT seq, event_hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
        return {"status": "ok", "agents": count, "audit_seq": head["seq"], "audit_head": head["event_hash"],
                "server_public_key": server_pub, "llm_mode": env.llm_cfg.mode, "llm_enabled": env.llm_cfg.enabled,
                "params": asdict(params), "kill_switch": "on" if control.kill_switch_on(conn) else "off"}

    @app.get("/operator/session")
    def operator_session(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, str]:
        """Hands the token to the local UI and scripts. Not a login: it relies on the port being bound to 127.0.0.1.
        Other web sites cannot read it (no CORS, and the browser's Sec-Fetch-Site header gives them away)."""
        if request.headers.get("x-agent-id") or request.headers.get("sec-fetch-site", "none") not in (
                "same-origin", "none"):
            with db.transaction(conn):
                audit.append(conn, "SECURITY_VIOLATION", {
                    "reason": "operator session refused", "http_status": 403, "route": "GET /operator/session",
                    "claimed_sender": request.headers.get("x-agent-id"), "attributed_signer": None})
            raise HTTPException(403, "operator session is for the local UI only")
        return {"token": operator_token}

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
        adj = _parse(Adjustment, body)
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

    # ---------- Runs ----------

    def _execute_batch(run_ids: list[str]) -> None:
        for run_id in run_ids:
            pipeline.execute(env, run_id)

    @app.get("/topics")
    def topics() -> dict[str, str]:
        return {k: v["title"] for k, v in sorted(env.corpus.items())}

    @app.post("/runs", status_code=202)
    def create_runs(request: Request, body: Any = Body(None), wait: bool = False,
                    conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. Probation runs may be batched (1-3) so a judge can watch the handover in one click.
        `wait=true` runs them before answering (tests and scripts); otherwise they run in the background."""
        require_operator(conn, request, body, "POST /runs")
        req = _parse(RunRequest, body)
        if req.batch_count > 1 and req.stakes != "probation":
            raise HTTPException(422, "batch_count above 1 is only for probation runs")
        batch_id = uuid.uuid4().hex if req.batch_count > 1 else None
        try:
            run_ids = [pipeline.create_run(env, req.topic, req.stakes, req.probation_skill, batch_id)
                       for _ in range(req.batch_count)]
        except ValueError as err:
            raise HTTPException(422, str(err)) from None
        if wait:
            _execute_batch(run_ids)
        else:
            _spawn(_execute_batch, run_ids)
        statuses = {r: conn.execute("SELECT status FROM runs WHERE run_id = ?", (r,)).fetchone()[0] for r in run_ids}
        return {"run_ids": run_ids, "statuses": statuses}

    @app.get("/runs")
    def list_runs(limit: int = Query(20, ge=1, le=100),
                  conn: sqlite3.Connection = Depends(get_conn)) -> list[dict[str, Any]]:
        return [dict(r) for r in conn.execute("SELECT run_id, topic, stakes, status, error, reworks, created_at FROM runs "
                                              "ORDER BY created_at DESC LIMIT ?", (limit,))]

    @app.get("/runs/{run_id}")
    def get_run(run_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            raise HTTPException(404, "unknown run")
        steps = [dict(r) for r in conn.execute("SELECT * FROM steps WHERE run_id = ? ORDER BY step_index", (run_id,))]
        attempts = [{**{k: r[k] for k in r.keys() if k != "output_json"},
                     "output": json.loads(r["output_json"]) if r["output_json"] else None}
                    for r in conn.execute("SELECT * FROM attempts WHERE run_id = ? ORDER BY created_ts", (run_id,))]
        found = [{"step_index": r["step_index"], "requester_id": r["requester_id"], "mode": r["mode"],
                  "selected_id": r["selected_id"], "rationale": json.loads(r["rationale_json"])}
                 for r in conn.execute("SELECT * FROM discoveries WHERE run_id = ? ORDER BY id", (run_id,))]
        out = dict(run)
        out["result"] = json.loads(out.pop("result_json")) if run["result_json"] else None
        return {**out, "steps": steps, "attempts": attempts, "discoveries": found}

    @app.post("/runs/{run_id}/resume")
    def resume_run(run_id: str, request: Request, body: Any = Body(None),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        require_operator(conn, request, body, "POST /runs/{id}/resume")
        if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None:
            raise HTTPException(404, "unknown run")
        return {"run_id": run_id, "status": pipeline.execute(env, run_id)}

    @app.post("/demo/reset")
    def demo_reset(request: Request, body: Any = Body(None),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. Back to four agents with two real runs behind them. The audit log is kept."""
        require_operator(conn, request, body, "POST /demo/reset")
        with demo_lock:
            return demo.reset(env)

    @app.post("/demo/agents", status_code=201)
    def demo_register(request: Request, body: Any = Body(None),
                      conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. Adds a new honest agent to the running network, with no restart and no head start."""
        require_operator(conn, request, body, "POST /demo/agents")
        req = _parse(NewAgent, body)
        try:
            return demo.register_agent(env, req.name, req.capabilities)
        except registry.RegistrationError as err:
            raise HTTPException(err.status, err.reason) from None

    # ---------- Trust Replay and metrics ----------

    def load_history(conn: sqlite3.Connection, run_id: str | None = None) -> replay.History:
        """Read-only. The newest 200 choices, or one run's."""
        rows = conn.execute("SELECT id, run_id, step_index, capability, selected_id, inputs_json FROM discoveries "
                            "WHERE ? IS NULL OR run_id = ? ORDER BY id DESC LIMIT 200", (run_id, run_id)).fetchall()
        return replay.History(
            decisions=[{**dict(r), "inputs": json.loads(r["inputs_json"])} for r in reversed(rows)],
            evidence=[dict(r) for r in conn.execute("SELECT id, agent_id, skill, kind, weight, created_ts "
                                                    "FROM skill_evidence ORDER BY id")],
            reviews=[dict(r) for r in conn.execute("SELECT id, reviewer_id, subject_id FROM reviews WHERE status = "
                                                   "'accepted' AND rating >= ? ORDER BY id", (trust.POSITIVE_RATING,))],
            anchors=frozenset(trust.anchors(conn)))

    @app.get("/replay/runs/{run_id}")
    def replay_run(run_id: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """One run's audit events in order, for scrubbing through it."""
        if conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None:
            raise HTTPException(404, "unknown run")
        rows = conn.execute("SELECT * FROM audit_events WHERE run_id = ? ORDER BY seq", (run_id,))
        return {"run_id": run_id, "events": [audit.row_to_event(r) for r in rows]}

    @app.post("/replay/simulate")
    def replay_simulate(request: Request, body: Any = Body(None),
                        conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. What would other trust settings have chosen? Changes nothing."""
        require_operator(conn, request, body, "POST /replay/simulate")
        req = _parse(SimulateRequest, body)
        conn.execute("PRAGMA query_only=ON")   # SQLite itself now refuses writes on this connection
        return replay.simulate(load_history(conn, req.run_id), replay.Settings(req.threshold, req.anchor, req.penalty))

    @app.get("/metrics/summary")
    def metrics_summary(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return metrics.summary(conn, env.llm_cfg.enabled)

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket, after_seq: int = 0) -> None:
        """Replays every event after `after_seq`, then streams new ones. Reading committed rows by sequence number means
        a client can neither miss an event nor see one that was rolled back."""
        origin = ws.headers.get("origin")
        if origin and urlsplit(origin).hostname not in ALLOWED_HOSTS:
            await ws.close(code=1008)
            return
        await ws.accept()
        gone = asyncio.create_task(ws.receive())   # clients never send, so this ends only when they leave
        c = db.connect(db_path)
        try:
            while not gone.done():
                events = await asyncio.to_thread(audit.list_events, c, after_seq, WS_BATCH)
                for ev in events:
                    await ws.send_json({k: v for k, v in ev.items() if k != "prev_hash"})
                    after_seq = ev["seq"]
                if len(events) < WS_BATCH:
                    await asyncio.wait({gone}, timeout=WS_POLL_S)
        except (WebSocketDisconnect, RuntimeError):   # uvicorn raises RuntimeError if the client leaves mid-send
            pass
        finally:
            gone.cancel()
            c.close()

    # ---------- Attack arena ----------

    @app.post("/attacks/{kind}")
    def run_attack(kind: Literal["impersonation", "fake-reviews", "bad-work", "sleeper-edge", "rbac-probe"],
                   request: Request, body: Any = Body(None),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. One attack at a time; the attackers themselves get no privileges."""
        require_operator(conn, request, body, f"POST /attacks/{kind}")
        with demo_lock:
            try:
                return attacks.run_attack(app, env, kind)
            except attacks.AttackNotPossible as err:
                raise HTTPException(409, str(err)) from None

    # ---------- Governance ----------

    @app.post("/agents/{agent_id}/{action}")
    def agent_action(agent_id: str, action: Literal["pause", "resume", "terminate", "unquarantine"],
                     request: Request, body: Any = Body(None),
                     conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        require_operator(conn, request, body, f"POST /agents/{{id}}/{action}")
        try:
            return control.set_agent_status(conn, agent_id, action)
        except KeyError:
            raise HTTPException(404, "unknown agent") from None
        except ValueError as err:
            raise HTTPException(409, str(err)) from None

    @app.post("/governance/kill-switch")
    def kill_switch(request: Request, body: Any = Body(None),
                    conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        require_operator(conn, request, body, "POST /governance/kill-switch")
        return control.set_kill_switch(conn, True)

    @app.post("/governance/reset-kill-switch")
    def reset_kill_switch(request: Request, body: Any = Body(None),
                          conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Operator. Halted runs resume in the background from their last accepted step."""
        require_operator(conn, request, body, "POST /governance/reset-kill-switch")
        result = control.set_kill_switch(conn, False)
        if result["resumed_runs"]:
            _spawn(_execute_batch, result["resumed_runs"])
        return result

    return app
