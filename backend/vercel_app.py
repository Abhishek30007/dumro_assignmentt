"""Hosted demo entry point (Vercel). Local and Docker runs do not use this file.

The normal app hands operator powers to its one local user. In public that would let any visitor stop or reset the
demo for everyone, so here each browser gets its own private AgentMesh: own database, agents, keys and operator token.
A visitor is the random `am_visitor` cookie that index.html sets.

The host may run several server instances, and two HTTP requests from one page can reach different ones. A WebSocket
stays on one instance, so the page sends every API call through a single socket (frontend/src/tunnel.ts). Data sits in
that instance's temporary folder, so a visitor's network starts fresh when the host recycles it.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

os.environ.setdefault("STEP_DELAY_MS", "900")
from app.main import create_app  # noqa: E402

MAX_VISITORS = 40
MAX_IN_FLIGHT = 16
MAX_MESSAGE_CHARS = 20_000
SOCKET_LIFETIME_S = 270   # the host cuts sockets at 300 s; closing first keeps this instance, and its data, alive
VISITOR_ID = re.compile(r"[0-9a-f]{32}")


class Call(BaseModel):
    """One API call from the page."""
    model_config = ConfigDict(extra="forbid")
    id: int
    method: Literal["GET", "POST"]
    path: str = Field(pattern=r"^/[^/]")
    body: Any = None
    token: str | None = None


@dataclass
class Visitor:
    data_dir: Path
    app: FastAPI | None = None
    sockets: int = 0
    last_used: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def load(self) -> FastAPI:
        with self.lock:   # two tabs may arrive together
            if self.app is None:
                self.app = create_app(self.data_dir)
            return self.app


ROOT = Path(tempfile.mkdtemp(prefix="agentmesh-"))
visitors: dict[str, Visitor] = {}   # only touched on the event loop


def claim(visitor_id: str) -> Visitor | None:
    """Find or add a visitor. At the limit, the longest-idle one is dropped; None if nobody is idle."""
    if visitor_id not in visitors:
        if len(visitors) >= MAX_VISITORS:
            idle = [k for k, v in visitors.items() if not v.sockets]
            if not idle:
                return None
            old = visitors.pop(min(idle, key=lambda k: visitors[k].last_used))
            if old.app is not None:
                old.app.state.keepalive.close()
            shutil.rmtree(old.data_dir, ignore_errors=True)
        visitors[visitor_id] = Visitor(Path(tempfile.mkdtemp(dir=ROOT)))
    return visitors[visitor_id]


app = FastAPI(title="AgentMesh live demo", docs_url=None, redoc_url=None, openapi_url=None)


@app.websocket("/api/tunnel")
async def tunnel(ws: WebSocket, resume: bool = False) -> None:
    """`resume` means the page is replacing an ageing socket: refuse unless this instance holds its network."""
    visitor_id = ws.cookies.get("am_visitor", "")
    origin_host = urlsplit(ws.headers.get("origin", "")).netloc
    if not VISITOR_ID.fullmatch(visitor_id) or origin_host not in (ws.headers.get("host"),
                                                                 ws.headers.get("x-forwarded-host")):
        await ws.close(1008)
        return
    visitor = claim(visitor_id) if not resume or visitor_id in visitors else None
    if visitor is None:
        await ws.close(1013)
        return
    visitor.sockets += 1
    tasks: set[asyncio.Task[None]] = set()
    try:
        await ws.accept()
        transport = httpx.ASGITransport(await asyncio.to_thread(visitor.load), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=None) as api:

            async def answer(call: Call) -> None:
                res = await api.request(call.method, call.path, json=call.body,
                                        headers={"x-operator-token": call.token} if call.token else {})
                await ws.send_json({"id": call.id, "status": res.status_code, "body": res.text})

            deadline = time.monotonic() + SOCKET_LIFETIME_S
            while (left := deadline - time.monotonic()) > 0:
                try:
                    text = await asyncio.wait_for(ws.receive_text(), left)
                except TimeoutError:
                    break
                if len(text) > MAX_MESSAGE_CHARS or len(tasks) >= MAX_IN_FLIGHT:
                    break
                task = asyncio.create_task(answer(Call.model_validate_json(text)))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            if tasks:
                await asyncio.wait(tasks, timeout=15)
            await ws.close(1001)
    except (WebSocketDisconnect, ValidationError, RuntimeError):   # RuntimeError: the page left mid-send
        pass
    finally:
        for task in tasks:
            task.cancel()
        visitor.sockets -= 1
        visitor.last_used = time.monotonic()
