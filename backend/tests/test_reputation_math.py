"""Pure maths: reproduces the HLD strike and handover tables, EigenTrust, clique detector, breaker."""

import ast
import pathlib

import pytest

from app import discovery, reputation
from app.reputation import AgentInfo, Evidence


def T(successes: int, strikes: int, penalty: float = 3.0) -> float:
    ev = [Evidence("success", 1.0)] * successes + [Evidence("penalty", penalty)] * strikes
    return reputation.skill_trust(ev)


@pytest.mark.parametrize("successes,before,strikes,after", [
    (0, 0.500, 1, 0.286), (2, 0.667, 1, 0.444), (3, 0.714, 2, 0.385), (6, 0.800, 3, 0.421)])
def test_hld_strike_table(successes, before, strikes, after):
    assert round(T(successes, 0), 3) == before
    assert round(T(successes, strikes), 3) == after
    assert T(successes, strikes) < 0.45 <= T(successes, strikes - 1), "strikes needed for exclusion"


def test_only_successes_decay():
    old = reputation.skill_trust([Evidence("success", 1.0, age_days=30)])
    new = reputation.skill_trust([Evidence("success", 1.0, age_days=0)])
    assert round(old, 4) == round(2.5 / 4.5, 4) and new > old        # half-life 30 days
    p_old = reputation.skill_trust([Evidence("penalty", 3.0, age_days=3650)])
    assert p_old == reputation.skill_trust([Evidence("penalty", 3.0)])  # a penalty from 10 years ago still counts
    assert p_old < 0.45


def test_unknown_evidence_kind_raises():
    with pytest.raises(ValueError):
        reputation.skill_trust([Evidence("bonus", 1.0)])


def _pair_reviews(edges, group, k):
    for a in group:
        for b in group:
            if a != b:
                edges[(a, b)] = edges.get((a, b), 0) + k


@pytest.mark.parametrize("n,quill,newcomer", [(0, 0.700, 0.375), (1, 0.644, 0.556), (2, 0.617, 0.617),
                                              (3, 0.600, 0.657)])
def test_hld_handover_table(n, quill, newcomer):
    """Team did 2 bootstrap runs (Atlas, Quill, Vera); the newcomer then did n probation runs with Atlas and Vera.
    Every pair in a verified run reviews each other. R = 1 for agents with attempts, S = 0.5."""
    edges = {}
    _pair_reviews(edges, ["A", "Q", "V"], 2)
    _pair_reviews(edges, ["A", "N", "V"], n)
    E = reputation.eigentrust(["A", "Q", "V", "N"], edges, {"V"})

    def total(t_successes, e, r):
        cand = discovery.Candidate("x", "x", "o", ("author",), ("task:execute",), "active", False,
                                   T(t_successes, 0), e, r, 0.5, t_successes)
        return round(discovery.score(cand)[2], 3)

    assert total(2, E["Q"], 1.0) == quill
    assert total(n, E["N"], reputation.availability([True] * n)) == newcomer


def test_isolated_clique_scores_zero_even_without_receipts():
    ring = [f"S{i}" for i in range(5)]
    edges = {}
    _pair_reviews(edges, ring, 10)               # every fake review counted, i.e. receipts switched off
    _pair_reviews(edges, ["A", "Q", "V"], 2)
    E = reputation.eigentrust(["A", "Q", "V", *ring], edges, {"V"})
    assert all(E[s] == 0.0 for s in ring)
    assert E["V"] == 1.0 and E["A"] > 0


def test_one_honest_endorsement_lets_some_trust_in():
    ring = [f"S{i}" for i in range(5)]
    edges = {}
    _pair_reviews(edges, ring, 10)
    _pair_reviews(edges, ["A", "Q", "V"], 2)
    edges[("A", "S0")] = 1
    E = reputation.eigentrust(["A", "Q", "V", *ring], edges, {"V"})
    print(f"\nring leader E after one honest endorsement: {E['S0']:.3f}")
    assert 0 < E["S0"] < E["Q"]


def test_eigentrust_edge_cases():
    assert reputation.eigentrust(["A"], {}, set()) == {"A": 0.0}
    assert reputation.eigentrust(["A", "V"], {}, {"V"}) == {"A": 0.0, "V": 1.0}


