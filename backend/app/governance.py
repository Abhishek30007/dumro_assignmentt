"""Pure governance rules: agent status transitions and the "may this agent's work count?" guard.

The pipeline calls `may_work` twice per step: before execution, and again inside the same SQLite transaction that
saves the result. A pause, terminate or kill switch pressed mid-step therefore always wins, and late output is
discarded.
"""

from __future__ import annotations

KILL_REASON = "kill switch is on"

# action -> (statuses it may start from, resulting status)
TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "pause": (frozenset({"active"}), "paused"),
    "resume": (frozenset({"paused"}), "active"),
    "terminate": (frozenset({"active", "paused", "quarantined"}), "terminated"),
    "unquarantine": (frozenset({"quarantined"}), "active"),
}


def transition(current: str, action: str) -> str:
    """New status, or ValueError if the action is not allowed from `current`. Terminated is final."""
    if action not in TRANSITIONS:
        raise ValueError(f"unknown action {action!r}")
    allowed_from, result = TRANSITIONS[action]
    if current not in allowed_from:
        raise ValueError(f"cannot {action} an agent that is {current}")
    return result


def may_work(agent_status: str | None, kill_switch_on: bool) -> tuple[bool, str]:
    """(allowed, reason). The kill switch beats everything; then the agent must exist and be active."""
    if kill_switch_on:
        return False, KILL_REASON
    if agent_status is None:
        return False, "agent not registered"
    if agent_status != "active":
        return False, f"agent is {agent_status}"
    return True, "ok"
