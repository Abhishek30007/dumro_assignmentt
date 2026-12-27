"""Signed envelopes on POST /messages: every rejection path, nonce handling, attribution, latency."""

import statistics
import time
from datetime import timedelta

from app import crypto, db

BID = {"action": "bid", "task": "t1"}


def _post(ctx, env):
    return ctx.client.post("/messages", json=env)


def _last_violation(ctx):
    return ctx.events("SECURITY_VIOLATION")[-1]


def test_valid_message_is_accepted_and_logged(ctx):
    r = _post(ctx, ctx.envelope("Atlas-Researcher", BID))
    assert r.status_code == 200 and r.json()["accepted"]
    ev = ctx.events("MESSAGE_ACCEPTED")[-1]
    assert ev["actor_id"] == ctx.agent_id("Atlas-Researcher") and ev["body"]["payload"] == BID


def test_changed_payload_is_401_and_logged(ctx):
    env = ctx.envelope("Atlas-Researcher", BID)
    env["payload"] = {**BID, "task": "t2"}
    assert _post(ctx, env).status_code == 401
    ev = _last_violation(ctx)
    assert ev["body"]["reason"] == "bad signature" and ev["actor_id"] is None


def test_impersonation_is_401_and_attributed_to_the_real_signer(ctx):
    ctx.register("ShadowSpoof", owner="owner:shadow")
    atlas = ctx.agent_id("Atlas-Researcher")
    env = ctx.envelope("ShadowSpoof", BID, sender=atlas)  # Shadow's key, Atlas's name
    assert _post(ctx, env).status_code == 401
    ev = _last_violation(ctx)
    assert ev["body"]["claimed_sender"] == atlas
    assert ev["body"]["attributed_signer"] == ev["actor_id"] == ctx.agent_id("ShadowSpoof")


def test_forgery_penalises_the_real_signer_and_not_the_victim(ctx):
    ctx.register("ShadowSpoof", owner="owner:shadow", capabilities=["research"])
    atlas_before = ctx.rep("Atlas-Researcher")
    env = ctx.envelope("ShadowSpoof", BID, sender=ctx.agent_id("Atlas-Researcher"))
    assert _post(ctx, env).status_code == 401
    shadow = ctx.rep("ShadowSpoof")["skills"]["research"]
    assert shadow["penalties"] == 1 and round(shadow["T"], 3) == 0.286
    assert ctx.rep("Atlas-Researcher") == atlas_before
    ev = ctx.events("EVIDENCE_ADDED")[-1]
    assert ev["body"]["agent_id"] == ctx.agent_id("ShadowSpoof") and "forged" in ev["body"]["reason"]


def test_plain_tampering_penalises_nobody(ctx):
    env = ctx.envelope("Atlas-Researcher", BID)
    env["payload"] = {**BID, "task": "t9"}
    assert _post(ctx, env).status_code == 401
    assert ctx.events("EVIDENCE_ADDED") == []


def test_stale_and_future_timestamps_are_401(ctx):
    now = crypto.utc_now()
    for delta in (timedelta(seconds=-61), timedelta(seconds=61)):
        assert _post(ctx, ctx.envelope("Atlas-Researcher", BID, now=now + delta)).status_code == 401
        assert "window" in _last_violation(ctx)["body"]["reason"]


def test_replay_is_409_and_not_attributed(ctx):
    env = ctx.envelope("Atlas-Researcher", BID)
    assert _post(ctx, env).status_code == 200
    assert _post(ctx, env).status_code == 409
    ev = _last_violation(ctx)
    assert "replay" in ev["body"]["reason"] and ev["actor_id"] is None


def test_forgery_does_not_burn_the_victims_nonce(ctx):
    ctx.register("ShadowSpoof", owner="owner:shadow")
    nonce = "ab" * 16
    forged = ctx.envelope("ShadowSpoof", BID, sender=ctx.agent_id("Atlas-Researcher"), nonce=nonce)
    assert _post(ctx, forged).status_code == 401
    genuine = ctx.envelope("Atlas-Researcher", BID, nonce=nonce)
    assert _post(ctx, genuine).status_code == 200


def test_wrong_route_action_is_400_and_does_not_burn_the_nonce(ctx):
    nonce = "cd" * 16
    review = ctx.envelope("Atlas-Researcher", {"action": "review", "rating": 5}, nonce=nonce)
    assert _post(ctx, review).status_code == 400
    c = ctx.conn()
    assert c.execute("SELECT COUNT(*) FROM nonces WHERE nonce = ?", (nonce,)).fetchone()[0] == 0
    c.close()


def test_unknown_sender_is_401(ctx):
    env = crypto.make_envelope(crypto.new_private_key(), "did:agent:ffffffffffffffff", BID)
    assert _post(ctx, env).status_code == 401
    assert _last_violation(ctx)["body"]["reason"] == "unknown sender"


def test_status_checks_keep_the_nonce(ctx):
    for status, code in (("paused", 423), ("terminated", 403), ("quarantined", 403)):
        ctx.set_status("Quill-Author", status)
        env = ctx.envelope("Quill-Author", BID)
        assert _post(ctx, env).status_code == code, status
        ev = _last_violation(ctx)
        assert ev["actor_id"] == ctx.agent_id("Quill-Author")
        ctx.set_status("Quill-Author", "active")
        assert _post(ctx, env).status_code == 409, "the rejected message's nonce must stay used"


def test_kill_switch_is_423(ctx):
    c = ctx.conn()
    with db.transaction(c):
        c.execute("INSERT INTO system_state (key, value) VALUES ('kill_switch', 'on')")
    c.close()
    assert _post(ctx, ctx.envelope("Atlas-Researcher", BID)).status_code == 423
    assert _last_violation(ctx)["body"]["reason"] == "kill switch is on"


def test_missing_permission_is_403(ctx):
    ctx.register("ReadOnly", permissions=["corpus:read"])
    assert _post(ctx, ctx.envelope("ReadOnly", {"action": "read_corpus"})).status_code == 200
    assert _post(ctx, ctx.envelope("ReadOnly", BID)).status_code == 403
    assert "task:execute" in _last_violation(ctx)["body"]["reason"]


def test_malformed_envelope_is_422(ctx):
    env = ctx.envelope("Atlas-Researcher", BID)
    assert _post(ctx, {**env, "extra": 1}).status_code == 422
    assert _post(ctx, {**env, "signature": "xyz"}).status_code == 422
    assert _post(ctx, {**env, "payload": {"action": "bid", "blob": "x" * 9000}}).status_code == 422


def test_every_violation_keeps_the_chain_valid(ctx):
    test_impersonation_is_401_and_attributed_to_the_real_signer(ctx)
    test_replay_is_409_and_not_attributed(ctx)
    assert ctx.client.get("/audit/verify").json()["ok"]


def test_measured_message_latency(ctx):
    samples = []
    for _ in range(200):
        env = ctx.envelope("Atlas-Researcher", BID)
        t0 = time.perf_counter()
        assert _post(ctx, env).status_code == 200
        samples.append((time.perf_counter() - t0) * 1000)
    samples.sort()
    p50, p95 = statistics.median(samples), samples[int(0.95 * len(samples)) - 1]
    print(f"\nPOST /messages accepted, n=200: p50={p50:.2f} ms p95={p95:.2f} ms max={samples[-1]:.2f} ms")
    assert p95 < 100
