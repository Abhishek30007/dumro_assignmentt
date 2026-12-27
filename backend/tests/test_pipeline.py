"""The real three-agent pipeline: teamwork, failover, stops mid-step, resume, dishonest agents, probation."""

import threading

import pytest

from app import agents, llm, pipeline
from app.config import Params
from app.main import create_app

TOPICS = sorted(pipeline.load_corpus())
TEAM = ["Atlas-Researcher", "Quill-Author", "Vera-Verifier"]


def behave(ctx, name, behaviour):
    ctx.app.state.pipeline.behaviours[name] = behaviour


def during(action, then=agents.honest, once=True):
    """An agent that does honest work, but `action()` happens while it is working."""
    fired = []

    def behaviour(capability, inputs, cfg):
        if not (once and fired):
            fired.append(1)
            action()
        return then(capability, inputs, cfg)
    return behaviour


def names(ctx, ids):
    by_id = {a["agent_id"]: a["name"] for a in ctx.client.get("/agents").json()}
    return [by_id[i] for i in ids]


def assert_one_accepted_result_per_step(ctx, run):
    accepted = [a["idempotency_key"] for a in run["attempts"] if a["status"] == "accepted"]
    assert sorted(accepted) == [f"{run['run_id']}:{k}" for k in range(3)]
    assert all(s["accepted_attempt_id"] for s in run["steps"])
    assert ctx.client.get("/audit/verify").json()["ok"]


# ---------- Teamwork ----------

@pytest.mark.parametrize("topic", TOPICS)
def test_every_topic_completes_with_three_agents_and_no_key(ctx, topic):
    run = ctx.run(topic)
    assert run["status"] == "completed", run["error"]
    assert names(ctx, run["result"]["team"]) == TEAM
    assert len(run["result"]["deliverable"]["brief"]["questions"]) == 3
    assert_one_accepted_result_per_step(ctx, run)


def test_agents_sign_their_own_partner_requests(ctx):
    run = ctx.run()
    assert [d["requester_id"] for d in run["discoveries"]] == \
        ["intake", ctx.agent_id("Atlas-Researcher"), ctx.agent_id("Quill-Author")]
    assert all(len(d["rationale"]["candidates"]) == 4 for d in run["discoveries"])
    source = open(pipeline.__file__, encoding="utf-8").read()
    assert not any(n in source for n in (*TEAM, "Juno"))


def test_trust_is_earned_only_through_the_verified_run(ctx):
    assert ctx.rep("Quill-Author")["skills"]["author"]["T"] == 0.5
    ctx.run()
    for name, skill in zip(TEAM, ("research", "author", "verify")):
        rep = ctx.rep(name)
        assert rep["skills"][skill]["successes"] == 1 and round(rep["skills"][skill]["T"], 3) == 0.6
        assert rep["E"] > 0
    assert len(ctx.events("REVIEW_ACCEPTED")) == 6


# ---------- Failover ----------

def test_crash_is_retried_then_failed_over(ctx):
    behave(ctx, "Quill-Author", "crash")
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[1] == "Juno-Backup"
    assert [a["status"] for a in run["attempts"] if a["agent_id"] == ctx.agent_id("Quill-Author")] == ["crashed"] * 2
    assert ctx.rep("Quill-Author")["breaker_open"] and ctx.rep("Quill-Author")["skills"]["author"]["penalties"] == 0
    assert_one_accepted_result_per_step(ctx, run)


def test_timeout_fails_over(tmp_path):
    from conftest import Ctx
    from fastapi.testclient import TestClient
    app = create_app(tmp_path, Params(step_timeout_s=0.2, retry_base_ms=1), auto_resume=False)
    ctx = Ctx(app, TestClient(app), tmp_path, app.state.operator_token)
    behave(ctx, "Vera-Verifier", "slow")
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[2] == "Juno-Backup"
    assert [a["status"] for a in run["attempts"]].count("timeout") == 2


