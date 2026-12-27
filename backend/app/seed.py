"""The four honest seeded agents. Keys are generated on first start into the git-ignored data folder.

Each agent has its own owner_principal, so the verifier-owner independence rule never collides with the team.
Starting reputation is not set here: it is earned by bootstrap tasks (Section 3/5).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import crypto, db, registry

ANCHOR_NAME = "Vera-Verifier"  # pre-trusted anchor, pinned by agent_id in system_state
ALL_PERMISSIONS = ["corpus:read", "discovery:request", "review:submit", "task:execute"]

SEED_AGENTS: list[dict[str, Any]] = [
    {"name": "Atlas-Researcher", "owner_principal": "owner:atlas-lab", "capabilities": ["research"],
     "description": "Extracts facts from the course corpus with exact snippet citations."},
    {"name": "Quill-Author", "owner_principal": "owner:quill-press", "capabilities": ["author"],
     "description": "Turns cited facts into study notes and three quiz questions with answer keys."},
    {"name": "Vera-Verifier", "owner_principal": "owner:vera-audit", "capabilities": ["verify"],
     "description": "Checks schema, citations and recomputes quiz answers. Pre-trusted anchor."},
    {"name": "Juno-Backup", "owner_principal": "owner:juno-ops", "capabilities": ["research", "author", "verify"],
     "description": "Honest backup that can take over any role when another agent fails."},
]


def load_or_create_key(keys_dir: Path, name: str) -> Ed25519PrivateKey:
    path = keys_dir / f"{name}.key"
    if path.exists():
        return crypto.private_key_from_hex(path.read_text(encoding="ascii").strip())
    keys_dir.mkdir(parents=True, exist_ok=True)
    key = crypto.new_private_key()
    path.write_text(crypto.private_key_to_hex(key), encoding="ascii")
    return key


def build_card(key: Ed25519PrivateKey, name: str, owner_principal: str, capabilities: list[str],
               description: str, requested_permissions: list[str]) -> dict[str, Any]:
    pub = crypto.public_key_hex(key)
    return crypto.sign_card(key, {
        "agent_id": crypto.agent_id_for(pub), "name": name, "owner_principal": owner_principal,
        "public_key": pub, "capabilities": capabilities, "requested_permissions": requested_permissions,
        "description": description, "issued_at": crypto.utc_now().isoformat(),
    })


def seed_agents(conn: sqlite3.Connection, keys_dir: Path) -> dict[str, str]:
    """Register any seeded agent not yet in the database. Returns {name: agent_id}."""
    ids: dict[str, str] = {}
    for spec in SEED_AGENTS:
        key = load_or_create_key(keys_dir, spec["name"])
        agent_id = crypto.agent_id_for(crypto.public_key_hex(key))
        if registry.get_agent(conn, agent_id) is None:
            registry.register(conn, build_card(key, spec["name"], spec["owner_principal"], spec["capabilities"],
                                               spec["description"], ALL_PERMISSIONS))
        ids[spec["name"]] = agent_id
    with db.transaction(conn):
        conn.execute("INSERT OR IGNORE INTO system_state (key, value) VALUES ('anchor_id', ?)",
                     (ids[ANCHOR_NAME],))
    return ids
