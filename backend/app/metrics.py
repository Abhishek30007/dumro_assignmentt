"""Measured values only: every number comes from SQL over rows written by real activity since the last demo reset.

A metric with no data yet is None, never a placeholder.
"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

DISCOVERY_P95_TARGET_MS = 50.0


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile: the smallest value with at least q% of the data at or below it."""
    if not values:
        return None
    rank = max(1, math.ceil(len(values) * q / 100))
    return round(sorted(values)[rank - 1], 3)


def _column(conn: sqlite3.Connection, sql: str, *args: Any) -> list[Any]:
    return [r[0] for r in conn.execute(sql, args)]


def _results_accepted_while_stopped(conn: sqlite3.Connection, since: int) -> int | None:
    """STEP_ACCEPTED events between a kill-switch press and its reset. None if it was never pressed."""
    stopped, pressed, bad = False, False, 0
    for (kind,) in conn.execute("SELECT type FROM audit_events WHERE seq > ? AND type IN ('KILL_SWITCH_ON', "
                                "'KILL_SWITCH_RESET', 'STEP_ACCEPTED') ORDER BY seq", (since,)):
        if kind == "STEP_ACCEPTED":
            bad += stopped
        else:
            stopped = kind == "KILL_SWITCH_ON"
            pressed = pressed or stopped
    return bad if pressed else None


def summary(conn: sqlite3.Connection, llm_enabled: bool) -> dict[str, Any]:
    since = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM audit_events WHERE type = 'DEMO_RESET'").fetchone()[0]
    events = dict(conn.execute("SELECT type, COUNT(*) FROM audit_events WHERE seq > ? GROUP BY type", (since,)).fetchall())
    runs = dict(conn.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall())
    attempts = dict(conn.execute("SELECT status, COUNT(*) FROM attempts GROUP BY status").fetchall())
    reviews = dict(conn.execute("SELECT status, COUNT(*) FROM reviews GROUP BY status").fetchall())
    ended = runs.get("completed", 0) + runs.get("failed", 0)
    completion = round(runs.get("completed", 0) / ended, 4) if ended else None

    latencies = _column(conn, "SELECT latency_ms FROM discoveries")
    p95 = percentile(latencies, 95)
    duplicates = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM attempts WHERE status = 'accepted' "
                              "GROUP BY idempotency_key HAVING COUNT(*) > 1)").fetchone()[0]
    attacks: dict[str, dict[str, int]] = {}
    for body in _column(conn, "SELECT body_json FROM audit_events WHERE type = 'ATTACK_REPORT' AND seq > ?", since):
        report = json.loads(body)
        tally = attacks.setdefault(report["attack_type"], {"run": 0, "blocked": 0})
        tally["run"] += 1
        tally["blocked"] += report["blocked"]
    required = [attacks.get(k) for k in ("impersonation", "fake-reviews", "bad-work")]
    blocked_kinds = sum(1 for t in required if t and t["blocked"] == t["run"])
    late = _results_accepted_while_stopped(conn, since)

    def target(name: str, goal: str, value: Any, met: bool | None) -> dict[str, Any]:
        return {"name": name, "goal": goal, "value": value, "met": met}

    return {
        "since_seq": since,
        "targets": [
            target("Task completion", "100%", completion, None if completion is None else completion == 1),
            target("Required attacks blocked", "3 of 3", f"{blocked_kinds} of {sum(1 for t in required if t)} run",
                   blocked_kinds == 3 if all(required) else None),
            target("Duplicate accepted results", "0", duplicates, duplicates == 0 if attempts else None),
            target("P95 discovery latency (ms)", f"under {DISCOVERY_P95_TARGET_MS:.0f}", p95,
                   None if p95 is None else p95 < DISCOVERY_P95_TARGET_MS),
            target("Results accepted while stopped", "0", late, None if late is None else late == 0),
        ],
        "runs": runs, "attempts": attempts, "reviews": reviews, "attacks": attacks,
        "discovery_latency_ms": {"n": len(latencies), "p50": percentile(latencies, 50), "p95": p95,
                                 "agents": conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]},
        "step_latency_ms": {skill: {"n": len(v), "p50": percentile(v, 50), "p95": percentile(v, 95)}
                            for skill in ("research", "author", "verify")
                            for v in [_column(conn, "SELECT a.latency_ms FROM attempts a JOIN steps s ON "
                                              "s.idempotency_key = a.idempotency_key WHERE a.status = 'accepted' "
                                              "AND s.capability = ?", skill)]},
        "security_violations": events.get("SECURITY_VIOLATION", 0),
        "llm": {"enabled": llm_enabled, "fallbacks": events.get("LLM_FALLBACK", 0), "token_cost": None},
    }
