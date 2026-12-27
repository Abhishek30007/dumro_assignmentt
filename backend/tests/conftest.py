"""Shared fixtures: a fresh app + database per test, and helpers to sign as seeded or attacker agents."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import crypto, db, seed
from app.main import create_app


@dataclass
class Ctx:
    app: FastAPI
    client: TestClient
    data_dir: Path
    token: str

    def key(self, name: str) -> Ed25519PrivateKey:
        return seed.load_or_create_key(self.data_dir / "keys", name)

    def agent_id(self, name: str) -> str:
        return crypto.agent_id_for(crypto.public_key_hex(self.key(name)))

    def conn(self) -> sqlite3.Connection:
        return db.connect(self.app.state.db_path)

    def envelope(self, signer: str, payload: dict[str, Any], sender: str | None = None,
                 now: datetime | None = None, nonce: str | None = None) -> dict[str, Any]:
        """Envelope signed with `signer`'s key, claiming to be from `sender` (default: the signer)."""
        return crypto.make_envelope(self.key(signer), sender or self.agent_id(signer), payload, now=now, nonce=nonce)

    def register(self, name: str, owner: str = "owner:test", capabilities: list[str] | None = None,
                 permissions: list[str] | None = None, description: str = "test agent") -> dict[str, Any]:
        card = seed.build_card(self.key(name), name, owner, capabilities or ["author"], description,
                               permissions if permissions is not None else seed.ALL_PERMISSIONS)
        r = self.client.post("/agents", json=card)
        assert r.status_code == 201, r.text
        return r.json()

    def set_status(self, name: str, status: str) -> None:
        c = self.conn()
        c.execute("UPDATE agents SET status = ? WHERE agent_id = ?", (status, self.agent_id(name)))
        c.close()

    def events(self, type_: str | None = None) -> list[dict[str, Any]]:
        params = {"limit": 1000, **({"type": type_} if type_ else {})}
        return self.client.get("/audit", params=params).json()


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    app = create_app(tmp_path)
    return Ctx(app, TestClient(app), tmp_path, app.state.operator_token)