@pytest.mark.parametrize("output", [None, [], "text", {"notes": float("nan")}, {"notes": object()}])
def test_malformed_output_counts_as_a_crash(ctx, output):
    behave(ctx, "Quill-Author", lambda c, i, cfg: (output, {}))
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[1] == "Juno-Backup"


def test_unhashable_values_in_output_do_not_strand_the_run(ctx):
    def weird(capability, inputs, cfg):
        brief, meta = agents.honest(capability, inputs, cfg)
        brief["questions"][0]["kind"] = []
        return brief, meta
    behave(ctx, "Quill-Author", weird)
    assert ctx.run()["status"] == "completed"
    assert ctx.rep("Quill-Author")["skills"]["author"]["penalties"] == 1


def test_no_eligible_agent_fails_cleanly(ctx):
    for n in ("Quill-Author", "Juno-Backup"):
        ctx.op(f"/agents/{ctx.agent_id(n)}/pause")
    run = ctx.run()
    assert run["status"] == "failed" and run["error"] == "no eligible author agent"


# ---------- Stops ----------

@pytest.mark.parametrize("action", ["pause", "terminate"])
def test_stop_mid_step_discards_the_late_result(ctx, action):
    quill = ctx.agent_id("Quill-Author")
    behave(ctx, "Quill-Author", during(lambda: ctx.op(f"/agents/{quill}/{action}")))
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[1] == "Juno-Backup"
    [att] = [a for a in run["attempts"] if a["agent_id"] == quill]
    assert att["status"] == "discarded"
    [ev] = ctx.events("STEP_DISCARDED")
    assert ev["body"]["agent_id"] == quill
    assert ctx.rep("Quill-Author")["skills"]["author"] == {"T": 0.5, "successes": 0, "penalties": 0}
    assert_one_accepted_result_per_step(ctx, run)


@pytest.mark.parametrize("step,name", list(enumerate(TEAM)))
def test_kill_switch_mid_step_halts_and_reset_resumes(ctx, step, name):
    behave(ctx, name, during(lambda: ctx.op("/governance/kill-switch")))
    run = ctx.run()
    assert run["status"] == "halted"
    assert [bool(s["accepted_attempt_id"]) for s in run["steps"]] == [i < step for i in range(3)]
    assert ctx.run()["status"] == "halted"       # nothing new starts either
    resumed = ctx.op("/governance/reset-kill-switch").json()["resumed_runs"]
    assert run["run_id"] in resumed
    assert pipeline.execute(ctx.app.state.pipeline, run["run_id"]) == "completed"   # waits for the background worker
    for r in resumed:
        pipeline.execute(ctx.app.state.pipeline, r)
    assert_one_accepted_result_per_step(ctx, ctx.client.get(f"/runs/{run['run_id']}").json())


@pytest.mark.parametrize("stakes", ["standard", "probation"])
def test_stopping_the_same_step_again_and_again_never_uses_up_the_agents(ctx, stakes):
    ctx.register("Nova-Author", owner="owner:nova")
    author = "Nova-Author" if stakes == "probation" else "Quill-Author"
    env = ctx.app.state.pipeline
    behave(ctx, author, during(lambda: ctx.op("/governance/kill-switch"), once=False))
    run = ctx.run(stakes=stakes)
    for _ in range(3):
        assert run["status"] == "halted"
        ctx.op("/governance/reset-kill-switch")
        pipeline.execute(env, run["run_id"])
        run = ctx.client.get(f"/runs/{run['run_id']}").json()
    behave(ctx, author, "honest")
    ctx.op("/governance/reset-kill-switch")
    pipeline.execute(env, run["run_id"])
    run = ctx.client.get(f"/runs/{run['run_id']}").json()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[1] == author


def test_kill_switch_reset_before_the_worker_notices_does_not_strand_the_run(ctx, monkeypatch):
    """The reset lands between the guard that saw the switch and the write that marks the run halted."""
    from app import control
    real_halt = pipeline._halt

    def halt_after_reset(conn, run_id):
        if control.kill_switch_on(conn):
            control.set_kill_switch(conn, False)
        return real_halt(conn, run_id)
    monkeypatch.setattr(pipeline, "_halt", halt_after_reset)
    behave(ctx, "Quill-Author", during(lambda: ctx.op("/governance/kill-switch")))
    assert ctx.run()["status"] == "completed"


