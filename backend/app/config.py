"""Tunable trust parameters, read once from the environment (see .env.example). Pure modules take these as args."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Params:
    trust_threshold: float = 0.45       # minimum skill trust T to be eligible
    eigentrust_anchor: float = 0.20     # gamma: weight on the pre-trusted anchor
    bad_work_penalty: float = 3.0       # added to beta per confirmed bad result
    success_half_life_days: float = 30.0  # successes decay; penalties never do
    breaker_failures: int = 2           # consecutive failures that open the breaker
    breaker_cooldown_s: int = 60
    probation_max_successes: int = 3    # "newcomer" = fewer verified successes than this in the skill
    step_timeout_s: float = 10.0        # an agent call slower than this is a timeout
    tries_per_agent: int = 2            # crashes and timeouts are retried once with the same agent
    retry_base_ms: float = 200.0        # backoff: retry_base_ms * 2**(try - 1)
    step_delay_ms: float = 0.0          # demo pacing so a person can press stop; excluded from latency
    max_reworks: int = 2                # verifier rejections allowed per run before it fails
    max_selections: int = 5             # failovers allowed per step


def load_params() -> Params:
    return Params(
        trust_threshold=float(os.environ.get("TRUST_THRESHOLD", "0.45")),
        eigentrust_anchor=float(os.environ.get("EIGENTRUST_ANCHOR", "0.20")),
        bad_work_penalty=float(os.environ.get("BAD_WORK_PENALTY", "3.0")),
        step_delay_ms=float(os.environ.get("STEP_DELAY_MS", "0")),
    )
