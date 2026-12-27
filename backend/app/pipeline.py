"""The three-agent pipeline: research -> author -> verify, with failover, retries, stops and resume.

    for each step:
      discover -> guard -> execute (timeout) -> [guard + store result] in one transaction
         ^                    |
         +--- failover -------+   timeout, crash, pause, terminate or rejected work
    after verify: the platform re-runs verifier.py -> receipts -> evidence -> reviews

No agent IDs live here. The intake service finds the researcher; the researcher signs the DISCOVER request for an
author; the author signs the one for a verifier. Whoever discovery picks does the work.

A step's result is stored in the same transaction as the second guard, and `steps.accepted_attempt_id` plus a
partial unique index allow exactly one accepted result per step. Restarting simply calls `execute()` again: it
continues from the first step without an accepted result.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import agents, audit, control, crypto, db, governance, llm, matchmaker, registry, reviews, trust, verifier
from .config import Params

STEPS = ("research", "author", "verify")
CORPUS_PATH = Path(__file__).with_name("corpus.json")
REVIEW_RATING = 5
KEY_FILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")   # agent names come from cards, so never trust them as a path


def load_corpus() -> dict[str, Any]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))["topics"]


@dataclass
class Env:
    db_path: Path
    keys_dir: Path
    params: Params
    server_key: Ed25519PrivateKey
    corpus: dict[str, Any]
    llm_cfg: llm.LLMConfig
    behaviours: dict[str, Any] = field(default_factory=dict)       # agent name -> behaviour name or callable
    on_step_committed: Callable[[str, int], None] | None = None    # test seam: simulate a crash after a commit
    run_locks: dict[str, threading.Lock] = field(default_factory=dict)   # one worker per run at a time


class _Discard(Exception):
    pass


# ---------- Runs ----------

def create_run(env: Env, topic: str, stakes: str = "standard", probation_skill: str = "author",
               batch_id: str | None = None) -> str:
    if topic not in env.corpus:
        raise ValueError(f"unknown topic {topic!r}")
    if stakes not in ("standard", "probation"):
        raise ValueError("stakes must be standard or probation")
    if probation_skill not in STEPS:
        raise ValueError(f"probation_skill must be one of {list(STEPS)}")
    run_id = uuid.uuid4().hex[:16]
    conn = db.connect(env.db_path)
    try:
        with db.transaction(conn):
            conn.execute("INSERT INTO runs (run_id, topic, stakes, status, created_at, probation_skill, "
                         "batch_id) VALUES (?, ?, ?, 'running', ?, ?, ?)",
                         (run_id, topic, stakes, crypto.utc_now().isoformat(),
                          probation_skill if stakes == "probation" else None, batch_id))
            conn.executemany("INSERT INTO steps (idempotency_key, run_id, step_index, capability) VALUES (?, ?, ?, ?)",
                             [(f"{run_id}:{i}", run_id, i, cap) for i, cap in enumerate(STEPS)])
            audit.append(conn, "RUN_CREATED", {"topic": topic, "stakes": stakes,
                                               "probation_skill": probation_skill if stakes == "probation" else None},
                         run_id=run_id)
    finally:
        conn.close()
    return run_id


def execute(env: Env, run_id: str) -> str:
    """Drive a run until it is completed, failed or halted. Safe to call again after a crash (resume).

    A second caller for the same run waits, then sees the finished state, so two workers never race on one run."""
    with env.run_locks.setdefault(run_id, threading.Lock()):
        return _drive(env, run_id)


def _drive(env: Env, run_id: str) -> str:
    conn = db.connect(env.db_path)
    try:
        for _ in range(len(STEPS) * (env.params.max_reworks + 2) + 1):
            run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None or run["status"] != "running":
                return run["status"] if run else "missing"
            if control.kill_switch_on(conn):
                if _halt(conn, run_id):
                    return "halted"
                continue
            step = conn.execute("SELECT step_index FROM steps WHERE run_id = ? AND accepted_attempt_id IS NULL "
                                "ORDER BY step_index LIMIT 1", (run_id,)).fetchone()
            if step is None:   # every step accepted but the run was not closed (crash right at the end)
                return _set_run_status(conn, run_id, "failed", "all steps accepted without completion")
            outcome = _run_step(env, conn, run, step["step_index"])
            if outcome == "halted":
                if _halt(conn, run_id):
                    return "halted"
                continue
            if outcome.startswith("failed"):
                return _set_run_status(conn, run_id, "failed", outcome.removeprefix("failed: "))
            if outcome == "completed":
                _submit_reviews(env, conn, run_id)
                return "completed"
        return _set_run_status(conn, run_id, "failed", "step budget exhausted")
    finally:
        conn.close()


def _set_run_status(conn: sqlite3.Connection, run_id: str, status: str, reason: str) -> str:
    with db.transaction(conn):
        cur = conn.execute("UPDATE runs SET status = ?, error = ? WHERE run_id = ? AND status = 'running'",
                           (status, reason, run_id))
        if cur.rowcount:
            audit.append(conn, f"RUN_{status.upper()}", {"reason": reason}, run_id=run_id)
    return conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()["status"]


def _halt(conn: sqlite3.Connection, run_id: str) -> bool:
    """Mark the run halted, but only if the kill switch is still on. If an operator reset it a moment ago, the reset
    has already collected the halted runs, so halting now would strand this one."""
    with db.transaction(conn):
        if not control.kill_switch_on(conn):
            return False
        conn.execute("UPDATE runs SET status = 'halted', error = ? WHERE run_id = ?", (governance.KILL_REASON, run_id))
        audit.append(conn, "RUN_HALTED", {"reason": governance.KILL_REASON}, run_id=run_id)
    return True


def resume_unfinished(env: Env) -> list[str]:
    conn = db.connect(env.db_path)
    try:
        ids = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE status = 'running' ORDER BY created_at")]
    finally:
        conn.close()
    for run_id in ids:
        execute(env, run_id)
    return ids


def bootstrap(env: Env, count: int) -> list[str]:
    """Earn starting reputation with real standard runs, one per topic in sorted order."""
    ids = []
    for topic in sorted(env.corpus)[:count]:
        run_id = create_run(env, topic)
        execute(env, run_id)
        ids.append(run_id)
    return ids


# ---------- One step ----------

def _accepted(conn: sqlite3.Connection, run_id: str, step_index: int) -> sqlite3.Row | None:
    return conn.execute("SELECT a.* FROM steps s JOIN attempts a ON a.attempt_id = s.accepted_attempt_id "
                        "WHERE s.run_id = ? AND s.step_index = ?", (run_id, step_index)).fetchone()


def _inputs(env: Env, conn: sqlite3.Connection, run: sqlite3.Row, k: int) -> dict[str, Any]:
    inputs: dict[str, Any] = {"topic": env.corpus[run["topic"]]}
    if k >= 1:
        inputs["research"] = json.loads(_accepted(conn, run["run_id"], 0)["output_json"])
    if k >= 2:
        inputs["brief"] = json.loads(_accepted(conn, run["run_id"], 1)["output_json"])
        inputs["deliverable"] = {"research": inputs["research"], "brief": inputs["brief"]}
    return inputs


def runtime_for(env: Env, conn: sqlite3.Connection, agent_id: str) -> agents.Runtime | None:
    """An agent runs in-process only if its key is in the key folder and really belongs to this agent_id."""
    row = conn.execute("SELECT name FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None or not KEY_FILE_NAME.fullmatch(row["name"]):
        return None
    path = env.keys_dir / f"{row['name']}.key"
    if not path.exists():
        return None
    key = crypto.private_key_from_hex(path.read_text(encoding="ascii").strip())
    if crypto.agent_id_for(crypto.public_key_hex(key)) != agent_id:
        return None
    return agents.Runtime(agent_id, row["name"], key, agents.resolve(env.behaviours.get(row["name"])))


def _discover(env: Env, conn: sqlite3.Connection, run_id: str, k: int,
              requester: agents.Runtime | None) -> tuple[str | None, str]:
    """(selected agent_id or None, outcome if None: "halted" or "failed: ...")."""
    payload = {"action": "discover", "capability": STEPS[k], "run_id": run_id, "step_index": k}
    if requester is None:   # step 0: the intake service asks
        with db.transaction(conn):
            _, body = matchmaker.discover(conn, matchmaker.INTAKE, payload, env.params)
    else:
        envelope = crypto.make_envelope(requester.key, requester.agent_id, payload)
        try:
            _, body = registry.call_signed(
                conn, envelope, frozenset({"discover"}), "pipeline DISCOVER",
                lambda c, a, e: matchmaker.discover(c, a["agent_id"], e["payload"], env.params), env.params)
        except registry.SignedCallRejected as rej:
            if control.kill_switch_on(conn):
                return None, "halted"
            return None, f"failed: {requester.name} could not request the {STEPS[k]} step ({rej.reason})"
    selected = body.get("selected")
    return selected, "" if selected else f"failed: no eligible {STEPS[k]} agent"


def _run_step(env: Env, conn: sqlite3.Connection, run: sqlite3.Row, k: int) -> str:
    run_id = run["run_id"]
    requester = None
    if k > 0:
        prev = _accepted(conn, run_id, k - 1)
        status = conn.execute("SELECT status FROM agents WHERE agent_id = ?", (prev["agent_id"],)).fetchone()[0]
        if status != "active":   # stopped after delivering: it can no longer sign the next request
            _release_step(conn, prev, k - 1, f"agent is {status} and cannot request the next step")
            return "released"
        requester = runtime_for(env, conn, prev["agent_id"])
    inputs = _inputs(env, conn, run, k)
    for _ in range(env.params.max_selections):
        selected, problem = _discover(env, conn, run_id, k, requester)
        if selected is None:
            return problem
        rt = runtime_for(env, conn, selected)
        if rt is None:
            with db.transaction(conn):
                trust.record_attempt(conn, selected, "crashed", env.params, run_id=run_id,
                                     idempotency_key=f"{run_id}:{k}", error="agent cannot run in-process")
            continue
        outcome = _attempt(env, conn, run, k, rt, inputs)
        if outcome != "failover":
            return outcome
    return f"failed: {STEPS[k]} step failed over {env.params.max_selections} times"


def _release_step(conn: sqlite3.Connection, attempt: sqlite3.Row, k: int, reason: str) -> None:
    """Give an accepted step back so another agent redoes it. Used when its holder was stopped by an operator."""
    with db.transaction(conn):
        conn.execute("UPDATE attempts SET status = 'discarded', error = ? WHERE attempt_id = ?",
                     (reason, attempt["attempt_id"]))
        conn.execute("UPDATE steps SET accepted_attempt_id = NULL WHERE run_id = ? AND step_index = ?",
                     (attempt["run_id"], k))
        audit.append(conn, "STEP_DISCARDED", {"step_index": k, "agent_id": attempt["agent_id"], "reason": reason},
                     run_id=attempt["run_id"])


def _call_with_timeout(rt: agents.Runtime, capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig,
                       timeout_s: float) -> tuple[str, Any, dict[str, Any], str | None]:
    """(status, output, meta, error). A daemon thread, so a hung agent never blocks shutdown. Output that is not a
    plain JSON object counts as a crash, so malformed data never reaches the database or the verifier."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            output, meta = rt.behaviour(capability, inputs, cfg)
            if not isinstance(output, dict):
                raise TypeError("agent returned no JSON object")
            box["result"] = json.loads(crypto.canonical_json(output)), meta
        except Exception as err:  # noqa: BLE001 - any agent failure is a crash
            box["error"] = f"{type(err).__name__}: {err}"

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        return "timeout", None, {}, f"no result within {timeout_s} s"
    if "error" in box:
        return "crashed", None, {}, box["error"]
    output, meta = box["result"]
    return "ok", output, meta, None


