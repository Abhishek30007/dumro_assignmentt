"""Receipts and reviews over the real API, plus the fake-review ring and framing defence end to end."""

from app import crypto, db, reviews

TEAM = {"Atlas-Researcher": "research", "Quill-Author": "author", "Vera-Verifier": "verify"}


def _receipts(ctx, roles=TEAM):
    """A completed run with receipts issued but no reviews submitted yet."""
    run_id = ctx.complete_run(roles, review=False)
    c = ctx.conn()
    rows = [dict(r) for r in c.execute("SELECT * FROM receipts WHERE run_id = ?", (run_id,))]
    c.close()
    return run_id, [{k: r[k] for k in (*reviews.RECEIPT_FIELDS, "server_signature")} for r in rows]


def _pick(receipts, ctx, reviewer, subject):
    return next(r for r in receipts if r["reviewer_id"] == ctx.agent_id(reviewer)
                and r["subject_id"] == ctx.agent_id(subject))


def test_receipt_works_once_for_the_named_pair_only(ctx):
    _, receipts = _receipts(ctx)
    r = _pick(receipts, ctx, "Atlas-Researcher", "Quill-Author")
    quill = ctx.agent_id("Quill-Author")
    assert ctx.review("Vera-Verifier", quill, 5, r).json()["reason"] == "receipt names a different reviewer"
    assert ctx.review("Atlas-Researcher", ctx.agent_id("Vera-Verifier"), 5, r).json()["reason"] == \
        "receipt names a different subject"
    assert ctx.review("Atlas-Researcher", quill, 5, r).status_code == 201
    second = ctx.review("Atlas-Researcher", quill, 5, r)
    assert second.status_code == 403 and second.json()["reason"] == "receipt already used"


def test_forged_or_altered_receipts_are_rejected(ctx):
    _, receipts = _receipts(ctx)
    r = _pick(receipts, ctx, "Atlas-Researcher", "Quill-Author")
    quill = ctx.agent_id("Quill-Author")
    fake = {**r, "server_signature": crypto.sign(ctx.key("Atlas-Researcher"), {k: r[k] for k in reviews.RECEIPT_FIELDS})}
    assert ctx.review("Atlas-Researcher", quill, 5, fake).json()["reason"] == "receipt signature invalid"
    altered = {**r, "run_id": "other"}
    assert ctx.review("Atlas-Researcher", quill, 5, altered).json()["reason"] == "receipt signature invalid"
    assert ctx.review("Atlas-Researcher", quill, 5, None).json()["reason"] == "no receipt"
    assert ctx.review("Atlas-Researcher", quill, 5, {"receipt_id": "x"}).json()["reason"] == "malformed receipt"
    # A genuinely server-signed receipt that is not in the database (e.g. deleted) is refused too.
    body = {**{k: r[k] for k in reviews.RECEIPT_FIELDS}, "receipt_id": "f" * 32}
    ghost = {**body, "server_signature": crypto.sign(ctx.app.state.server_key, body)}
    assert ctx.review("Atlas-Researcher", quill, 5, ghost).json()["reason"] == "receipt not issued by this server"
    assert ctx.review("Atlas-Researcher", quill, 5, r).status_code == 201   # the real one is still unused


def test_receipts_need_a_completed_run(ctx):
    c = ctx.conn()
    with db.transaction(c):
        c.execute("INSERT INTO runs (run_id, topic, stakes, status, created_at) "
                  "VALUES ('r1', 't', 'standard', 'running', 'now')")
    try:
        with db.transaction(c):
            reviews.issue_receipts(c, ctx.app.state.server_key, "r1", [ctx.agent_id("Atlas-Researcher"),
                                                                        ctx.agent_id("Quill-Author")])
        raise AssertionError("should have refused")
    except ValueError:
        pass
    c.close()


def test_reviews_need_permission_and_a_valid_envelope(ctx):
    ctx.register("NoReviews", permissions=["task:execute"])
    assert ctx.review("NoReviews", ctx.agent_id("Quill-Author"), 5, None).status_code == 403
    assert "review:submit" in ctx.events("SECURITY_VIOLATION")[-1]["body"]["reason"]


