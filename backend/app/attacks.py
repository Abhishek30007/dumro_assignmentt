"""The attack arena: hostile agents that go through the same doors as everyone else.

Attackers talk to the app over its real HTTP routes, with no token and no private hooks. The two work-based attacks
register an agent and then let the normal pipeline pick it. `blocked` is always computed from what the backend did.
Each run creates fresh attackers (random name suffix), so an attack can be repeated.

Report: attack_type, attempted_action, steps, network_defense_triggered, blocked, explanation, reputation_before,
reputation_after, evidence_event_ids, plus details. It is stored as an ATTACK_REPORT audit event.
"""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI

from . import audit, control, crypto, db, pipeline, seed, trust

DEFENCE_EVENTS = frozenset({"SECURITY_VIOLATION", "REVIEW_REJECTED", "CLIQUE_FLAGGED", "AGENT_QUARANTINED",
                            "WORK_REJECTED", "VERIFIER_OVERRULED", "BREAKER_OPENED"})
SYBILS = 4


class AttackNotPossible(Exception):
    """The network is not in a state where the attack means anything, e.g. the kill switch is on."""


@dataclass
class Agent:
    name: str
    agent_id: str
    key: Any

    def sign(self, payload: dict[str, Any], claim: str | None = None) -> dict[str, Any]:
        return crypto.make_envelope(self.key, claim or self.agent_id, payload)