def _attempt(env: Env, conn: sqlite3.Connection, run: sqlite3.Row, k: int, rt: agents.Runtime,
             inputs: dict[str, Any]) -> str:
    run_id, key, p = run["run_id"], f"{run['run_id']}:{k}", env.params
    for try_no in range(1, p.tries_per_agent + 1):
        status_row = conn.execute("SELECT status FROM agents WHERE agent_id = ?", (rt.agent_id,)).fetchone()
        kill = control.kill_switch_on(conn)
        ok, reason = governance.may_work(status_row["status"] if status_row else None, kill)
        if not ok:   # first guard
            return "halted" if kill else "failover"
        t0 = time.perf_counter()
        status, output, meta, error = _call_with_timeout(rt, STEPS[k], inputs, env.llm_cfg, p.step_timeout_s)
        latency_ms = (time.perf_counter() - t0) * 1000
        if status != "ok":
            with db.transaction(conn):
                trust.record_attempt(conn, rt.agent_id, status, p, latency_ms=latency_ms, run_id=run_id,
                                     idempotency_key=key, error=error)
                audit.append(conn, "STEP_FAILED", {"step_index": k, "agent_id": rt.agent_id, "status": status,
                                                   "error": error, "try": try_no}, run_id=run_id)
            if try_no < p.tries_per_agent:
                time.sleep(p.retry_base_ms * 2 ** (try_no - 1) / 1000)
            continue
        if p.step_delay_ms:
            time.sleep(p.step_delay_ms / 1000)   # demo pacing: a stop pressed now must still win
        return _commit(env, conn, run, k, rt, output, meta, latency_ms)
    return "failover"