def test_availability_and_latency_defaults():
    assert reputation.availability([]) == 0.5 and reputation.latency_score([]) == 0.5
    assert reputation.availability([True, False]) == 0.5
    assert reputation.availability([False] * 5 + [True] * 20) == 1.0   # window of 20
    assert reputation.latency_score([2000]) == 0.5 and reputation.latency_score([0]) == 1.0


def test_breaker_opens_after_two_failures_and_closes_on_success():
    n, until = reputation.breaker_after(0, False, 100, 2, 60)
    assert (n, until) == (1, None)
    n, until = reputation.breaker_after(n, False, 100, 2, 60)
    assert (n, until) == (2, 160) and reputation.breaker_open(until, 159) and not reputation.breaker_open(until, 160)
    assert reputation.breaker_after(n, True, 170, 2, 60) == (0, None)


# ---------- Clique detector ----------

HONEST = {"A": AgentInfo("owner:a", 0), "Q": AgentInfo("owner:q", 0), "V": AgentInfo("owner:v", 0)}
TEAM_TRUSTED = [(a, b) for a in "AQV" for b in "AQV" if a != b]


def _ring(owner_fn, created_fn):
    members = ["HypeBot"] + [f"Sybil-{i}" for i in range(1, 5)]
    agents = {**HONEST, **{m: AgentInfo(owner_fn(i), created_fn(i)) for i, m in enumerate(members)}}
    suspect = [(a, b) for a in members for b in members if a != b]
    return agents, members, suspect


def test_ring_sharing_an_owner_is_flagged():
    agents, members, suspect = _ring(lambda i: "owner:hype", lambda i: i * 10_000)
    [f] = reputation.detect_cliques(agents, suspect, TEAM_TRUSTED, {"V"})
    assert f.members == set(members) and f.shared_owner == "owner:hype" and f.internal_ratio == 1.0


def test_ring_with_distinct_owners_but_signup_burst_is_flagged():
    agents, _, suspect = _ring(lambda i: f"owner:{i}", lambda i: 1000 + i)
    [f] = reputation.detect_cliques(agents, suspect, TEAM_TRUSTED, {"V"})
    assert f.shared_owner is None and f.signup_span_s == 4


def test_known_gap_distinct_owners_and_slow_signups_are_not_flagged():
    agents, _, suspect = _ring(lambda i: f"owner:{i}", lambda i: i * 10_000)
    assert reputation.detect_cliques(agents, suspect, TEAM_TRUSTED, {"V"}) == []  # receipts + EigenTrust still hold


def test_honest_team_is_never_flagged_even_with_unreceipted_reviews():
    # Receipted reviews are never suspect; and even unreceipted ones from anchor-reachable agents are not.
    assert reputation.detect_cliques(HONEST, [], TEAM_TRUSTED, {"V"}) == []
    assert reputation.detect_cliques(HONEST, TEAM_TRUSTED, TEAM_TRUSTED, {"V"}) == []


def test_framed_outsider_is_spared():
    agents, _, suspect = _ring(lambda i: "owner:hype", lambda i: 0)
    suspect += [(m, "Q") for m in ("HypeBot", "Sybil-1", "Sybil-2")]
    [f] = reputation.detect_cliques(agents, suspect, TEAM_TRUSTED, {"V"})
    assert "Q" not in f.members and f.spared_outsiders == {"Q"} and f.penalise_outsiders == set()


def test_outsider_who_signed_into_the_ring_or_shares_its_owner_is_penalised():
    agents, _, suspect = _ring(lambda i: "owner:hype", lambda i: 0)
    suspect += [("HypeBot", "Q"), ("Q", "HypeBot"), ("HypeBot", "A")]
    agents["A"] = AgentInfo("owner:hype", 0)
    [f] = reputation.detect_cliques(agents, suspect, TEAM_TRUSTED, {"V"})
    assert f.penalise_outsiders == {"Q", "A"} and f.spared_outsiders == set()


# ---------- Purity (C1) ----------

@pytest.mark.parametrize("module", ["crypto.py", "reputation.py", "discovery.py", "verifier.py", "governance.py", "replay.py"])
def test_math_modules_are_pure(module):
    tree = ast.parse((pathlib.Path(__file__).parent.parent / "app" / module).read_text(encoding="utf-8"))
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not imported & {"sqlite3", "fastapi", "starlette", "httpx", "db", "trust", "audit"}, imported
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not calls & {"eval", "exec", "compile", "__import__", "open"}, calls
