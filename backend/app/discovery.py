"""Pure partner discovery: filters with recorded reasons, then a weighted score (docs/HLD.md section 6).

    Score = 0.50*T_skill + 0.25*E_global + 0.15*R_availability + 0.10*S_latency

Every candidate comes back with its score parts and, if excluded, every reason. Agents cannot declare any input.
Standard ties go to more verified successes, then the earliest registered, then the lower agent_id.
The probation slot goes to the newcomer with the fewest verified successes; ties go to the most recently
registered, then the lower agent_id. Both orders are deterministic. Within one batch of probation runs, the
newcomer that passed the previous run keeps the slot, so a batch is one agent's probation from start to finish.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

WEIGHTS = {"T": 0.50, "E": 0.25, "R": 0.15, "S": 0.10}
REQUIRED_PERMISSION = "task:execute"


@dataclass(frozen=True)
class Candidate:
    agent_id: str
    name: str
    owner: str
    capabilities: tuple[str, ...]
    permissions: tuple[str, ...]
    status: str
    breaker_open: bool
    T: float
    E: float
    R: float
    S: float
    verified_successes: int     # in the requested skill
    created_ts: float = 0.0     # registration time, unix seconds


@dataclass(frozen=True)
class Request:
    capability: str
    requester_id: str
    run_participants: tuple[str, ...] = ()        # agents already working in this run (requester included)
    participant_owners: tuple[str, ...] = ()      # their owners, for verifier independence
    failed_this_step: tuple[str, ...] = ()        # rejected, crashed, timed out or discarded on this very step
    probation_slot_open: bool = False             # probation run whose single newcomer step is not used yet
    probation_incumbent: str | None = None        # newcomer that passed the previous run of the same batch


@dataclass
class Scored:
    agent_id: str
    name: str
    parts: dict[str, float]
    weighted: dict[str, float]
    score: float
    verified_successes: int
    newcomer: bool
    created_ts: float
    reasons: list[str] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        return not self.reasons


def score(c: Candidate) -> tuple[dict[str, float], dict[str, float], float]:
    parts = {"T": c.T, "E": c.E, "R": c.R, "S": c.S}
    weighted = {k: round(WEIGHTS[k] * v, 6) for k, v in parts.items()}
    return parts, weighted, round(sum(WEIGHTS[k] * v for k, v in parts.items()), 6)


def exclusion_reasons(c: Candidate, req: Request, threshold: float) -> list[str]:
    reasons = []
    if req.capability not in c.capabilities:
        reasons.append(f"lacks capability {req.capability}")
    if REQUIRED_PERMISSION not in c.permissions:
        reasons.append(f"not granted {REQUIRED_PERMISSION}")
    if c.status != "active":
        reasons.append(f"status is {c.status}")
    if c.breaker_open:
        reasons.append("circuit breaker open")
    if c.T < threshold:
        reasons.append(f"skill trust {c.T:.3f} below threshold {threshold:.2f}")
    if c.agent_id in req.run_participants:
        reasons.append("already in this run")
    if c.agent_id in req.failed_this_step:
        reasons.append("already failed this step")
    if req.capability == "verify" and c.owner in req.participant_owners:
        reasons.append(f"shares owner {c.owner} with an agent in this run")
    return reasons


def _rank_key(s: Scored) -> tuple[float, int, float, str]:
    return (-s.score, -s.verified_successes, s.created_ts, s.agent_id)


def _probation_key(s: Scored, incumbent: str | None) -> tuple[bool, int, float, str]:
    return (s.agent_id != incumbent, s.verified_successes, -s.created_ts, s.agent_id)


def rank(candidates: Sequence[Candidate], req: Request, threshold: float,
         probation_max_successes: int = 3) -> dict[str, Any]:
    """Return the full rationale: mode, selected agent (or None), and every candidate with parts and reasons."""
    scored = []
    for c in candidates:
        parts, weighted, total = score(c)
        scored.append(Scored(c.agent_id, c.name, parts, weighted, total, c.verified_successes,
                             c.verified_successes < probation_max_successes, c.created_ts,
                             exclusion_reasons(c, req, threshold)))
    scored.sort(key=_rank_key)
    eligible = [s for s in scored if s.eligible]
    # The probation slot goes to the least-proven eligible newcomer, newest first. Without this, team agents with
    # 1-2 bootstrap successes, or an idle backup, would win the slot and a real newcomer would never get work.
    newcomers = sorted((s for s in eligible if s.newcomer), key=lambda s: _probation_key(s, req.probation_incumbent))

    if req.probation_slot_open and newcomers:
        mode, pool = "probation", newcomers
    else:
        mode, pool = "standard", eligible
    selected = pool[0] if pool else None
    return {
        "capability": req.capability,
        "mode": mode,
        "threshold": threshold,
        "weights": WEIGHTS,
        "selected": selected.agent_id if selected else None,
        "candidates": [{**asdict(s), "eligible": s.eligible} for s in scored],
    }