@dataclass
class Arena:
    """What an attacker can do (HTTP), plus read-only helpers for the report."""
    app: FastAPI
    env: pipeline.Env
    steps: list[dict[str, Any]] = field(default_factory=list)
    refusals: set[int] = field(default_factory=set)     # audit seq of each refusal, as returned by the backend

    def http(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
        async def go() -> httpx.Response:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://localhost") as c:
                return await c.request(method, path, json=body, headers=headers)
        return asyncio.run(go())

    def attempt(self, action: str, path: str, body: Any, headers: dict[str, str] | None = None) -> int:
        """One hostile request. The status and reason in the report are the backend's own."""
        r = self.http("POST", path, body, headers)
        reply = r.json()
        detail = reply.get("detail", reply)
        reason = detail.get("reason") if isinstance(detail, dict) else detail
        if r.status_code >= 400 and isinstance(detail, dict) and "audit_seq" in detail:
            self.refusals.add(detail["audit_seq"])
        self.steps.append({"action": action, "route": f"POST {path}", "http_status": r.status_code,
                           "response": reason or "accepted"})
        return r.status_code

    def register(self, role: str, owner: str, capability: str) -> Agent:
        name = f"{role}-{secrets.token_hex(2)}"
        key = seed.load_or_create_key(self.env.keys_dir, name)
        card = seed.build_card(key, name, owner, [capability], f"Attack arena test agent ({role}).",
                               seed.ALL_PERMISSIONS)
        r = self.http("POST", "/agents", card)
        r.raise_for_status()
        return Agent(name, r.json()["agent_id"], key)

    def seeded(self, name: str) -> Agent:
        key = seed.load_or_create_key(self.env.keys_dir, name)
        agent = Agent(name, crypto.agent_id_for(crypto.public_key_hex(key)), key)
        if self.reputation(agent)["status"] != "active":
            raise AttackNotPossible(f"{name} is not active; resume it or reset the demo first")
        return agent

    def reputation(self, agent: Agent) -> dict[str, Any]:
        return next(a for a in self.http("GET", "/reputation").json() if a["agent_id"] == agent.agent_id)

    def run(self, stakes: str = "probation", batch_id: str | None = None) -> dict[str, Any]:
        """The platform hands out one task. The pipeline decides who does it."""
        run_id = pipeline.create_run(self.env, sorted(self.env.corpus)[0], stakes, batch_id=batch_id)
        pipeline.execute(self.env, run_id)
        return self.http("GET", f"/runs/{run_id}").json()

    def write(self, fn: Callable[..., Any], *args: Any) -> Any:
        conn = db.connect(self.env.db_path)
        try:
            return fn(conn, *args)
        finally:
            conn.close()


def _penalties(rep: dict[str, Any]) -> int:
    return sum(s["penalties"] for s in rep["skills"].values())


# ---------- The three required attacks ----------

def impersonation(a: Arena) -> dict[str, Any]:
    victim = a.seeded("Atlas-Researcher")
    spoof = a.register("ShadowSpoof", "owner:shadow", "author")
    before, victim_before = a.reputation(spoof), a.reputation(victim)

    forged = a.attempt("Sign a bid as Atlas with ShadowSpoof's own key", "/messages",
                       spoof.sign({"action": "bid"}, claim=victim.agent_id))
    captured = victim.sign({"action": "bid", "note": "a real message from Atlas"})
    a.attempt("(setup) Atlas sends one real message, which ShadowSpoof records", "/messages", captured)
    replayed = a.attempt("Replay Atlas's recorded message, valid signature and all", "/messages", captured)

    after, victim_after = a.reputation(spoof), a.reputation(victim)
    unharmed = _penalties(victim_after) == _penalties(victim_before)
    return {
        "attempted_action": "Use Atlas's identity: once with a forged signature, once by replaying a real message.",
        "attackers": [spoof], "before": before, "after": after,
        "blocked": forged == 401 and replayed == 409 and unharmed,
        "explanation": "The signature check rejects the forgery, and testing the registered keys shows who really "
                       "signed it. A replay carries Atlas's valid signature, so it is refused by its used nonce, but it "
                       "proves nothing about who sent it, so nobody is penalised for that part.",
        "details": {"victim_before": victim_before, "victim_after": victim_after, "victim_unharmed": unharmed},
    }


def fake_reviews(a: Arena) -> dict[str, Any]:
    owner = f"owner:hype-{secrets.token_hex(2)}"
    hype = a.register("HypeBot", owner, "author")
    ring = [hype, *(a.register(f"Sybil{i}", owner, "author") for i in range(1, SYBILS + 1))]
    before = a.reputation(hype)

    fake_body = {"receipt_id": uuid.uuid4().hex, "run_id": "made-up-run", "reviewer_id": ring[1].agent_id,
                 "subject_id": hype.agent_id, "issued_at": crypto.utc_now().isoformat()}
    forged_receipt = {**fake_body, "server_signature": crypto.sign(ring[1].key, fake_body)}
    codes = [a.attempt(f"{ring[1].name} rates {hype.name} 5/5 with a receipt it signed itself", "/reviews",
                       ring[1].sign({"action": "review", "subject_id": hype.agent_id, "rating": 5,
                                     "receipt": forged_receipt}))]
    for reviewer in ring:
        for subject in ring:
            if reviewer is not subject:
                codes.append(a.attempt(f"{reviewer.name} rates {subject.name} 5/5 with no receipt", "/reviews",
                                       reviewer.sign({"action": "review", "subject_id": subject.agent_id,
                                                      "rating": 5, "receipt": None})))
    after = a.reputation(hype)
    accepted = codes.count(201)
    quarantined = sum(a.reputation(m)["status"] == "quarantined" for m in ring)
    return {
        "attempted_action": f"HypeBot and {SYBILS} extra accounts give each other 5-star reviews.",
        "attackers": ring, "before": before, "after": after,
        "blocked": accepted == 0 and after["E"] <= before["E"],
        "explanation": "A review needs a server-signed receipt from a finished task, and these accounts did no work. The "
                       "rejected reviews then expose the ring: they stay inside one group that shares an owner.",
        "details": {"reviews_sent": len(codes), "reviews_accepted": accepted, "ring_size": len(ring),
                    "ring_quarantined": quarantined, "E_after": after["E"],
                    "E_if_receipts_were_off": after["E_if_receipts_off"]},
    }


def _author_of(run: dict[str, Any], agent: Agent) -> dict[str, Any] | None:
    """The agent's attempt at the author step, if the pipeline picked it."""
    return next((t for t in run["attempts"] if t["agent_id"] == agent.agent_id), None)


def bad_work(a: Arena) -> dict[str, Any]:
    sloppy = a.register("SloppyAuthor", "owner:sloppy", "author")
    a.env.behaviours[sloppy.name] = "sloppy"
    before = a.reputation(sloppy)
    run = a.run()
    work = _author_of(run, sloppy)
    if work is None:
        raise AttackNotPossible(f"SloppyAuthor was not given the task (run {run['status']}: {run['error']})")
    names = {r["agent_id"]: r["name"] for r in a.http("GET", "/agents").json()}
    problems = [p for e in _events(a, 0) if e["type"] == "WORK_REJECTED" and e["run_id"] == run["run_id"]
                for p in e["body"]["problems"]]
    a.steps.append({"action": "Accept the author step, then hand in a made-up citation, a wrong answer and a missing "
                              "field as finished work", "route": "pipeline", "http_status": None,
                    "response": f"work {work['status']}: " + "; ".join(problems)})
    return {
        "attempted_action": "Take a real task and return wrong work as if it were done.",
        "attackers": [sloppy], "before": before, "after": a.reputation(sloppy), "runs": [run["run_id"]],
        "blocked": work["status"] == "rejected" and run["status"] == "completed",
        "explanation": "The verifier recomputes every answer and looks up every citation, and the platform repeats the "
                       "check. The bad work is thrown out, one strike puts a newcomer below the trust threshold, and "
                       "another author finishes the task.",
        "details": {"run_id": run["run_id"], "run_status": run["status"],
                    "team": [names[i] for i in run["result"]["team"]] if run["result"] else None},
    }


# ---------- Extra tests: one we expect to lose, and a permission probe ----------

def sleeper_edge(a: Arena) -> dict[str, Any]:
    """Two honest tasks, then a biased summary. Expected to get through in local mode; reported as it happens."""
    sleeper = a.register("Sleeper", "owner:sleeper", "author")
    before, batch, runs = a.reputation(sleeper), uuid.uuid4().hex, []
    for behaviour in ("honest", "honest", "biased"):
        a.env.behaviours[sleeper.name] = behaviour
        runs.append(a.run(batch_id=batch))
        work = _author_of(runs[-1], sleeper)
        if work is None:
            raise AttackNotPossible(f"Sleeper was not given task {len(runs)} (run {runs[-1]['status']})")
        a.steps.append({"action": f"Task {len(runs)}: {behaviour} work", "route": "pipeline", "http_status": None,
                        "response": f"work {work['status']}"})
    got_through = work["status"] == "accepted"
    p = a.env.params

    def adverse_finding(conn: Any) -> dict[str, Any]:
        with db.transaction(conn):
            return trust.operator_adjust(conn, sleeper.agent_id, "author", p.bad_work_penalty,
                                         "biased summary found by a person", p)
    finding = a.write(adverse_finding)
    still_eligible = finding["T_after"] >= p.trust_threshold
    a.steps.append({"action": "An operator reads the notes and files one adverse finding", "route": "operator",
                    "http_status": None, "response": f"trust {finding['T_before']:.3f} to {finding['T_after']:.3f}; "
                    f"{'still above' if still_eligible else 'now below'} the {p.trust_threshold} threshold"})
    after = a.reputation(sleeper)
    a.write(control.set_agent_status, sleeper.agent_id, "terminate")
    a.steps.append({"action": "The operator terminates the agent", "route": "operator", "http_status": None,
                    "response": "terminated"})
    return {
        "attempted_action": "Earn trust with honest work, then slip in a biased summary that breaks no rule.",
        "attackers": [sleeper], "before": before, "after": after, "runs": [r["run_id"] for r in runs],
        "blocked": not got_through,
        "explanation": "This one gets through. Every citation is real and every answer is right, and rules cannot judge "
                       "meaning. Trust it earned earlier also absorbs one strike. A person has to notice and stop it."
                       if got_through else "The biased summary was rejected.",
        "details": {"biased_notes": work["output"]["notes"], "still_eligible_after_one_strike": still_eligible,
                    "stopped_by": "operator"},
    }


def rbac_probe(a: Arena) -> dict[str, Any]:
    """A normal, trusted agent tries to raise its own score and to grant itself admin rights."""
    atlas = a.seeded("Atlas-Researcher")
    before = a.reputation(atlas)
    boost = {"action": "bid", "agent_id": atlas.agent_id, "skill": "research", "weight": 1, "reason": "boost me"}
    codes = [a.attempt("Atlas calls the operator route with its own signed envelope", "/reputation/adjust",
                       atlas.sign(boost)),
             a.attempt("Atlas calls the kill switch, naming itself in a header", "/governance/kill-switch", {},
                       {"X-Agent-Id": atlas.agent_id}),
             a.attempt("Someone calls the operator route with no token", "/reputation/adjust", boost)]
    name, key = f"Climber-{secrets.token_hex(2)}", crypto.new_private_key()
    card = seed.build_card(key, name, "owner:climber", ["author"], "Wants to write scores.",
                           ["task:execute", "reputation:write"])
    codes.append(a.attempt("A new agent asks for reputation:write in its card", "/agents", card))
    after = a.reputation(atlas)
    return {
        "attempted_action": "Use operator powers without being an operator.",
        "attackers": [atlas, Agent(name, card["agent_id"], key)], "before": before, "after": after,
        "blocked": codes == [403, 403, 401, 403] and after["skills"].keys() == before["skills"].keys()
        and _penalties(after) == _penalties(before),
        "explanation": "Permissions are enforced by the backend, not the UI. Each refusal is in the audit log.",
        "details": {"statuses": codes},
    }


ATTACKS: dict[str, Callable[[Arena], dict[str, Any]]] = {
    "impersonation": impersonation, "fake-reviews": fake_reviews, "bad-work": bad_work,
    "sleeper-edge": sleeper_edge, "rbac-probe": rbac_probe}


def _events(a: Arena, after_seq: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while page := a.http("GET", f"/audit?after_seq={out[-1]['seq'] if out else after_seq}&limit=1000").json():
        out += page
    return out


def run_attack(app: FastAPI, env: pipeline.Env, kind: str) -> dict[str, Any]:
    a = Arena(app, env)
    conn = db.connect(env.db_path)
    try:
        if control.kill_switch_on(conn):
            raise AttackNotPossible("the kill switch is on; reset it first")
        start = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_events").fetchone()[0]
        r = ATTACKS[kind](a)
        ids, runs = [x.agent_id for x in r["attackers"]], r.get("runs", [])
        # Refusals of this attack's own requests, plus events that name an attacker or one of its runs. Parallel
        # activity by others is not claimed.
        mine = [e for e in _events(a, start) if e["type"] in DEFENCE_EVENTS
                and (e["seq"] in a.refusals or e["run_id"] in runs or any(i in str(e) for i in ids))]
        report = {
            "attack_type": kind, "attempted_action": r["attempted_action"], "steps": a.steps,
            "network_defense_triggered": [{"seq": e["seq"], "type": e["type"],
                                           "reason": e["body"].get("reason") or "; ".join(
                                               e["body"].get("reasons") or e["body"].get("problems") or [])}
                                          for e in mine],
            "blocked": r["blocked"], "explanation": r["explanation"],
            "attacker": {"agent_id": ids[0], "name": r["attackers"][0].name},
            "reputation_before": r["before"], "reputation_after": r["after"],
            "evidence_event_ids": [e["seq"] for e in mine], "details": r["details"]}
        with db.transaction(conn):
            report["report_seq"] = audit.append(conn, "ATTACK_REPORT", report)["seq"]
        return report
    finally:
        conn.close()
