"""Pure discovery: filters with reasons, verifier independence, probation, deterministic ties."""

from app import discovery
from app.discovery import Candidate, Request

PERMS = ("task:execute",)


def cand(agent_id, caps=("author",), owner=None, T=0.5, E=0.0, R=0.5, S=0.5, status="active", breaker=False,
         perms=PERMS, successes=0, created=0.0):
    return Candidate(agent_id, agent_id, owner or f"owner:{agent_id}", caps, perms, status, breaker, T, E, R, S,
                     successes, created)


def by_id(rationale):
    return {c["agent_id"]: c for c in rationale["candidates"]}


def test_every_filter_records_its_reason():
    cands = [cand("ok", successes=5), cand("nocap", caps=("research",)), cand("noperm", perms=()),
             cand("paused", status="paused"), cand("tripped", breaker=True), cand("low", T=0.3),
             cand("inrun"), cand("multi", caps=("research",), status="terminated", T=0.1)]
    r = discovery.rank(cands, Request("author", "req", run_participants=("inrun",)), 0.45)
    c = by_id(r)
    assert r["selected"] == "ok" and c["ok"]["eligible"] and c["ok"]["reasons"] == []
    assert c["nocap"]["reasons"] == ["lacks capability author"]
    assert c["noperm"]["reasons"] == ["not granted task:execute"]
    assert c["paused"]["reasons"] == ["status is paused"]
    assert c["tripped"]["reasons"] == ["circuit breaker open"]
    assert c["low"]["reasons"] == ["skill trust 0.300 below threshold 0.45"]
    assert c["inrun"]["reasons"] == ["already in this run"]
    assert len(c["multi"]["reasons"]) == 3
    assert all(x["reasons"] for x in r["candidates"] if not x["eligible"])


def test_score_parts_are_returned():
    r = discovery.rank([cand("a", T=0.8, E=0.4, R=1.0, S=0.5)], Request("author", "req"), 0.45)
    a = by_id(r)["a"]
    assert a["parts"] == {"T": 0.8, "E": 0.4, "R": 1.0, "S": 0.5}
    assert a["weighted"] == {"T": 0.4, "E": 0.1, "R": 0.15, "S": 0.05} and a["score"] == 0.7


def test_verifier_must_not_share_an_owner_with_the_run():
    cands = [cand("twin", caps=("verify",), owner="owner:quill", T=0.9), cand("vera", caps=("verify",), T=0.6)]
    r = discovery.rank(cands, Request("verify", "quill", ("quill",), ("owner:quill",)), 0.45)
    assert r["selected"] == "vera"
    assert by_id(r)["twin"]["reasons"] == ["shares owner owner:quill with an agent in this run"]
    # The owner rule applies only to verifiers.
    r2 = discovery.rank([cand("twin", owner="owner:quill")], Request("author", "x", (), ("owner:quill",)), 0.45)
    assert r2["selected"] == "twin"


def test_probation_gives_the_slot_to_a_newcomer_and_standard_otherwise():
    cands = [cand("proven", T=0.8, R=1.0, successes=6), cand("newbie", T=0.5, successes=0)]
    assert discovery.rank(cands, Request("author", "r"), 0.45)["selected"] == "proven"
    r = discovery.rank(cands, Request("author", "r", probation_slot_open=True), 0.45)
    assert r["mode"] == "probation" and r["selected"] == "newbie"


def test_probation_slot_goes_to_the_least_proven_newcomer():
    cands = [cand("team", T=0.667, R=1.0, E=0.667, successes=2), cand("nova", T=0.5, successes=0)]
    r = discovery.rank(cands, Request("author", "r", probation_slot_open=True), 0.45)
    assert r["selected"] == "nova"


def test_probation_with_no_eligible_newcomer_falls_back_to_standard():
    cands = [cand("proven", T=0.8, successes=6), cand("struck", T=0.286, successes=0)]
    r = discovery.rank(cands, Request("author", "r", probation_slot_open=True), 0.45)
    assert r["mode"] == "standard" and r["selected"] == "proven"


def test_ties_are_deterministic():
    cands = [cand("b", successes=2), cand("a", successes=2), cand("c", successes=3)]
    assert discovery.rank(cands, Request("author", "r"), 0.45)["selected"] == "c"
    assert discovery.rank(cands[:2], Request("author", "r"), 0.45)["selected"] == "a"


def test_standard_ties_go_to_the_earliest_registered():
    cands = [cand("zzz-early", created=1.0), cand("aaa-late", created=2.0)]
    assert discovery.rank(cands, Request("author", "r"), 0.45)["selected"] == "zzz-early"


def test_probation_ties_go_to_the_most_recently_registered_newcomer():
    """Regression: an idle backup (e.g. Juno, 0 author successes, seeded first) must not take the slot from a newly
    registered agent such as SloppyAuthor, and nobody has to be paused for that."""
    juno = cand("aaa-juno", T=0.5, E=0.2, R=1.0, successes=0, created=100.0)    # higher score, older
    sloppy = cand("zzz-sloppy", T=0.5, successes=0, created=500.0)
    nova = cand("mmm-nova", T=0.5, successes=0, created=400.0)
    r = discovery.rank([juno, nova, sloppy], Request("author", "r", probation_slot_open=True), 0.45)
    assert r["mode"] == "probation" and r["selected"] == "zzz-sloppy"
    same_time = [cand("bbb", created=7.0), cand("aaa", created=7.0)]
    assert discovery.rank(same_time, Request("author", "r", probation_slot_open=True), 0.45)["selected"] == "aaa"
    # Fewest successes still comes first: a 1-success newer agent loses to a 0-success older one.
    newer_but_proven = cand("ccc", successes=1, created=900.0)
    assert discovery.rank([juno, newer_but_proven], Request("author", "r", probation_slot_open=True),
                          0.45)["selected"] == "aaa-juno"


def test_nobody_eligible_selects_none():
    r = discovery.rank([cand("x", T=0.1)], Request("author", "r"), 0.45)
    assert r["selected"] is None and r["mode"] == "standard"
