"""POST /discover over the real API: signed + permissioned, full rationale, independence, breaker, probation."""

import json
import statistics
import time

from app import db, trust

TEAM = {"Atlas-Researcher": "research", "Quill-Author": "author", "Vera-Verifier": "verify"}


def _new_run(ctx, stakes="standard"):
    import secrets
    run_id = secrets.token_hex(8)
    c = ctx.conn()
    with db.transaction(c):
        c.execute("INSERT INTO runs (run_id, topic, stakes, status, created_at) VALUES (?, 'topic', ?, 'running', 'now')", (run_id, stakes))
    c.close()
    return run_id


def _cands(resp):
    return {c["name"]: c for c in resp.json()["candidates"]}


def test_discover_needs_a_signed_envelope_and_permission(ctx):
    ctx.register("NoDiscovery", permissions=["task:execute"])
    assert ctx.discover("NoDiscovery", "author").status_code == 403
    forged = ctx.envelope("Quill-Author", {"action": "discover", "capability": "verify"},
                          sender=ctx.agent_id("Atlas-Researcher"))
    assert ctx.client.post("/discover", json=forged).status_code == 401
    bid = ctx.envelope("Atlas-Researcher", {"action": "bid", "capability": "author"})
    assert ctx.client.post("/discover", json=bid).status_code == 400   # a signed bid is not a discovery request


def test_discover_returns_every_candidate_with_parts_and_reasons(ctx):
    r = ctx.discover("Atlas-Researcher", "author")
    assert r.status_code == 200
    body, c = r.json(), _cands(r)
    assert len(c) == 4 and body["mode"] == "standard"
    assert body["selected"] in {ctx.agent_id("Quill-Author"), ctx.agent_id("Juno-Backup")}
    assert c["Vera-Verifier"]["reasons"] == ["lacks capability author"]
    assert c["Atlas-Researcher"]["reasons"] == ["lacks capability author", "already in this run"]
    for x in c.values():
        assert set(x["parts"]) == {"T", "E", "R", "S"} and (x["eligible"] or x["reasons"])
    [ev] = ctx.events("DISCOVERY")
    assert ev["actor_id"] == ctx.agent_id("Atlas-Researcher") and ev["body"]["selected"] == body["selected"]
    row = ctx.conn().execute("SELECT inputs_json, rationale_json FROM discoveries").fetchone()
    assert len(json.loads(row[0])["candidates"]) == 4 and json.loads(row[1])["selected"] == body["selected"]


def test_unknown_capability_or_run(ctx):
    assert ctx.discover("Atlas-Researcher", "hacking").status_code == 422
    assert ctx.discover("Atlas-Researcher", "author", run_id="nope").status_code == 404


def test_verifier_independence_from_the_author(ctx):
    ctx.register("Quill-Twin-Verifier", owner="owner:quill-press", capabilities=["verify"])
    run_id = _new_run(ctx)
    r = ctx.discover("Quill-Author", "verify", run_id)
    c = _cands(r)
    assert c["Quill-Twin-Verifier"]["reasons"] == ["shares owner owner:quill-press with an agent in this run"]
    assert r.json()["selected"] != ctx.agent_id("Quill-Twin-Verifier")


def test_circuit_breaker_excludes_tripped_agents(ctx):
    c, params = ctx.conn(), ctx.app.state.params
    juno = ctx.agent_id("Juno-Backup")
    with db.transaction(c):
        assert trust.record_attempt(c, juno, "crashed", params)["breaker_open"] is False
    assert _cands(ctx.discover("Atlas-Researcher", "author"))["Juno-Backup"]["eligible"]
    with db.transaction(c):
        assert trust.record_attempt(c, juno, "timeout", params)["breaker_open"] is True
    assert _cands(ctx.discover("Atlas-Researcher", "author"))["Juno-Backup"]["reasons"] == ["circuit breaker open"]
    assert len(ctx.events("BREAKER_OPENED")) == 1
    with db.transaction(c):   # bad work is penalised, not a breaker failure
        trust.record_attempt(c, ctx.agent_id("Quill-Author"), "rejected", params)
        trust.record_attempt(c, ctx.agent_id("Quill-Author"), "rejected", params)
    assert _cands(ctx.discover("Atlas-Researcher", "author"))["Quill-Author"]["eligible"]
    with db.transaction(c):   # after the cooldown, one success closes it
        trust.record_attempt(c, juno, "accepted", params, now_s=time.time() + 120)
    c.close()
    assert _cands(ctx.discover("Atlas-Researcher", "author"))["Juno-Backup"]["eligible"]