def _commit(env: Env, conn: sqlite3.Connection, run: sqlite3.Row, k: int, rt: agents.Runtime, output: Any,
            meta: dict[str, Any], latency_ms: float) -> str:
    """Second guard and result storage in ONE transaction."""
    run_id, key, p = run["run_id"], f"{run['run_id']}:{k}", env.params
    kill = False
    try:
        with db.transaction(conn):
            status_row = conn.execute("SELECT status FROM agents WHERE agent_id = ?", (rt.agent_id,)).fetchone()
            kill = control.kill_switch_on(conn)
            ok, reason = governance.may_work(status_row["status"] if status_row else None, kill)
            if not ok:
                raise _Discard(reason)
            deliver = crypto.make_envelope(rt.key, rt.agent_id, {
                "action": "deliver", "run_id": run_id, "step_index": k,
                "output_sha256": crypto.sha256_hex(crypto.canonical_json(output))})
            registry.authenticate(conn, deliver, frozenset({"deliver"}), crypto.utc_now())
            if meta.get("llm_fallback"):
                audit.append(conn, "LLM_FALLBACK", {"agent_id": rt.agent_id, "error": meta["llm_fallback"]},
                             run_id=run_id)
            if k < len(STEPS) - 1:
                _accept(conn, run_id, k, rt.agent_id, output, latency_ms, meta, p)
                result = "accepted"
            else:
                result = _judge(env, conn, run, rt, output, latency_ms)
    except _Discard as d:
        with db.transaction(conn):
            trust.record_attempt(conn, rt.agent_id, "discarded", p, latency_ms=latency_ms, run_id=run_id,
                                 idempotency_key=key, error=str(d), output=output)
            audit.append(conn, "STEP_DISCARDED", {"step_index": k, "agent_id": rt.agent_id, "reason": str(d)},
                         run_id=run_id)
        return "halted" if kill else "failover"
    except registry.Rejected as rej:
        registry.record_rejection(conn, rej, "pipeline DELIVER", p)
        return "failover"
    if env.on_step_committed:
        env.on_step_committed(run_id, k)
    return result


