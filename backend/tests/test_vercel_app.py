"""The hosted demo must work when every request reaches a server that has never seen the visitor."""

import json

import pytest
from fastapi.testclient import TestClient

import vercel_app


@pytest.fixture
def page():
    http = TestClient(vercel_app.app)
    held = {"version": None, "state": None}

    def call(method, path, body=None, token=None):
        for net in vercel_app.cache.values():     # a different instance every time
            net.close()
        vercel_app.cache.clear()
        sent = {"method": method, "path": path, "body": body, "token": token, "version": held["version"]}
        r = http.post("/api/call", json=sent).json()
        if r.get("need_state"):
            r = http.post("/api/call", json={**sent, "state": held["state"]}).json()
        if r["state"]:
            held.update(version=r["version"], state=r["state"])
        return r["status"], json.loads(r["body"])
    call.held = held
    yield call
    for net in vercel_app.cache.values():
        net.close()
    vercel_app.cache.clear()


def test_network_survives_a_new_instance_for_every_call(page):
    key = page("GET", "/health")[1]["server_public_key"]
    token = page("GET", "/operator/session")[1]["token"]
    assert page("POST", "/demo/agents", {"name": "Nova", "capabilities": ["author"]}, token)[0] == 201
    status, made = page("POST", "/runs", {"topic": next(iter(page("GET", "/topics")[1]))}, token)
    assert status == 202
    assert page("GET", f"/runs/{made['run_ids'][0]}")[1]["status"] == "completed"
    for kind, blocked in (("impersonation", True), ("fake-reviews", True), ("bad-work", True), ("sleeper-edge", False),
                          ("rbac-probe", True)):
        status, report = page("POST", f"/attacks/{kind}", None, token)
        assert (status, report["blocked"]) == (200, blocked)
    assert page("GET", "/health")[1]["server_public_key"] == key
    assert page("GET", "/audit/verify")[1]["ok"]
    assert "Nova" in [a["name"] for a in page("GET", "/agents")[1]]


def test_operator_routes_still_need_the_visitors_token(page):
    assert page("POST", "/demo/reset", None, "wrong")[0] == 401
    assert page("POST", "/demo/reset")[0] == 401


def test_a_damaged_snapshot_gives_a_fresh_network(page):
    page("GET", "/health")
    page.held["state"] = "bm90IGEgc25hcHNob3Q="
    status, health = page("GET", "/health")
    assert (status, health["agents"]) == (200, 4)
