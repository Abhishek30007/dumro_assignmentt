"""Metrics against hand-counted rows, the event stream, demo reset and live registration."""

import threading
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app import metrics, pipeline
from app.main import create_app


def summary(ctx):
    return ctx.client.get("/metrics/summary").json()


def targets(ctx):
    return {t["name"]: t for t in summary(ctx)["targets"]}


# ---------- Metrics ----------

def test_percentile_is_nearest_rank():
    values = [float(v) for v in range(100, 0, -1)]
    assert metrics.percentile(values, 95) == 95 and metrics.percentile(values, 50) == 50
    assert metrics.percentile([7.0], 95) == 7.0 and metrics.percentile([1.0, 2.0], 95) == 2.0
    assert metrics.percentile([], 95) is None


def test_no_data_is_none_not_a_placeholder(ctx):
    t = targets(ctx)
    assert t["Task completion"]["value"] is None and t["P95 discovery latency (ms)"]["value"] is None
    assert all(x["met"] is None for x in t.values())


def test_metrics_match_hand_counted_rows(ctx):
    ctx.op("/demo/reset")
    ctx.run()                                                   # 3 completed
    for n in ("Quill-Author", "Juno-Backup"):
        ctx.op(f"/agents/{ctx.agent_id(n)}/pause")
    ctx.run()                                                   # 1 failed: no author
    m = summary(ctx)
    assert m["runs"] == {"completed": 3, "failed": 1}
    assert m["attempts"] == {"accepted": 10}                    # 3 full runs, plus one lone research step
    assert m["reviews"] == {"accepted": 18}                     # 6 per completed run
    assert m["discovery_latency_ms"]["n"] == 11                 # 3 per full run, 2 in the failed one
    assert m["step_latency_ms"]["research"]["n"] == 4 and m["step_latency_ms"]["author"]["n"] == 3
    t = targets(ctx)
    assert t["Task completion"]["value"] == 0.75 and t["Task completion"]["met"] is False
    assert t["Duplicate accepted results"]["value"] == 0
    c = ctx.conn()
    raw = sorted(r[0] for r in c.execute("SELECT latency_ms FROM discoveries"))
    c.close()
    assert m["discovery_latency_ms"]["p95"] == round(raw[10], 3)       # ceil(0.95 * 11) = 11th smallest


def test_attack_metrics_count_reports(ctx):
    ctx.op("/demo/reset")
    for kind in ("impersonation", "fake-reviews"):
        ctx.op(f"/attacks/{kind}")
    assert targets(ctx)["Required attacks blocked"] == {"name": "Required attacks blocked", "goal": "3 of 3",
                                                        "value": "2 of 2 run", "met": None}
    ctx.op("/attacks/bad-work")
    ctx.op("/attacks/sleeper-edge")
    assert targets(ctx)["Required attacks blocked"]["met"] is True
    assert summary(ctx)["attacks"]["sleeper-edge"] == {"run": 1, "blocked": 0}


def test_kill_switch_metric_would_notice_a_late_result(ctx):
    from app import audit, db
    ctx.op("/governance/kill-switch")
    assert targets(ctx)["Results accepted while stopped"]["value"] == 0
    c = ctx.conn()
    with db.transaction(c):
        audit.append(c, "STEP_ACCEPTED", {"fake": True})
    c.close()
    assert targets(ctx)["Results accepted while stopped"] == {
        "name": "Results accepted while stopped", "goal": "0", "value": 1, "met": False}


# ---------- WebSocket ----------

def test_stream_replays_then_follows_and_a_reconnect_misses_nothing(ctx):
    ctx.op("/demo/reset")
    head = ctx.events()[-1]["seq"]
    seen = []
    with ctx.client.websocket_connect("/ws/events?after_seq=0") as ws:
        while not seen or seen[-1]["seq"] < head:
            seen.append(ws.receive_json())
        ctx.run()                                                # live events while connected
        seen.append(ws.receive_json())
    ctx.run()                                                    # these happen while disconnected
    last = ctx.events()[-1]["seq"]
    with ctx.client.websocket_connect(f"/ws/events?after_seq={seen[-1]['seq']}") as ws:
        while seen[-1]["seq"] < last:
            seen.append(ws.receive_json())
    assert [e["seq"] for e in seen] == list(range(1, last + 1))
    assert set(seen[0]) == {"seq", "ts", "type", "actor_id", "run_id", "body", "event_hash"}


