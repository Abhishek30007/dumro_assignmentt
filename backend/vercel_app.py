"""Hosted demo entry point (Vercel). Local and Docker runs do not use this file.

The normal app hands operator powers to its one local user. In public that would let any visitor stop or reset the
demo for everyone, so here each browser tab gets its own private AgentMesh.

The host runs several server instances, may send each request to a different one, and deletes their temporary files at
will. So no instance is trusted to remember anything. After each change the page receives a snapshot of its network and
a version number. An instance that does not hold that version answers `need_state`, and the page repeats the call with
the snapshot (frontend/src/hosted.ts). If a snapshot cannot be read, the visitor gets a fresh network, not an error.

A snapshot holds the throwaway keys of that visitor's own test agents. Changing it only affects their own copy.
Work finishes before the answer is sent, because the host may freeze background threads afterwards.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

os.environ["STEP_DELAY_MS"] = "0"
from app import db, demo, pipeline  # noqa: E402
from app.main import create_app  # noqa: E402

MAX_CACHED = 20
MAX_STATE_CHARS = 4_000_000        # the host refuses bodies above 4.5 MB
MAX_STATE_BYTES = 40_000_000       # after unpacking


class Call(BaseModel):
    """One API call from the page."""
    model_config = ConfigDict(extra="forbid")
    method: Literal["GET", "POST"]
    path: str = Field(pattern=r"^/[^/]", max_length=2000)
    body: Any = None
    token: str | None = None
    version: str | None = None
    state: str | None = Field(None, max_length=MAX_STATE_CHARS)


@dataclass
class Network:
    data_dir: Path
    app: FastAPI
    token: str      # the visitor's operator token; stays the same when another instance restores the network
    lock: threading.Lock = field(default_factory=threading.Lock)
    closed: bool = False

    def request(self, call: Call) -> tuple[int, str]:
        real = self.app.state.operator_token      # new each time the app is created, so it is swapped in here
        headers = {"x-operator-token": real if call.token == self.token else call.token} if call.token else {}
        path = "/runs?wait=true" if (call.method, call.path) == ("POST", "/runs") else call.path

        async def go() -> httpx.Response:
            transport = httpx.ASGITransport(self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=None) as api:
                return await api.request(call.method, path, json=call.body, headers=headers)
        res = asyncio.run(go())
        if call.method == "POST":
            pipeline.resume_unfinished(self.app.state.pipeline)     # waits for runs a route left in the background
        return res.status_code, res.text.replace(real, self.token) if path == "/operator/session" else res.text

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.app.state.keepalive.close()
            shutil.rmtree(self.data_dir, ignore_errors=True)


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]


def save(net: Network) -> str:
    env = net.app.state.pipeline
    conn = net.app.state.keepalive
    state = {"token": net.token,
             "tables": {t: [list(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in _tables(conn)},
             "keys": {p.stem: p.read_text(encoding="ascii") for p in env.keys_dir.glob("*.key")},
             "behaviours": env.behaviours}
    return base64.b64encode(zlib.compress(json.dumps(state).encode())).decode()


def load(packed: str | None) -> Network:
    """A network from a snapshot, or a new one that has already done its bootstrap runs."""
    data_dir = Path(tempfile.mkdtemp(prefix="agentmesh-"))
    try:
        state: dict[str, Any] = {"token": uuid.uuid4().hex, "tables": {}, "keys": {}, "behaviours": {}}
        if packed:
            state = json.loads(zlib.decompressobj().decompress(base64.b64decode(packed), MAX_STATE_BYTES))
        (data_dir / "keys").mkdir()
        for name, key in state["keys"].items():
            if not pipeline.KEY_FILE_NAME.fullmatch(name):
                raise ValueError("bad key name")
            (data_dir / "keys" / f"{name}.key").write_text(key, encoding="ascii")
        conn = db.connect(data_dir / "agentmesh.db")
        try:
            db.init_schema(conn)
            conn.execute("PRAGMA foreign_keys=OFF")     # tables are filled in name order
            with db.transaction(conn):
                for table in _tables(conn):             # table names come from our schema, never from the snapshot
                    for row in state["tables"].get(table, []):
                        conn.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
        finally:
            conn.close()
        app = create_app(data_dir, auto_resume=False)
        app.state.pipeline.behaviours.update({k: str(v) for k, v in state["behaviours"].items()})
        demo.bootstrap_if_empty(app.state.pipeline)
        return Network(data_dir, app, str(state["token"]))
    except Exception:
        shutil.rmtree(data_dir, ignore_errors=True)
        raise


cache: OrderedDict[str, Network] = OrderedDict()    # version -> network, oldest use first
cache_lock = threading.Lock()


def remember(version: str, net: Network) -> None:
    with cache_lock:
        if net.closed:
            return
        same = cache.pop(version, None)     # two reads may have restored the same snapshot
        cache[version] = net
        old = [same] if same not in (None, net) else []
        old += [cache.popitem(last=False)[1] for _ in range(len(cache) - MAX_CACHED)]
    for o in old:
        o.close()


app = FastAPI(title="AgentMesh live demo", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/call")
def handle(call: Call) -> dict[str, Any]:
    changes = call.method == "POST"
    with cache_lock:    # a change takes the network out, so a repeated call starts from the page's snapshot again
        net = (cache.pop if changes else cache.get)(call.version or "", None)
    version = call.version if net else None
    if net is None:
        if call.version and not call.state:
            return {"need_state": True}
        try:
            net = load(call.state)
            version = call.version if call.state else None
        except Exception:       # a damaged or outdated snapshot
            net = load(None)
    with net.lock:
        if net.closed:      # dropped to make room just now
            return {"need_state": True}
        status, body = net.request(call)
        fresh = changes or version is None
        version = uuid.uuid4().hex if fresh else version
        state = save(net) if fresh else None
    remember(version, net)
    return {"status": status, "body": body, "version": version, "state": state}
