"""Pure Trust Replay: re-run recorded partner choices under different trust settings (docs/HLD.md section 10).

Every discovery stored its inputs plus `as_of`: the last evidence and review it could see. That is enough to rebuild
T and E exactly, so with unchanged settings the replay must reproduce every recorded choice (`baseline_matches`).

Limit: if another agent would have been picked, its work never happened, so that outcome is unknown. Later choices are
replayed from what was really recorded, not from an imagined history.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import discovery, reputation


@dataclass(frozen=True)
class Settings:
    threshold: float
    anchor: float
    penalty: float


@dataclass(frozen=True)
class History:
    """Plain rows. evidence: {id, agent_id, skill, kind, weight, created_ts}; reviews: {id, reviewer_id, subject_id}."""
    decisions: Sequence[Mapping[str, Any]]    # {id, run_id, step_index, capability, selected_id, inputs}
    evidence: Sequence[Mapping[str, Any]]
    reviews: Sequence[Mapping[str, Any]]
    anchors: frozenset[str]


def rerank(decision: Mapping[str, Any], h: History, settings: Settings | None = None) -> dict[str, Any]:
    """The full rationale for one recorded choice. `settings=None` uses the ones in force at the time."""
    inputs = decision["inputs"]
    as_of, was = inputs["as_of"], inputs["params"]
    s = settings or Settings(was["trust_threshold"], was["eigentrust_anchor"], was["bad_work_penalty"])
    scale = s.penalty / was["bad_work_penalty"]      # an operator's custom penalty keeps its relative size

    edges: dict[tuple[str, str], float] = {}
    for r in h.reviews:
        if r["id"] <= as_of["review_id"]:
            key = (r["reviewer_id"], r["subject_id"])
            edges[key] = edges.get(key, 0.0) + 1.0
    E = reputation.eigentrust([c["agent_id"] for c in inputs["candidates"]], edges, set(h.anchors), s.anchor)

    candidates = []
    for c in inputs["candidates"]:
        seen = [reputation.Evidence(e["kind"], e["weight"] * (scale if e["kind"] == "penalty" else 1.0),
                                    (as_of["now_s"] - e["created_ts"]) / 86400)
                for e in h.evidence if e["agent_id"] == c["agent_id"] and e["skill"] == decision["capability"]
                and e["id"] <= as_of["evidence_id"]]
        T = reputation.skill_trust(seen, was["success_half_life_days"])
        candidates.append(discovery.Candidate(**{**c, "T": round(T, 6), "E": round(E[c["agent_id"]], 6)}))
    return discovery.rank(candidates, discovery.Request(**inputs["request"]), s.threshold,
                          was["probation_max_successes"])


def simulate(h: History, settings: Settings) -> dict[str, Any]:
    rows, matches = [], 0
    for d in h.decisions:
        baseline, new = rerank(d, h), rerank(d, h, settings)
        matches += baseline["selected"] == d["selected_id"]
        ok_before = {c["agent_id"] for c in baseline["candidates"] if c["eligible"]}
        ok_after = {c["agent_id"] for c in new["candidates"] if c["eligible"]}
        changed = new["selected"] != d["selected_id"]
        rows.append({
            "discovery_id": d["id"], "run_id": d["run_id"], "step_index": d["step_index"],
            "capability": d["capability"], "recorded": d["selected_id"], "simulated": new["selected"],
            "changed": changed, "outcome": "outcome unknown" if changed else "as recorded",
            "newly_excluded": sorted(ok_before - ok_after), "newly_eligible": sorted(ok_after - ok_before)})
    return {"decisions": len(rows), "changed": sum(r["changed"] for r in rows), "baseline_matches": matches,
            "rows": rows}