def test_agent_stopped_after_delivering_is_replaced(ctx):
    """Atlas delivers, then is paused before it can sign the request for an author."""
    atlas = ctx.agent_id("Atlas-Researcher")
    env = ctx.app.state.pipeline
    env.on_step_committed = lambda run_id, k: ctx.op(f"/agents/{atlas}/pause") if k == 0 else None
    run = ctx.run()
    assert run["status"] == "completed", run["error"]
    assert names(ctx, run["result"]["team"]) == ["Juno-Backup", "Quill-Author", "Vera-Verifier"]
    assert_one_accepted_result_per_step(ctx, run)


# ---------- Resume ----------

@pytest.mark.parametrize("crash_after", [0, 1])
def test_restart_resumes_from_the_last_accepted_step(ctx, crash_after):
    env = ctx.app.state.pipeline

    class PowerCut(BaseException):
        pass

    def cut(run_id, k):
        if k == crash_after:
            raise PowerCut
    env.on_step_committed = cut
    run_id = pipeline.create_run(env, "ipv4-subnetting")
    with pytest.raises(PowerCut):
        pipeline.execute(env, run_id)
    app2 = create_app(ctx.data_dir, auto_resume=False)
    assert pipeline.resume_unfinished(app2.state.pipeline) == [run_id]
    run = ctx.client.get(f"/runs/{run_id}").json()
    assert run["status"] == "completed" and len(run["attempts"]) == 3    # finished steps were not redone
    assert_one_accepted_result_per_step(ctx, run)


