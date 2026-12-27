"""Trust Replay: exact at recorded settings, honest about the unknown, and read-only."""

import pytest

from app import replay


@pytest.fixture
def busy(ctx):
    """A network with history: bootstrap, an attack that leaves penalties, a newcomer's probation."""
    ctx.op("/demo/reset")
    assert ctx.op("/attacks/bad-work").status_code == 200
    ctx.op("/demo/agents", {"name": "Nova-Author"})
    ctx.op("/runs?wait=true", {"topic": "ipv4-subnetting", "stakes": "probation", "batch_count": 3})
    ctx.run()
    return ctx


def simulate(ctx, **kw):
    r = ctx.op("/replay/simulate", {"threshold": 0.45, "anchor": 0.20, "penalty": 3.0, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_recorded_settings_reproduce_every_choice(busy):
    r = simulate(busy)
    assert r["decisions"] >= 18 and r["baseline_matches"] == r["decisions"] and r["changed"] == 0
    assert all(x["outcome"] == "as recorded" for x in r["rows"])


def test_a_high_threshold_changes_choices_and_admits_the_outcome_is_unknown(busy):
    r = simulate(busy, threshold=0.55)      # nobody starts above 0.50
    assert r["baseline_matches"] == r["decisions"] and r["changed"] > 0
    changed = [x for x in r["rows"] if x["changed"]]
    assert all(x["outcome"] == "outcome unknown" for x in changed)
    assert changed[0]["simulated"] is None and changed[0]["newly_excluded"]


def test_no_penalty_lets_the_sloppy_author_back_in(busy):
    sloppy = next(a["agent_id"] for a in busy.client.get("/agents").json() if a["name"].startswith("SloppyAuthor"))
    back = [x for x in simulate(busy, penalty=0)["rows"] if sloppy in x["newly_eligible"]]
    assert back and all(x["capability"] == "author" for x in back)


def test_one_run_only(busy):
    run_id = busy.client.get("/runs").json()[0]["run_id"]
    r = simulate(busy, run_id=run_id)
    assert r["decisions"] == 3 and {x["run_id"] for x in r["rows"]} == {run_id}


def test_simulation_leaves_the_database_unchanged(busy):
    def dump():
        c = busy.conn()
        rows = list(c.iterdump())
        c.close()
        return rows
    before = dump()
    simulate(busy, threshold=0.9, penalty=10, anchor=0.5)
    assert dump() == before


def test_settings_are_validated(ctx):
    for bad in ({"threshold": 2}, {"anchor": 0}, {"penalty": -1}, {"extra": 1}):
        body = {"threshold": 0.45, "anchor": 0.2, "penalty": 3.0, **bad}
        assert ctx.op("/replay/simulate", body).status_code == 422


def test_run_events_come_back_in_order(busy):
    run_id = busy.client.get("/runs").json()[0]["run_id"]
    events = busy.client.get(f"/replay/runs/{run_id}").json()["events"]
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    assert events[0]["type"] == "RUN_CREATED" and {"DISCOVERY", "RUN_COMPLETED"} <= {e["type"] for e in events}
    assert busy.client.get("/replay/runs/nope").status_code == 404


def test_empty_history():
    r = replay.simulate(replay.History([], [], [], frozenset()), replay.Settings(0.45, 0.2, 3))
    assert r == {"decisions": 0, "changed": 0, "baseline_matches": 0, "rows": []}
