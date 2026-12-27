"""Database side of governance: agent status changes and the kill switch. The rules are in governance.py."""

from __future__ import annotations

import sqlite3
from typing import Any

from . import audit, db, governance


def set_agent_status(conn: sqlite3.Connection, agent_id: str, action: str) -> dict[str, Any]:
    """Apply pause/resume/terminate/unquarantine. Raises KeyError (unknown agent) or ValueError (not allowed)."""
    with db.transaction(conn):
        row = conn.execute("SELECT status FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        if row is None:
            raise KeyError(agent_id)
        new = governance.transition(row["status"], action)
        conn.execute("UPDATE agents SET status = ? WHERE agent_id = ?", (new, agent_id))
        ev = audit.append(conn, f"AGENT_{action.upper()}", {"agent_id": agent_id, "from": row["status"], "to": new})
    return {"agent_id": agent_id, "status": new, "audit_seq": ev["seq"]}


def kill_switch_on(conn: sqlite3.Connection) -> bool:
    return db.get_state(conn, "kill_switch") == "on"


def set_kill_switch(conn: sqlite3.Connection, on: bool) -> dict[str, Any]:
    """Turning it on halts running runs at their next guard. Turning it off returns the halted runs' ids."""
    with db.transaction(conn):
        conn.execute("INSERT INTO system_state (key, value) VALUES ('kill_switch', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("on" if on else "off",))
        halted = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE status = 'halted'")]
        if not on:
            conn.execute("UPDATE runs SET status = 'running' WHERE status = 'halted'")
        ev = audit.append(conn, "KILL_SWITCH_ON" if on else "KILL_SWITCH_RESET",
                          {"resumed_runs": [] if on else halted})
    return {"kill_switch": "on" if on else "off", "resumed_runs": [] if on else halted, "audit_seq": ev["seq"]}