def test_probation_run_gives_one_step_to_a_newcomer_then_standard(ctx):
    ctx.complete_run(TEAM)
    ctx.complete_run(TEAM)
    ctx.register("Nova-Author", owner="owner:nova", capabilities=["author"])
    standard = ctx.discover("Atlas-Researcher", "author", _new_run(ctx))
    assert standard.json()["selected"] == ctx.agent_id("Quill-Author")

    run_id = _new_run(ctx, "probation")
    first = ctx.discover("Atlas-Researcher", "author", run_id).json()
    assert first["mode"] == "probation" and first["selected"] == ctx.agent_id("Nova-Author")
    # Nova fails; failover in the same run is standard and goes to the proven agent, never another newcomer.
    c = ctx.conn()
    with db.transaction(c):
        trust.record_attempt(c, ctx.agent_id("Nova-Author"), "rejected", ctx.app.state.params, run_id=run_id)
    c.close()
    ctx.register("Other-Newbie", owner="owner:other", capabilities=["author"])
    failover = ctx.discover("Atlas-Researcher", "author", run_id).json()
    assert failover["mode"] == "standard" and failover["selected"] == ctx.agent_id("Quill-Author")
    assert _cands_from(failover)["Nova-Author"]["reasons"] == ["already in this run"]


def _cands_from(body):
    return {c["name"]: c for c in body["candidates"]}


def test_newcomer_takes_over_after_three_probation_tasks(ctx):
    """The HLD handover table, through the real routes and database."""
    ctx.complete_run(TEAM)
    ctx.complete_run(TEAM)
    ctx.register("Nova-Author", owner="owner:nova", capabilities=["author"])
    expected = [(0.700, 0.375), (0.644, 0.556), (0.617, 0.617), (0.600, 0.657)]
    for n, (quill, nova) in enumerate(expected):
        c = _cands(ctx.discover("Atlas-Researcher", "author"))
        assert (round(c["Quill-Author"]["score"], 3), round(c["Nova-Author"]["score"], 3)) == (quill, nova), n
        if n < 3:
            ctx.complete_run({"Atlas-Researcher": "research", "Nova-Author": "author", "Vera-Verifier": "verify"},
                             stakes="probation")
    assert ctx.discover("Atlas-Researcher", "author").json()["selected"] == ctx.agent_id("Nova-Author")


def test_measured_discovery_latency_with_50_agents(ctx):
    for i in range(46):
        ctx.register(f"Load-{i:02d}", owner=f"owner:load{i}", capabilities=["author"])
    ctx.complete_run(TEAM)
    server, total = [], []
    for _ in range(60):
        t0 = time.perf_counter()
        r = ctx.discover("Atlas-Researcher", "author")
        total.append((time.perf_counter() - t0) * 1000)
        server.append(r.json()["latency_ms"])
    assert len(r.json()["candidates"]) == 50
    server.sort(); total.sort()
    p95 = lambda xs: xs[int(0.95 * len(xs)) - 1]
    print(f"\n/discover, 50 agents, n=60: scoring p50={statistics.median(server):.2f} ms p95={p95(server):.2f} ms; "
          f"full request p50={statistics.median(total):.2f} ms p95={p95(total):.2f} ms")
    assert p95(server) < 50
