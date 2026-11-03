"""The ask worker: one GET route on a Unix socket that only the public app can reach.

`GET /answer?q=<question>` with the visitor's key in `X-Gemini-Key` returns the gateway's JSON.
The worker has no ingress port and no route to the internet except the one-host egress proxy
(`HTTPS_PROXY`); it reads the release database and, when mounted, the release's reference anchors
read-only. Access logs are off; the key is never written anywhere.
"""
from __future__ import annotations

import asyncio
import json
import os
from functools import partial
from urllib.parse import parse_qs

from app.public.store import PublicStore
from app.public_ask.gateway import answer

MAX_CONCURRENT = 4


def _body(status, value):
    return status, json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class AskWorker:
    def __init__(self, store, *, answer_fn=answer):
        self.store, self.answer = store, answer_fn
        self.slots = asyncio.Semaphore(MAX_CONCURRENT)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return
        status, body = await self.handle(scope)
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store"),
                                (b"content-length", str(len(body)).encode("ascii"))]})
        await send({"type": "http.response.body", "body": body})

    async def handle(self, scope):
        if scope["method"] != "GET" or scope["path"] != "/answer":
            return _body(404, {"ok": False, "reason": "not_found"})
        try:
            params = parse_qs(scope["query_string"].decode("ascii"), strict_parsing=True, max_num_fields=1)
        except (ValueError, UnicodeError):
            return _body(400, {"ok": False, "reason": "invalid_query"})
        if set(params) != {"q"} or len(params["q"]) != 1:
            return _body(400, {"ok": False, "reason": "invalid_query"})
        keys = [value for name, value in scope["headers"] if name.lower() == b"x-gemini-key"]
        if len(keys) != 1:
            return _body(400, {"ok": False, "reason": "BYOK_REQUIRED: paste a Google AI Studio key to ask in plain language."})
        try:
            key = keys[0].decode("ascii")
        except UnicodeError:
            return _body(400, {"ok": False, "reason": "BYOK_REQUIRED: paste a Google AI Studio key to ask in plain language."})
        if self.slots.locked():
            return _body(503, {"ok": False, "reason": "The question service is busy; retry shortly."})
        async with self.slots:
            status, value = await asyncio.to_thread(self.answer, params["q"][0], key, self.store)
        return _body(status, value)


def factory():
    store = PublicStore(os.environ["PUBLIC_SNAPSHOT_PATH"], os.environ["PUBLIC_DATA_DIR"])
    # The release's `reference/` mount (worker only). Unset or absent: anchors report `unavailable`.
    reference_dir = os.environ.get("PUBLIC_REFERENCE_DIR") or None
    return AskWorker(store, answer_fn=partial(answer, reference_dir=reference_dir))