def _accept(conn: sqlite3.Connection, run_id: str, k: int, agent_id: str, output: Any, latency_ms: float,
            meta: dict[str, Any], p: Params) -> str:
    att = trust.record_attempt(conn, agent_id, "accepted", p, latency_ms=latency_ms, run_id=run_id,
                               idempotency_key=f"{run_id}:{k}", output=output)
    cur = conn.execute("UPDATE steps SET accepted_attempt_id = ? WHERE run_id = ? AND step_index = ? "
                       "AND accepted_attempt_id IS NULL", (att["attempt_id"], run_id, k))
    if cur.rowcount != 1:
        raise _Discard("step already has an accepted result")
    audit.append(conn, "STEP_ACCEPTED", {"step_index": k, "capability": STEPS[k], "agent_id": agent_id,
                                         "attempt_id": att["attempt_id"], "latency_ms": round(latency_ms, 3),
                                         "engine": meta.get("engine", "local")},
                 actor_id=agent_id, run_id=run_id)
    return att["attempt_id"]


def _judge(env: Env, conn: sqlite3.Connection, run: sqlite3.Row, rt: agents.Runtime, verdict: dict[str, Any],
           latency_ms: float) -> str:
    """The platform re-runs verifier.py itself. Runs inside _commit's transaction."""
    run_id, p = run["run_id"], env.params
    topic = env.corpus[run["topic"]]
    held = {k: _accepted(conn, run_id, k) for k in (0, 1)}
    deliverable = {"research": json.loads(held[0]["output_json"]), "brief": json.loads(held[1]["output_json"])}
    platform = verifier.verify(deliverable, topic)
    said = verdict.get("verdict")
    honest = said in ("pass", "fail") and (said == "pass") == platform.ok
    audit.append(conn, "PLATFORM_RECHECK", {"verifier": rt.agent_id, "verifier_verdict": said,
                                            "platform": platform.as_dict(), "agrees": honest}, run_id=run_id)

    if platform.ok and honest:
        _accept(conn, run_id, 2, rt.agent_id, verdict, latency_ms, {}, p)
        team = [held[0]["agent_id"], held[1]["agent_id"], rt.agent_id]
        for agent_id, skill in zip(team, STEPS):
            trust.add_evidence(conn, agent_id, skill, "success", 1.0, "verified run", p, run_id=run_id)
        conn.execute("UPDATE runs SET status = 'completed', result_json = ? WHERE run_id = ?",
                     (crypto.canonical_json({"deliverable": deliverable, "team": team}).decode(), run_id))
        reviews.issue_receipts(conn, env.server_key, run_id, team)
        audit.append(conn, "RUN_COMPLETED", {"team": team, "topic": run["topic"]}, run_id=run_id)
        return "completed"

    # Someone's work is wrong. Record the verifier's attempt, then reset the faulted steps and everything after them.
    trust.record_attempt(conn, rt.agent_id, "superseded" if honest else "rejected", p, latency_ms=latency_ms,
                         run_id=run_id, idempotency_key=f"{run_id}:2", output=verdict)
    if not honest:
        trust.add_evidence(conn, rt.agent_id, "verify", "penalty", p.bad_work_penalty,
                           f"verdict {said!r} contradicted by platform re-check", p, run_id=run_id)
        audit.append(conn, "VERIFIER_OVERRULED", {"agent_id": rt.agent_id, "said": said, "platform_ok": platform.ok},
                     actor_id=rt.agent_id, run_id=run_id)
    faulted = sorted({0 if s == "research" else 1 for s in platform.faulted_steps})
    if faulted:
        for j in range(faulted[0], 2):
            att = held[j]
            new_status = "rejected" if j in faulted else "superseded"
            conn.execute("UPDATE attempts SET status = ? WHERE attempt_id = ?", (new_status, att["attempt_id"]))
            conn.execute("UPDATE steps SET accepted_attempt_id = NULL WHERE run_id = ? AND step_index = ?",
                         (run_id, j))
            if new_status == "rejected":
                problems = [i.problem for i in platform.issues if i.step == STEPS[j]]
                trust.add_evidence(conn, att["agent_id"], STEPS[j], "penalty", p.bad_work_penalty,
                                   "rejected work: " + "; ".join(problems)[:300], p, run_id=run_id)
                audit.append(conn, "WORK_REJECTED", {"step_index": j, "agent_id": att["agent_id"],
                                                     "problems": problems}, run_id=run_id)
    reworks = run["reworks"] + 1
    conn.execute("UPDATE runs SET reworks = ? WHERE run_id = ?", (reworks, run_id))
    if reworks > p.max_reworks:
        return "failed: too many rejected deliverables"
    return "reworked"


def _submit_reviews(env: Env, conn: sqlite3.Connection, run_id: str) -> None:
    """Each team member reviews the others with its receipts, through the same signed /reviews path."""
    rows = conn.execute("SELECT * FROM receipts WHERE run_id = ? AND used_at IS NULL", (run_id,)).fetchall()
    server_pub = crypto.public_key_hex(env.server_key)
    for r in rows:
        rt = runtime_for(env, conn, r["reviewer_id"])
        if rt is None:
            continue
        receipt = {k: r[k] for k in (*reviews.RECEIPT_FIELDS, "server_signature")}
        envelope = crypto.make_envelope(rt.key, rt.agent_id, {"action": "review", "subject_id": r["subject_id"],
                                                              "rating": REVIEW_RATING, "receipt": receipt})
        try:
            registry.call_signed(conn, envelope, frozenset({"review"}), "pipeline REVIEW",
                                 lambda c, a, e: reviews.submit_review(c, server_pub, a["agent_id"], e["payload"],
                                                                       env.params), env.params)
        except registry.SignedCallRejected:
            continue   # e.g. the reviewer was paused after the run; its receipt stays unused
