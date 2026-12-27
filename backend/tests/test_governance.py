"""Pure governance rules, and the operator routes that use them."""

import pytest

from app import governance


def test_transitions():
    assert governance.transition("active", "pause") == "paused"
    assert governance.transition("paused", "resume") == "active"
    assert governance.transition("quarantined", "unquarantine") == "active"
    for state in ("active", "paused", "quarantined"):
        assert governance.transition(state, "terminate") == "terminated"
    for state, action in [("terminated", "resume"), ("terminated", "unquarantine"), ("quarantined", "resume"),
                          ("active", "resume"), ("active", "explode")]:
        with pytest.raises(ValueError):
            governance.transition(state, action)


def test_may_work():
    assert governance.may_work("active", False) == (True, "ok")
    assert governance.may_work("active", True) == (False, "kill switch is on")
    assert not governance.may_work(None, False)[0]
    for s in ("paused", "quarantined", "terminated"):
        assert not governance.may_work(s, False)[0]


OPERATOR_ROUTES = ["/runs", "/runs/x/resume", "/demo/bootstrap", "/governance/kill-switch",
                   "/governance/reset-kill-switch", *(f"/agents/x/{a}" for a in governance.TRANSITIONS)]


@pytest.mark.parametrize("route", OPERATOR_ROUTES)
def test_agents_and_anonymous_callers_are_refused_and_audited(ctx, route):
    env = ctx.envelope("Atlas-Researcher", {"action": "bid"})
    assert ctx.client.post(route, json=env, headers={"X-Operator-Token": ctx.token}).status_code == 403
    assert ctx.client.post(route, json={}).status_code == 401
    first, second = ctx.events("SECURITY_VIOLATION")
    assert first["actor_id"] == ctx.agent_id("Atlas-Researcher") and second["body"]["http_status"] == 401


def test_status_routes(ctx):
    juno = ctx.agent_id("Juno-Backup")
    assert ctx.op(f"/agents/{juno}/pause").json()["status"] == "paused"
    assert ctx.op(f"/agents/{juno}/pause").status_code == 409
    assert ctx.op(f"/agents/{juno}/resume").json()["status"] == "active"
    assert ctx.op(f"/agents/{juno}/terminate").json()["status"] == "terminated"
    assert ctx.op(f"/agents/{juno}/resume").status_code == 409      # terminated is final
    assert ctx.op("/agents/nobody/pause").status_code == 404
    assert ctx.op(f"/agents/{juno}/promote").status_code == 422
    assert [e["type"] for e in ctx.events()][-3:] == ["AGENT_PAUSE", "AGENT_RESUME", "AGENT_TERMINATE"]
