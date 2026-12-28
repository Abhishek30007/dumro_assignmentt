"""Hosted demo entry point (Vercel). Local and Docker runs do not use this file.

The normal app hands operator powers to its one local user. In public that would let any visitor stop or reset the
demo for everyone, so here each browser gets its own private AgentMesh: own database, agents, keys and operator token.
A visitor is the random `am_visitor` cookie that index.html sets. Data sits in the temporary folder of one server
instance, so a visitor's network starts fresh when the host recycles that instance.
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
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketClose

os.environ.setdefault("STEP_DELAY_MS", "900")
from app.main import create_app  # noqa: E402

MAX_VISITORS = 40
VISITOR_ID = re.compile(r"[0-9a-f]{32}")


@dataclass
class Visitor:
    data_dir: Path
    app: FastAPI | None = None
    open_requests: int = 0
    last_used: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def load(self) -> FastAPI:
        with self.lock:   # the page's first requests arrive together
            if self.app is None:
                self.app = create_app(self.data_dir)
            return self.app


class PerVisitor:
    """Sends each request to its visitor's own app. The visitor table is only touched on the event loop."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.visitors: dict[str, Visitor] = {}

    def claim(self, visitor_id: str) -> Visitor | None:
        """Find or add a visitor. At the limit, the longest-idle one is dropped; None if nobody is idle."""
        if visitor_id not in self.visitors:
            if len(self.visitors) >= MAX_VISITORS:
                idle = [k for k, v in self.visitors.items() if not v.open_requests]
                if not idle:
                    return None
                old = self.visitors.pop(min(idle, key=lambda k: self.visitors[k].last_used))
                if old.app is not None:
                    old.app.state.keepalive.close()
                shutil.rmtree(old.data_dir, ignore_errors=True)
            self.visitors[visitor_id] = Visitor(Path(tempfile.mkdtemp(dir=self.root)))
        return self.visitors[visitor_id]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)

        async def refuse(status: int, reason: str) -> None:
            reply = WebSocketClose(1008, reason) if scope["type"] == "websocket" else JSONResponse(
                {"detail": reason}, status)
            await reply(scope, receive, send)

        try:
            cookie = SimpleCookie(headers.get("cookie", "")).get("am_visitor")
        except CookieError:
            cookie = None
        if cookie is None or not VISITOR_ID.fullmatch(cookie.value):
            return await refuse(400, "open the demo page first; it needs cookies")
        origin = headers.get("origin")
        if origin and urlsplit(origin).netloc not in (headers.get("host"), headers.get("x-forwarded-host")):
            return await refuse(403, "cross-site request refused")
        visitor = self.claim(cookie.value)
        if visitor is None:
            return await refuse(503, "the live demo is full, try again in a few minutes")

        # The app only answers to local names. The public name was checked above, so it is swapped here.
        kept = [(k, v) for k, v in scope["headers"] if k not in (b"host", b"origin")]
        visitor.open_requests += 1
        try:
            app = await asyncio.to_thread(visitor.load)
            await app({**scope, "headers": [*kept, (b"host", b"localhost")]}, receive, send)
        finally:
            visitor.open_requests -= 1
            visitor.last_used = time.monotonic()


app = FastAPI(title="AgentMesh live demo", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/api", PerVisitor(Path(tempfile.mkdtemp(prefix="agentmesh-"))))