def test_stream_refuses_other_web_sites(ctx):
    with pytest.raises(WebSocketDisconnect):
        with ctx.client.websocket_connect("/ws/events", headers={"Origin": "https://evil.example"}):
            pass
    with ctx.client.websocket_connect("/ws/events", headers={"Origin": "http://localhost:5173"}) as ws:
        assert ws.receive_json()["seq"] == 1


# ---------- Demo reset ----------

def test_reset_restores_the_start_and_keeps_the_audit_log(ctx):
    ctx.op("/attacks/fake-reviews")
    ctx.op("/demo/agents", {"name": "Nova-Author"})
    ctx.op("/governance/kill-switch")
    before = ctx.events()
    r = ctx.op("/demo/reset")
    assert list(r.json()["bootstrap_runs"].values()) == ["completed", "completed"]
    agents = ctx.client.get("/agents").json()
    assert len(agents) == 4 and all(a["status"] == "active" for a in agents)
    assert ctx.events()[:len(before)] == before and ctx.client.get("/audit/verify").json()["ok"]
    assert round(ctx.rep("Quill-Author")["skills"]["author"]["T"], 3) == 0.667
    assert ctx.client.get("/health").json()["kill_switch"] == "off"
    assert sorted(p.stem for p in (ctx.data_dir / "keys").glob("*.key")) == \
        ["Atlas-Researcher", "Juno-Backup", "Quill-Author", "Vera-Verifier", "server"]


def test_reset_during_a_run_leaves_no_trace_of_it(ctx):
    env, started = ctx.app.state.pipeline, threading.Event()

    def slow_author(capability, inputs, cfg):
        started.set()
        time.sleep(0.4)
        from app import agents
        return agents.honest(capability, inputs, cfg)
    env.behaviours["Quill-Author"] = slow_author
    run_id = pipeline.create_run(env, "ipv4-subnetting")
    worker = threading.Thread(target=pipeline.execute, args=(env, run_id))
    worker.start()
    assert started.wait(5)
    ctx.op("/demo/reset")
    worker.join(5)
    assert not worker.is_alive()
    assert run_id not in [r["run_id"] for r in ctx.client.get("/runs").json()]
    assert summary(ctx)["runs"] == {"completed": 2}


def test_a_new_install_earns_its_bootstrap_reputation_by_itself(tmp_path):
    from fastapi.testclient import TestClient
    with TestClient(create_app(tmp_path)) as client:
        deadline = time.time() + 20
        while time.time() < deadline and [r["status"] for r in client.get("/runs").json()] != ["completed"] * 2:
            time.sleep(0.05)
        assert [r["status"] for r in client.get("/runs").json()] == ["completed"] * 2


# ---------- Live registration ----------

def test_registered_agent_takes_over_after_three_probation_tasks(ctx):
    ctx.op("/demo/reset")
    r = ctx.op("/demo/agents", {"name": "Nova-Author", "capabilities": ["author"]})
    assert r.status_code == 201 and round(ctx.rep("Nova-Author")["skills"]["author"]["T"], 2) == 0.5
    nova = r.json()["agent_id"]
    ctx.op("/runs?wait=true", {"topic": "consensus-quorums", "stakes": "probation", "batch_count": 3})
    run = ctx.run("modular-arithmetic")
    assert run["stakes"] == "standard" and run["result"]["team"][1] == nova


def test_registration_rejects_bad_input(ctx):
    for body, code in [({"name": "../x"}, 422), ({"name": "server"}, 409), ({"name": "Quill-Author"}, 409),
                       ({"name": "A", "capabilities": ["hacking"]}, 422), ({}, 422)]:
        assert ctx.op("/demo/agents", body).status_code == code, body
    assert len(ctx.client.get("/agents").json()) == 4
