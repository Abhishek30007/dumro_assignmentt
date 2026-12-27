"""Demo helpers: reset the network to a known start, and register a new agent that runs in this process."""

from __future__ import annotations

import dataclasses
from typing import Any

from . import audit, control, crypto, db, pipeline, registry, seed

BOOTSTRAP_RUNS = 2
# Children before parents. Kept on purpose: audit_events (the log is never erased) and nonces (replays stay blocked).
WIPED_TABLES = ("discoveries", "reviews", "receipts", "skill_evidence", "attempts", "steps", "circuit_breakers", "runs",
                "agent_permissions", "agents")


def bootstrap(env: pipeline.Env) -> list[str]:
    """Earn starting reputation with real runs. Demo pacing is skipped so start-up is quick."""
    fast = dataclasses.replace(env, params=dataclasses.replace(env.params, step_delay_ms=0))
    return pipeline.bootstrap(fast, BOOTSTRAP_RUNS)


def bootstrap_if_empty(env: pipeline.Env) -> None:
    conn = db.connect(env.db_path)
    empty = conn.execute("SELECT 1 FROM runs LIMIT 1").fetchone() is None
    conn.close()
    if empty:
        bootstrap(env)


def reset(env: pipeline.Env) -> dict[str, Any]:
    """Stop all work, wipe everything except the audit log, re-seed the four agents and run the bootstrap tasks."""
    conn = db.connect(env.db_path)
    try:
        control.set_kill_switch(conn, True)
        for lock in list(env.run_locks.values()):    # each worker stops at its next guard, then lets go
            with lock:
                pass
        keep = {s["name"] for s in seed.SEED_AGENTS} | {"server"}
        extra = [r["name"] for r in conn.execute("SELECT name FROM agents") if r["name"] not in keep]
        with db.transaction(conn):
            for table in WIPED_TABLES:
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM system_state")
            audit.append(conn, "DEMO_RESET", {"agents_removed": len(extra)})
        for name in extra:
            if pipeline.KEY_FILE_NAME.fullmatch(name):
                (env.keys_dir / f"{name}.key").unlink(missing_ok=True)
        env.behaviours.clear()
        env.run_locks.clear()
        seed.seed_agents(conn, env.keys_dir)
        run_ids = bootstrap(env)
        statuses = {r: conn.execute("SELECT status FROM runs WHERE run_id = ?", (r,)).fetchone()[0] for r in run_ids}
        return {"bootstrap_runs": statuses}
    finally:
        conn.close()


def register_agent(env: pipeline.Env, name: str, capabilities: list[str]) -> dict[str, Any]:
    """Create a key and a self-signed card for a new honest agent. It starts at 0.50 like any stranger."""
    if not pipeline.KEY_FILE_NAME.fullmatch(name):
        raise registry.RegistrationError(422, "name may use letters, digits, - and _ (64 at most)")
    if (env.keys_dir / f"{name}.key").exists():
        raise registry.RegistrationError(409, "an agent with this name already runs here")
    key = crypto.new_private_key()
    card = seed.build_card(key, name, f"owner:{name.lower()}"[:64], capabilities, "Registered live during the demo.",
                           seed.ALL_PERMISSIONS)
    conn = db.connect(env.db_path)
    try:
        agent = registry.register(conn, card)
    finally:
        conn.close()
    (env.keys_dir / f"{name}.key").write_text(crypto.private_key_to_hex(key), encoding="ascii")
    return {k: v for k, v in agent.items() if k != "card"}
