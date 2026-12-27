"""Pure reputation math. No SQLite, no FastAPI: plain data in, plain data out (docs/HLD.md section 5).

    T (skill trust, Beta)      = alpha / (alpha + beta)
        alpha = 2 + sum(success_weight * exp(-delta * age_days))   successes decay
        beta  = 2 + sum(penalty_weight)                            penalties never decay
    E (network trust)          = EigenTrust from the pre-trusted anchor, divided by the max
    R (availability)           = success rate over the last 20 attempts, 0.5 when there are none
    S (latency)                = REF / (REF + median latency), 0.5 when there is no data

Peer reviews feed E only. They never change T.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

PRIOR = 2.0
LATENCY_REF_MS = 2000.0
WINDOW = 20


@dataclass(frozen=True)
class Evidence:
    kind: str          # "success" | "penalty"
    weight: float
    age_days: float = 0.0


def skill_trust(evidence: Iterable[Evidence], half_life_days: float = 30.0) -> float:
    delta = math.log(2) / half_life_days
    alpha, beta = PRIOR, PRIOR
    for ev in evidence:
        if ev.kind == "success":
            alpha += ev.weight * math.exp(-delta * max(ev.age_days, 0.0))
        elif ev.kind == "penalty":
            beta += ev.weight
        else:
            raise ValueError(f"unknown evidence kind {ev.kind!r}")
    return alpha / (alpha + beta)


def availability(outcomes: Sequence[bool]) -> float:
    """`outcomes` newest last. Plain success rate over the last WINDOW attempts."""
    recent = list(outcomes)[-WINDOW:]
    return sum(recent) / len(recent) if recent else 0.5


def latency_score(latencies_ms: Sequence[float]) -> float:
    recent = sorted(list(latencies_ms)[-WINDOW:])
    if not recent:
        return 0.5
    mid = len(recent) // 2
    median = recent[mid] if len(recent) % 2 else (recent[mid - 1] + recent[mid]) / 2
    return LATENCY_REF_MS / (LATENCY_REF_MS + median)


def eigentrust(nodes: Sequence[str], edges: Mapping[tuple[str, str], float], anchors: set[str],
               gamma: float = 0.20, tol: float = 1e-9, max_rounds: int = 200) -> dict[str, float]:
    """t(k+1) = (1 - gamma) * C^T t(k) + gamma * p, then divided by the max so values lie in [0, 1].

    `edges[(i, j)]` is the positive-review weight from i to j. Rows of C are normalised; a node with no outgoing
    reviews sends its weight to p. Trust can only flow out of the anchor, so a closed clique gets exactly 0.
    """
    node_set = set(nodes)
    present = [a for a in anchors if a in node_set]
    if not present:
        return {n: 0.0 for n in nodes}
    p = {n: (1.0 / len(present) if n in present else 0.0) for n in nodes}
    out: dict[str, dict[str, float]] = {n: {} for n in nodes}
    for (i, j), w in edges.items():
        if i in node_set and j in node_set and i != j and w > 0:
            out[i][j] = out[i].get(j, 0.0) + w
    rows = {i: ({j: w / sum(r.values()) for j, w in r.items()} if r else None) for i, r in out.items()}

    t = dict(p)
    for _ in range(max_rounds):
        dangling = sum(t[i] for i, r in rows.items() if r is None)
        nxt = {n: dangling * p[n] for n in nodes}
        for i, r in rows.items():
            if r:
                for j, c in r.items():
                    nxt[j] += c * t[i]
        nxt = {n: (1 - gamma) * nxt[n] + gamma * p[n] for n in nodes}
        change = max(abs(nxt[n] - t[n]) for n in nodes)
        t = nxt
        if change < tol:
            break
    top = max(t.values())
    return {n: (v / top if top > 0 else 0.0) for n, v in t.items()}


def reachable_from(anchors: set[str], edges: Iterable[tuple[str, str]]) -> set[str]:
    """Every node reachable from an anchor along directed edges (anchors included)."""
    adj: dict[str, set[str]] = {}
    for i, j in edges:
        adj.setdefault(i, set()).add(j)
    seen, stack = set(anchors), list(anchors)
    while stack:
        for j in adj.get(stack.pop(), ()):
            if j not in seen:
                seen.add(j)
                stack.append(j)
    return seen


# ---------- Clique detector ----------

MIN_CLIQUE_SIZE = 3
MIN_INTERNAL_RATIO = 0.5
SIGNUP_BURST_S = 300.0


@dataclass(frozen=True)
class AgentInfo:
    owner: str
    created_ts: float  # unix seconds


@dataclass(frozen=True)
class CliqueFinding:
    members: frozenset[str]
    internal_ratio: float
    shared_owner: str | None
    signup_span_s: float
    reasons: tuple[str, ...]
    penalise_outsiders: frozenset[str]   # outsiders proven to be part of it (framing check)
    spared_outsiders: frozenset[str]     # praised by the ring, but nothing proves they took part


def detect_cliques(agents: Mapping[str, AgentInfo], suspect_reviews: Sequence[tuple[str, str]],
                   trusted_edges: Iterable[tuple[str, str]], anchors: set[str]) -> list[CliqueFinding]:
    """Flag groups that mostly review each other, have no trust path from the anchor, and share an owner or a
    burst of sign-ups.

    `suspect_reviews` are (reviewer, subject) pairs for review attempts that had no valid receipt. Receipted reviews
    prove real, platform-checked work, so they are never suspect: the honest team cannot be flagged by them.
    `trusted_edges` are accepted positive reviews, used only for the anchor-reachability test.

    Framing check: a non-member who was praised by the ring is penalised only if it signed a review to a member or
    shares a member's owner. Otherwise anyone could get a rival penalised by praising it.
    """
    reachable = reachable_from(anchors, trusted_edges)
    writers = {r for r, _ in suspect_reviews if r in agents and r not in reachable}
    # Undirected components among unreachable writers, using only edges between them.
    adj: dict[str, set[str]] = {w: set() for w in writers}
    for r, s in suspect_reviews:
        if r in writers and s in writers and r != s:
            adj[r].add(s)
            adj[s].add(r)
    findings, seen = [], set()
    for start in sorted(writers):
        if start in seen:
            continue
        comp, stack = {start}, [start]
        while stack:
            for nb in adj[stack.pop()]:
                if nb not in comp:
                    comp.add(nb)
                    stack.append(nb)
        seen |= comp
        if len(comp) < MIN_CLIQUE_SIZE:
            continue
        written = [(r, s) for r, s in suspect_reviews if r in comp]
        internal = sum(1 for _, s in written if s in comp)
        ratio = internal / len(written)
        owners = [agents[m].owner for m in comp]
        top_owner = max(set(owners), key=owners.count)
        shared = top_owner if owners.count(top_owner) * 2 > len(comp) else None
        times = [agents[m].created_ts for m in comp]
        span = max(times) - min(times)
        if ratio < MIN_INTERNAL_RATIO or not (shared or span <= SIGNUP_BURST_S):
            continue
        reasons = [f"{internal}/{len(written)} of its unreceipted reviews stay inside the group",
                   "no trust path from the anchor"]
        reasons.append(f"majority share owner {shared}" if shared else f"all signed up within {span:.0f} s")
        member_owners = set(owners)
        praised = {s for _, s in written if s not in comp}
        guilty = {x for x in praised
                  if any(r == x and s in comp for r, s in suspect_reviews)
                  or (x in agents and agents[x].owner in member_owners)}
        findings.append(CliqueFinding(frozenset(comp), ratio, shared, span, tuple(reasons),
                                      frozenset(guilty), frozenset(praised - guilty)))
    return findings


# ---------- Circuit breaker ----------

def breaker_after(consecutive_failures: int, ok: bool, now_s: float, failures_to_open: int,
                  cooldown_s: float) -> tuple[int, float | None]:
    """New (consecutive_failures, open_until) after one attempt."""
    if ok:
        return 0, None
    n = consecutive_failures + 1
    return n, (now_s + cooldown_s if n >= failures_to_open else None)


def breaker_open(open_until: float | None, now_s: float) -> bool:
    return open_until is not None and now_s < open_until