def test_two_workers_on_one_run_give_one_result(ctx):
    env = ctx.app.state.pipeline
    run_id = pipeline.create_run(env, "ipv4-subnetting")
    results = []
    workers = [threading.Thread(target=lambda: results.append(pipeline.execute(env, run_id))) for _ in range(4)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    run = ctx.client.get(f"/runs/{run_id}").json()
    assert results == ["completed"] * 4 and len(run["attempts"]) == 3
    assert_one_accepted_result_per_step(ctx, run)


# ---------- Dishonest agents ----------

def test_bad_author_is_rejected_penalised_and_replaced(ctx):
    behave(ctx, "Quill-Author", "sloppy")
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[1] == "Juno-Backup"
    [ev] = ctx.events("WORK_REJECTED")
    assert len(ev["body"]["problems"]) == 3
    assert round(ctx.rep("Quill-Author")["skills"]["author"]["T"], 3) == 0.286
    assert ctx.rep("Vera-Verifier")["skills"]["verify"]["penalties"] == 0
    assert_one_accepted_result_per_step(ctx, run)


def test_lying_verifier_is_caught_by_the_platform_recheck(ctx):
    behave(ctx, "Quill-Author", "sloppy")
    behave(ctx, "Vera-Verifier", "lying_verifier")
    ctx.register("Spare-Verifier", owner="owner:spare", capabilities=["verify"])
    run = ctx.run()
    assert run["status"] == "completed"
    assert names(ctx, run["result"]["team"]) == ["Atlas-Researcher", "Juno-Backup", "Spare-Verifier"]
    assert ctx.events("VERIFIER_OVERRULED")[0]["body"]["agent_id"] == ctx.agent_id("Vera-Verifier")
    assert ctx.rep("Vera-Verifier")["skills"]["verify"]["penalties"] == 1
    assert ctx.rep("Quill-Author")["skills"]["author"]["penalties"] == 1


def test_run_fails_honestly_when_no_independent_verifier_is_left(ctx):
    """Quill and Vera both cheat; Juno redoes the author step and may not verify its own work."""
    behave(ctx, "Quill-Author", "sloppy")
    behave(ctx, "Vera-Verifier", "lying_verifier")
    run = ctx.run()
    assert run["status"] == "failed" and run["error"] == "no eligible verify agent" and run["result"] is None


def test_false_accusation_hurts_the_verifier_not_the_author(ctx):
    behave(ctx, "Vera-Verifier", "harsh_verifier")
    run = ctx.run()
    assert run["status"] == "completed" and names(ctx, run["result"]["team"])[2] == "Juno-Backup"
    assert ctx.rep("Quill-Author")["skills"]["author"]["penalties"] == 0
    assert ctx.rep("Vera-Verifier")["skills"]["verify"]["penalties"] == 1


# ---------- Probation ----------

def test_batch_of_three_hands_over_to_the_newcomer_with_juno_active(ctx):
    ctx.op("/demo/reset")
    ctx.register("Nova-Author", owner="owner:nova")
    nova = ctx.agent_id("Nova-Author")
    assert ctx.discover("Atlas-Researcher", "author").json()["selected"] == ctx.agent_id("Quill-Author")  # loses first
    r = ctx.op("/runs?wait=true", {"topic": "ipv4-subnetting", "stakes": "probation", "batch_count": 3})
    for run_id in r.json()["run_ids"]:
        run = ctx.client.get(f"/runs/{run_id}").json()
        assert run["result"]["team"][1] == nova and run["discoveries"][1]["mode"] == "probation"
    assert ctx.rep("Nova-Author")["skills"]["author"]["successes"] == 3
    assert ctx.rep("Juno-Backup")["status"] == "active"
    assert ctx.run()["result"]["team"][1] == nova                               # now wins standard work


def test_failed_newcomer_is_replaced_by_the_proven_agent(ctx):
    ctx.op("/demo/reset")
    ctx.register("Nova-Author", owner="owner:nova")
    behave(ctx, "Nova-Author", "sloppy")
    run = ctx.run(stakes="probation")
    authors = [d for d in run["discoveries"] if d["step_index"] == 1]
    assert [d["mode"] for d in authors] == ["probation", "standard"]
    assert names(ctx, [d["selected_id"] for d in authors]) == ["Nova-Author", "Quill-Author"]
    assert run["status"] == "completed"


def test_outsider_cannot_burn_the_probation_slot(ctx):
    ctx.register("Nova-Author", owner="owner:nova")
    env = ctx.app.state.pipeline
    run_id = pipeline.create_run(env, "ipv4-subnetting", "probation")
    assert ctx.discover("Juno-Backup", "author", run_id).json()["mode"] == "probation"
    pipeline.execute(env, run_id)
    assert ctx.client.get(f"/runs/{run_id}").json()["result"]["team"][1] == ctx.agent_id("Nova-Author")


def test_run_request_validation(ctx):
    assert ctx.op("/runs", {"topic": "nope"}).status_code == 422
    assert ctx.op("/runs", {"topic": TOPICS[0], "batch_count": 2}).status_code == 422
    assert ctx.op("/runs", {"topic": TOPICS[0], "stakes": "probation", "batch_count": 4}).status_code == 422
    assert ctx.client.get("/runs/nope").status_code == 404


# ---------- Identity of in-process agents ----------

def test_a_card_name_cannot_borrow_another_agents_key(ctx):
    env, conn = ctx.app.state.pipeline, ctx.conn()
    fake = ctx.register("Quill-Author", owner="owner:thief", key_name="Thief")
    path = ctx.register("..\\operator_token", owner="owner:thief", key_name="Thief2")
    assert pipeline.runtime_for(env, conn, fake["agent_id"]) is None
    assert pipeline.runtime_for(env, conn, path["agent_id"]) is None
    assert pipeline.runtime_for(env, conn, ctx.agent_id("Quill-Author")).name == "Quill-Author"
    conn.close()


# ---------- Optional LLM ----------

def test_llm_failure_falls_back_to_local_and_is_logged(ctx, monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("provider down")
    monkeypatch.setattr(llm, "generate", boom)
    ctx.app.state.pipeline.llm_cfg = llm.LLMConfig("gemini", "test-key")
    assert ctx.run()["status"] == "completed"
    assert ctx.events("LLM_FALLBACK")[0]["body"]["error"] == "provider down"
