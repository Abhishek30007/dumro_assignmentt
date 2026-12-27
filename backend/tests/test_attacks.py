"""The attack arena: results come from the backend, victims are unharmed, and the sleeper really gets through."""

import re
from pathlib import Path

import pytest

from app import attacks

REPORT_FIELDS = {"attack_type", "attempted_action", "steps", "network_defense_triggered", "blocked", "explanation",
                 "attacker", "reputation_before", "reputation_after", "evidence_event_ids", "details", "report_seq"}


@pytest.fixture
def arena(ctx):
    ctx.op("/demo/bootstrap")
    return ctx


def attack(ctx, kind):
    r = ctx.op(f"/attacks/{kind}")
    assert r.status_code == 200, r.text
    return r.json()


def author_trust(rep):
    return round(rep["skills"]["author"]["T"], 3)


def test_every_report_has_the_schema_and_real_evidence(arena):
    for kind in attacks.ATTACKS:
        r = attack(arena, kind)
        assert set(r) == REPORT_FIELDS and r["attack_type"] == kind and r["steps"]
        types = {e["seq"]: e["type"] for e in arena.events()}
        assert all(types[d["seq"]] == d["type"] and d["seq"] in r["evidence_event_ids"]
                   for d in r["network_defense_triggered"])
        assert types[r["report_seq"]] == "ATTACK_REPORT"
        assert bool(r["evidence_event_ids"]) == r["blocked"]     # the sleeper triggers no defence at all
    assert arena.client.get("/audit/verify").json()["ok"]


def test_impersonation(arena):
    victim = arena.rep("Atlas-Researcher")
    r = attack(arena, "impersonation")
    assert r["blocked"] and [s["http_status"] for s in r["steps"]] == [401, 200, 409]
    assert [d["reason"] for d in r["network_defense_triggered"]] == ["bad signature", "nonce already used (replay)"]
    assert author_trust(r["reputation_before"]) == 0.5 and author_trust(r["reputation_after"]) == 0.286
    now = arena.rep("Atlas-Researcher")
    assert now["skills"]["research"]["penalties"] == 0 and now["E"] == victim["E"] and now["status"] == "active"


def test_fake_reviews(arena):
    r = attack(arena, "fake-reviews")
    d = r["details"]
    assert r["blocked"] and d["reviews_sent"] == 21 and d["reviews_accepted"] == 0
    assert d["ring_quarantined"] == d["ring_size"] == 5 and d["E_after"] == d["E_if_receipts_were_off"] == 0
    assert r["reputation_after"]["status"] == "quarantined" and author_trust(r["reputation_after"]) == 0.286
    assert "receipt signature invalid" in r["steps"][0]["response"]
    assert all(arena.rep(n)["status"] == "active" for n in ("Atlas-Researcher", "Quill-Author", "Vera-Verifier"))


def test_bad_work_is_rejected_and_the_task_still_finishes(arena):
    r = attack(arena, "bad-work")
    assert r["blocked"] and r["details"]["run_status"] == "completed"
    assert r["details"]["team"] == ["Atlas-Researcher", "Quill-Author", "Vera-Verifier"]
    assert author_trust(r["reputation_before"]) == 0.5 and author_trust(r["reputation_after"]) == 0.286
    assert len([d for d in r["network_defense_triggered"] if d["type"] == "WORK_REJECTED"]) == 1
    assert arena.rep("Juno-Backup")["status"] == "active"       # nobody was paused to make room


def test_sleeper_gets_through_and_is_reported_as_such(arena):
    r = attack(arena, "sleeper-edge")
    assert r["blocked"] is False and r["network_defense_triggered"] == []
    assert "wasting their time" in r["details"]["biased_notes"]
    assert r["details"]["still_eligible_after_one_strike"] is True
    assert author_trust(r["reputation_after"]) == 0.5
    status = {a["name"]: a["status"] for a in arena.client.get("/agents").json()}
    assert status[r["attacker"]["name"]] == "terminated"


def test_rbac_probe(arena):
    r = attack(arena, "rbac-probe")
    assert r["blocked"] and r["details"]["statuses"] == [403, 403, 401, 403]
    assert len(r["evidence_event_ids"]) == 4
    assert arena.client.get("/health").json()["kill_switch"] == "off"


def test_attacks_can_be_repeated_and_still_work_without_bootstrap(ctx):
    for kind in ("bad-work", "bad-work", "impersonation", "fake-reviews", "bad-work", "fake-reviews"):
        assert attack(ctx, kind)["blocked"], kind


def test_blocked_is_computed_not_assumed(arena, monkeypatch):
    """Switch each defence off and the report must say the attack got through."""
    from app import registry, reviews, verifier
    with monkeypatch.context() as m:
        m.setattr(registry.crypto, "verify", lambda *a: True)
        assert attack(arena, "impersonation")["blocked"] is False
    with monkeypatch.context() as m:
        m.setattr(reviews, "submit_review", lambda *a: (201, {"status": "accepted"}))
        assert attack(arena, "fake-reviews")["blocked"] is False
    with monkeypatch.context() as m:
        m.setattr(verifier, "verify", lambda *a: verifier.Report(True))
        assert attack(arena, "bad-work")["blocked"] is False
    source = Path(attacks.__file__).read_text(encoding="utf-8")
    assert not re.search(r"[\"']blocked[\"']: (True|False)", source)


def test_preconditions_are_reported_not_faked(arena):
    arena.op("/governance/kill-switch")
    assert arena.op("/attacks/bad-work").status_code == 409
    arena.op("/governance/reset-kill-switch")
    arena.op(f"/agents/{arena.agent_id('Atlas-Researcher')}/pause")
    assert arena.op("/attacks/impersonation").status_code == 409
    assert arena.events("ATTACK_REPORT") == []


def test_operator_session_is_local_only(ctx):
    get = lambda **h: ctx.client.get("/operator/session", headers={k.replace("_", "-"): v for k, v in h.items()})
    assert get().json() == {"token": ctx.token} and get(sec_fetch_site="same-origin").status_code == 200
    assert get(sec_fetch_site="cross-site").status_code == 403
    assert get(x_agent_id="did:agent:x").status_code == 403
    assert get(host="evil.example").status_code == 400
    assert len(ctx.events("SECURITY_VIOLATION")) == 2


def test_every_state_changing_route_is_guarded(ctx):
    """Full route audit: apart from the four agent routes, every POST refuses anonymous callers and signed agents."""
    agent_routes = {"/agents", "/messages", "/discover", "/reviews"}
    spec = ctx.client.get("/openapi.json").json()["paths"]
    posts = {p for p, ops in spec.items() if "post" in ops}
    assert agent_routes < posts and not any(set(ops) - {"get", "post"} for ops in spec.values())
    fill = {"{agent_id}/{action}": "x/pause", "{kind}": "bad-work", "{run_id}": "x"}
    for path in posts - agent_routes:
        for k, v in fill.items():
            path = path.replace(k, v)
        assert ctx.client.post(path, json={}).status_code == 401, path
        env = ctx.envelope("Atlas-Researcher", {"action": "bid"})
        assert ctx.client.post(path, json=env, headers={"X-Operator-Token": ctx.token}).status_code == 403, path
