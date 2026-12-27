"""Operator boundary: agents get 403 on operator routes, missing tokens get 401, all audited."""

ROUTE = "/reputation/adjust"
BODY = {"agent_id": "x", "delta": 1}


def test_researcher_with_signed_envelope_gets_403(ctx):
    env = ctx.envelope("Atlas-Researcher", {"action": "bid", **BODY})
    r = ctx.client.post(ROUTE, json=env)
    assert r.status_code == 403
    ev = ctx.events("SECURITY_VIOLATION")[-1]
    assert ev["actor_id"] == ctx.agent_id("Atlas-Researcher")  # signature proves it was Atlas
    assert ev["body"]["route"] == "POST /reputation/adjust" and r.json()["detail"]["audit_seq"] == ev["seq"]


def test_agent_envelope_is_403_even_with_a_valid_token(ctx):
    env = ctx.envelope("Atlas-Researcher", {"action": "bid"})
    assert ctx.client.post(ROUTE, json=env, headers={"X-Operator-Token": ctx.token}).status_code == 403


def test_forged_envelope_is_403_but_not_attributed(ctx):
    env = ctx.envelope("Quill-Author", {"action": "bid"}, sender=ctx.agent_id("Atlas-Researcher"))
    assert ctx.client.post(ROUTE, json=env).status_code == 403
    ev = ctx.events("SECURITY_VIOLATION")[-1]
    assert ev["actor_id"] is None and ev["body"]["claimed_sender"] == ctx.agent_id("Atlas-Researcher")


def test_agent_id_header_is_403(ctx):
    r = ctx.client.post(ROUTE, json=BODY, headers={"X-Agent-Id": ctx.agent_id("Atlas-Researcher"),
                                                   "X-Operator-Token": ctx.token})
    assert r.status_code == 403


def test_missing_or_wrong_token_is_401_and_logged(ctx):
    assert ctx.client.post(ROUTE, json=BODY).status_code == 401
    assert ctx.events("SECURITY_VIOLATION")[-1]["body"]["reason"] == "missing operator token"
    assert ctx.client.post(ROUTE, json=BODY, headers={"X-Operator-Token": "guess"}).status_code == 401
    assert ctx.events("SECURITY_VIOLATION")[-1]["body"]["reason"] == "wrong operator token"


def test_operator_passes_the_boundary(ctx):
    r = ctx.client.post(ROUTE, json=BODY, headers={"X-Operator-Token": ctx.token})
    assert r.status_code == 501  # boundary is real now; the reputation math lands in Section 2
    assert ctx.events("SECURITY_VIOLATION") == []


def test_token_file_matches_and_tamper_shows_in_verify(ctx):
    assert (ctx.data_dir / "operator_token").read_text() == ctx.token
    ctx.client.post(ROUTE, json=BODY)
    c = ctx.conn()
    c.execute("UPDATE audit_events SET body_json = '{}' WHERE seq = 2")
    c.close()
    report = ctx.client.get("/audit/verify").json()
    assert report["ok"] is False and report["broken_at_seq"] == 2