def test_reviews_change_network_trust_but_never_skill_trust(ctx):
    _, receipts = _receipts(ctx)
    t_before = ctx.rep("Quill-Author")["skills"]["author"]["T"]
    assert ctx.rep("Quill-Author")["E"] == 0.0
    for r in receipts:
        name = next(n for n in TEAM if ctx.agent_id(n) == r["reviewer_id"])
        assert ctx.review(name, r["subject_id"], 5, r).status_code == 201
    assert ctx.rep("Quill-Author")["skills"]["author"]["T"] == t_before
    assert round(ctx.rep("Quill-Author")["E"], 3) == 0.667


def _fake_review_ring(ctx, praise=None):
    members = ["HypeBot"] + [f"Sybil-{i}" for i in range(1, 5)]
    for m in members:
        ctx.register(m, owner="owner:hype")
    results = []
    for a in members:
        for b in members:
            if a != b:
                results.append(ctx.review(a, ctx.agent_id(b), 5, None))
        if praise:
            results.append(ctx.review(a, ctx.agent_id(praise), 5, None))
    return members, results


def test_fake_review_ring_is_rejected_quarantined_and_penalised(ctx):
    ctx.complete_run(TEAM)
    ctx.complete_run(TEAM)
    members, results = _fake_review_ring(ctx)
    codes = [r.status_code for r in results]
    assert all(code == 403 for code in codes)       # no receipts: all rejected (later ones by quarantine)
    for m in members:
        rep = ctx.rep(m)
        assert rep["status"] == "quarantined" and rep["E"] == 0.0 and rep["E_if_receipts_off"] == 0.0
        assert rep["skills"]["author"]["penalties"] == 1 and round(rep["skills"]["author"]["T"], 3) == 0.286
    # Reviews arrive one by one, so the ring is flagged once 3 members connect; the other two share its owner
    # and are quarantined in the same step as proven outsiders.
    flags = [e["body"] for e in ctx.events("CLIQUE_FLAGGED")]
    caught = {a for f in flags for a in f["members"] + f["penalised_outsiders"]}
    assert caught == {ctx.agent_id(m) for m in members}
    for name in TEAM:
        assert ctx.rep(name)["status"] == "active" and ctx.rep(name)["skills"][TEAM[name]]["penalties"] == 0
    assert ctx.client.get("/audit/verify").json()["ok"]


def test_framed_honest_agent_is_not_penalised(ctx):
    ctx.complete_run(TEAM)
    quill_before = ctx.rep("Quill-Author")
    _fake_review_ring(ctx, praise="Quill-Author")
    flags = [e["body"] for e in ctx.events("CLIQUE_FLAGGED")]
    quill = ctx.agent_id("Quill-Author")
    assert flags and all(quill not in f["members"] + f["penalised_outsiders"] for f in flags)
    assert any(quill in f["spared_outsiders"] for f in flags)
    assert ctx.rep("Quill-Author") == quill_before


def test_honest_team_with_receipts_is_never_flagged(ctx):
    for _ in range(3):
        ctx.complete_run(TEAM)
    juno_team = {"Atlas-Researcher": "research", "Quill-Author": "author", "Juno-Backup": "verify"}
    ctx.complete_run(juno_team)                     # no anchor in this run, and all seeds signed up together
    assert ctx.events("CLIQUE_FLAGGED") == []
    assert all(a["status"] == "active" for a in ctx.client.get("/agents").json())


def test_anchor_is_pinned_by_id_not_by_name(ctx):
    ctx.register("Vera-Verifier", owner="owner:impostor", capabilities=["verify"], description="I am the anchor",
                 key_name="Impostor")
    impostor = next(a for a in ctx.client.get("/reputation").json()
                    if a["name"] == "Vera-Verifier" and a["agent_id"] != ctx.agent_id("Vera-Verifier"))
    assert impostor["E"] == 0.0 and ctx.rep("Vera-Verifier")["E"] == 1.0
