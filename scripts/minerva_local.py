#!/usr/bin/env python3
"""Loopback-only MINERVA routing reference over temporary synthetic public data.

There is no network upstream, model worker, production configuration or partner identity here.
The fixed documentation-range address is a synthetic test identity, never a visitor contract.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

# Positive-system routing: six initial browsing services plus shared-UI bootstrap reads.
# Prepared Ask examples, dashboards and custom Ask are outside this local reference contract.
PUBLIC_ROUTES = frozenset({
    "/api/public/catalog", "/api/search", "/api/entity/card", "/api/graph/ego",
    "/api/evidence", "/api/quota", "/api/graph/full", "/api/graph/landmarks",
    "/api/stats", "/api/model-systems", "/api/evidence-levels", "/api/traversals",
    "/api/graph", "/api/ask/options",
})
FIXTURE_HEADERS = [(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"),
                   (b"accept-encoding", b"gzip")]
PATH_PREFIX = re.compile(r"(?:/[A-Za-z0-9_-]+)+")
STATIC_ASSET = re.compile(r"/assets/[A-Za-z0-9_.-]+\.(?:js|css)")


class LocalFixtureProxy:
    """Mount only the existing public ASGI fixture; never forward caller identity headers."""

    def __init__(self, public_app, *, base_path="/", api_prefix="/api", port=8079):
        if base_path != "/" and (not base_path.endswith("/") or not PATH_PREFIX.fullmatch(base_path[:-1])):
            raise ValueError("base_path must be / or a canonical absolute path ending in /")
        if not PATH_PREFIX.fullmatch(api_prefix):
            raise ValueError("api_prefix must be a canonical absolute path without a trailing /")
        mount = base_path.rstrip("/")
        if (mount == api_prefix or mount.startswith(api_prefix + "/")
                or api_prefix == base_path + "assets"):
            raise ValueError("api_prefix must not overlap the frontend mount or asset directory")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        self.public_app, self.base_path, self.api_prefix = public_app, base_path, api_prefix
        self.hosts = {f"127.0.0.1:{port}".encode(), f"localhost:{port}".encode()}

    @staticmethod
    async def reject(send, status, error, extra=()):
        body = json.dumps({"error": error}, separators=(",", ":")).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"), *extra]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        try:
            local = ipaddress.ip_address(scope.get("client", ("",))[0]).is_loopback
        except (ValueError, TypeError, IndexError):
            local = False
        if not local:
            return await self.reject(send, 403, "local_clients_only")
        headers = scope.get("headers", [])
        if len(headers) > 100 or sum(len(k) + len(v) for k, v in headers) > 16384:
            return await self.reject(send, 431, "headers_too_large")
        hosts = [v.lower() for k, v in headers if k.lower() == b"host"]
        if len(hosts) != 1 or hosts[0] not in self.hosts:
            return await self.reject(send, 421, "unrecognized_host")
        if scope.get("method") != "GET":
            return await self.reject(send, 405, "method_not_allowed", [(b"allow", b"GET")])
        raw, query = scope.get("raw_path", b""), scope.get("query_string", b"")
        if len(raw) + len(query) > 4096 or len(query) > 2048:
            return await self.reject(send, 414, "target_too_large")
        try:
            path = raw.decode("ascii")
        except UnicodeError:
            return await self.reject(send, 400, "invalid_path")
        if (path != scope.get("path") or not path.startswith("/") or "%" in path or "\\" in path
                or "//" in path or any(part in (".", "..") for part in path.split("/"))
                or any(byte < 32 or byte == 127 for byte in raw + query)):
            return await self.reject(send, 400, "invalid_path")
        lengths = [v for k, v in headers if k.lower() == b"content-length"]
        if len(lengths) > 1 or (lengths and lengths[0] != b"0") or any(k.lower() == b"transfer-encoding" for k, _ in headers):
            return await self.reject(send, 413, "body_not_allowed")
        try:
            event = await asyncio.wait_for(receive(), timeout=1)
        except asyncio.TimeoutError:
            return await self.reject(send, 408, "request_timeout")
        if event.get("type") != "http.request" or event.get("body") or event.get("more_body"):
            return await self.reject(send, 413, "body_not_allowed")
        if self.base_path != "/" and path == self.base_path[:-1]:
            location = self.base_path.encode() + (b"?" + query if query else b"")
            return await self.reject(send, 308, "canonical_mount", [(b"location", location)])
        if path == self.api_prefix + "/healthz" or (self.api_prefix == "/api" and path == "/healthz"):
            upstream_path = "/healthz"
        elif path.startswith(self.api_prefix + "/"):
            upstream_path = "/api" + path[len(self.api_prefix):]
            if upstream_path not in PUBLIC_ROUTES:
                return await self.reject(send, 404, "local_route_unavailable")
        elif path == self.base_path:
            upstream_path = "/"
        elif path.startswith(self.base_path):
            upstream_path = "/" + path[len(self.base_path):]
            if not STATIC_ASSET.fullmatch(upstream_path):
                return await self.reject(send, 404, "local_route_unavailable")
        else:
            return await self.reject(send, 404, "local_route_unavailable")
        # Every caller header is discarded, including keys, cookies, Origin and forwarding claims.
        # The original public service still owns query, manifest, permission and quota validation.
        forwarded = {**scope, "path": upstream_path, "raw_path": upstream_path.encode(),
                     "root_path": "", "headers": list(FIXTURE_HEADERS)}
        async def empty_receive(): return {"type": "http.request", "body": b"", "more_body": False}
        await self.public_app(forwarded, empty_receive, send)


def _fixture_menus(config):
    """Add empty, explicitly synthetic menus before hashing and activating this temporary store."""
    names = ("scfa_chain", "four_hop", "densest_hub", "hub_chain", "microbe_outcome", "outcome_evidence", "enzyme_conversion")
    note = "Named chains are not populated in this three-node synthetic browsing fixture."
    menus = {
        "traversals": {"traversals": [{"id": name, "name": name.replace("_", " "), "desc": note,
                                        "empty_reason": note} for name in names]},
        "ask_options": {"receptors": [], "conflict_outcomes": [], "path_pairs": [], "enzyme_microbes": [],
                        "server_key_present": False, "nl_available": False,
                        "nl_disabled_reason": "Model calls are disabled in the synthetic local demonstration."},
    }
    database = config["data_dir"] / "graph.sqlite"
    with sqlite3.connect(database) as connection:
        connection.executemany("INSERT INTO metadata(key,value) VALUES(?,?)",
                               [(key, json.dumps(value)) for key, value in menus.items()])
        connection.execute("CREATE TABLE traversals(name TEXT PRIMARY KEY,response TEXT NOT NULL)")
        for name in names:
            value = {"nodes": [], "links": [], "traversal": name, "model_system_filter": [],
                     "public_bounds": {"max_items": 5000, "returned_items": 0, "available_items": 0,
                                       "truncated": False, "note": note}}
            connection.execute("INSERT INTO traversals VALUES(?,?)", (name, json.dumps(value)))
    manifest = json.loads(config["snapshot_path"].read_text())
    manifest["version"] = "minerva-synthetic-v1"
    manifest["files"]["data/graph.sqlite"] = {"sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
                                              "bytes": database.stat().st_size}
    config["snapshot_path"].write_text(json.dumps(manifest) + "\n")


@contextmanager
def fixture_app(static_dir: Path, *, base_path="/", api_prefix="/api", port=8079):
    """Reuse the checked-in fixture constructor and remove only this run's temporary files."""
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tests"))
    from scripts import build_public_graph
    from test_public_app import app_for, enable, release
    original = build_public_graph.public_precision_index
    try:
        build_public_graph.public_precision_index = lambda source=None: {}
        with tempfile.TemporaryDirectory(prefix="biometrail-minerva-synthetic-") as temporary:
            config = release.__wrapped__(Path(temporary))
            _fixture_menus(config)
            config["static_dir"] = Path(static_dir).absolute()
            enable(config)
            yield LocalFixtureProxy(app_for(config), base_path=base_path, api_prefix=api_prefix, port=port)
    finally:
        build_public_graph.public_precision_index = original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static-dir", type=Path, default=ROOT / "app/frontend/dist-public")
    parser.add_argument("--base-path", default="/")
    parser.add_argument("--api-prefix", default="/api")
    parser.add_argument("--port", type=int, default=8079)
    args = parser.parse_args()
    import uvicorn
    with fixture_app(args.static_dir, base_path=args.base_path, api_prefix=args.api_prefix, port=args.port) as app:
        print(f"Synthetic fixture only: http://127.0.0.1:{args.port}{args.base_path}", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False, lifespan="off")


if __name__ == "__main__":
    main()
