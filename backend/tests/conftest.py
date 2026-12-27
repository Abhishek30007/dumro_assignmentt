"""Shared fixtures: a fresh app + database per test, and helpers to sign as seeded or attacker agents."""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import crypto, db, reviews, seed, trust
from app.config import Params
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
                 permissions: list[str] | None = None, description: str = "test agent",
                 key_name: str | None = None) -> dict[str, Any]:
        card = seed.build_card(self.key(key_name or name), name, owner, capabilities or ["author"], description,
                               permissions if permissions is not None else seed.ALL_PERMISSIONS)
        r = self.client.post("/agents", json=card)
        assert r.status_code == 201, r.text
        return r.json()

    def op(self, path: str, body: dict[str, Any] | None = None):
        """POST to an operator route with the operator token."""
        return self.client.post(path, json=body, headers={"X-Operator-Token": self.token})

    def run(self, topic: str = "ipv4-subnetting", **body: Any) -> dict[str, Any]:
        """Run the real pipeline to the end through the API and return the (last) run."""
        r = self.op("/runs?wait=true", {"topic": topic, **body})
        assert r.status_code == 202, r.text
        return self.client.get(f"/runs/{r.json()['run_ids'][-1]}").json()

    def set_status(self, name: str, status: str) -> None:
        c = self.conn()
        c.execute("UPDATE agents SET status = ? WHERE agent_id = ?", (status, self.agent_id(name)))
        c.close()

    def complete_run(self, roles: dict[str, str], stakes: str = "standard", review: bool = True) -> str:
        """Builds a completed, verified run directly, for reputation tests that do not need the pipeline. Each agent (name -> skill) gets an
        accepted attempt and one success; receipts are issued; every participant reviews every other through the
        real POST /reviews route."""
        run_id = secrets.token_hex(8)
        ids = {name: self.agent_id(name) for name in roles}
        c, params = self.conn(), self.app.state.params
        with db.transaction(c):
            c.execute("INSERT INTO runs (run_id, topic, stakes, status, created_at) VALUES (?, 'test', ?, "
                      "'completed', ?)", (run_id, stakes, crypto.utc_now().isoformat()))
            for name, skill in roles.items():
                trust.record_attempt(c, ids[name], "accepted", params, run_id=run_id)
                trust.add_evidence(c, ids[name], skill, "success", 1.0, "verified", params, run_id=run_id)
            receipts = reviews.issue_receipts(c, self.app.state.server_key, run_id, list(ids.values()))
        c.close()
        if review:
            by_id = {v: k for k, v in ids.items()}
            for r in receipts:
                resp = self.review(by_id[r["reviewer_id"]], r["subject_id"], 5, r)
                assert resp.status_code == 201, resp.text
        return run_id

    def review(self, reviewer: str, subject_id: str, rating: int, receipt: dict[str, Any] | None):
        payload = {"action": "review", "subject_id": subject_id, "rating": rating, "receipt": receipt}
        return self.client.post("/reviews", json=self.envelope(reviewer, payload))

    def discover(self, requester: str, capability: str, run_id: str | None = None):
        payload = {"action": "discover", "capability": capability, **({"run_id": run_id} if run_id else {})}
        return self.client.post("/discover", json=self.envelope(requester, payload))

    def rep(self, name: str) -> dict[str, Any]:
        return next(a for a in self.client.get("/reputation").json() if a["agent_id"] == self.agent_id(name))

    def events(self, type_: str | None = None) -> list[dict[str, Any]]:
        params = {"limit": 1000, **({"type": type_} if type_ else {})}
        return self.client.get("/audit", params=params).json()


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    app = create_app(tmp_path, Params(retry_base_ms=1), auto_resume=False)
    with TestClient(app) as client:   # one event loop for the whole test, instead of one per request
        yield Ctx(app, client, tmp_path, app.state.operator_token)
