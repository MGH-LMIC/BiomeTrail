"""A positive, bounded public surface with no production imports or credentials.

Run with ``uvicorn app.public.main:factory --factory`` and six explicit PUBLIC_*
settings. The proxy supplies independent ingress limits and HTTPS. This process
must have a read-only release, no production mounts, and no outbound network.
The secondary process budget is 2,400 requests/minute and 16 concurrent requests.
Disabled responses bypass that budget so shutdown remains visible under load;
they still require the proxy's independent request and connection limits.
"""

import asyncio
from collections import deque
import json
import os
from pathlib import Path
import re
import stat
import ipaddress
import sqlite3
from urllib.parse import parse_qsl, quote

from .store import PublicStore
from .budget import PublicBudget, BudgetError, address_group
import time


MAX_RESPONSE_BYTES = 1024 * 1024
# Free questions are relayed to the ask worker over a Unix socket; this process stays networkless.
ASK_KEY = re.compile(rb"[A-Za-z0-9_.\-]{20,200}\Z")
ASK_CONCURRENCY = 4
ASK_TIMEOUT_SECONDS = 55
ASK_MAX_QUESTION = 1000
# Failed questions cost no quota units (post-charge), so key/provider rejections are capped on their
# own: without it the relay would test stolen or invalid keys at nginx's 6/min (~8,640/day/address).
ASK_FAILURES_PER_HOUR = 10
ASK_FAILURE_STATUSES = (400, 502)   # the visitor's key or input; our own 500/503/timeouts never count
HOST_PATTERN = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[1-9][0-9]{0,4})?\Z")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".woff": "font/woff", ".woff2": "font/woff2",
    ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon",
}
SECURITY_HEADERS = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
    (b"strict-transport-security", b"max-age=63072000; includeSubDomains"),
    (b"content-security-policy", (
        b"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        b"img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        b"base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'; worker-src 'none'"
    )),
)
DISABLED_HTML = (
    b'<!doctype html><html lang="en"><meta charset="utf-8">'
    b'<meta name="viewport" content="width=device-width,initial-scale=1">'
    b"<title>BiomeTrail public access is disabled</title><h1>Public access is disabled</h1>"
    b'<p><a href="https://protected.biometrail.com/" rel="noreferrer">Open the protected BiomeTrail site</a></p>'
    b"</html>"
)


def _require(condition, message="Invalid public release"):
    if not condition:
        raise ValueError(message)


def _object(value, fields):
    _require(type(value) is dict and set(value) == fields)


def _text(value, maximum=512):
    _require(type(value) is str and 0 < len(value) <= maximum and value == value.strip())
    _require(not any(ord(char) < 32 or ord(char) == 127 for char in value))
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate JSON field")
        result[key] = value
    return result


def _json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique_object,
                          parse_constant=lambda value: _require(False, "Invalid JSON constant"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid public JSON") from exc


def _read_bounded(path, maximum, *, dir_fd=None):
    """Read regular files only; never follow a final symlink or read beyond a cap."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_size <= maximum)
            raw = handle.read(maximum + 1)
            _require(len(raw) <= maximum)
            return raw
    except OSError as exc:
        raise ValueError("Public release file unavailable") from exc


def _encode(value, maximum=MAX_RESPONSE_BYTES):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    _require(len(raw) <= maximum, "Public response exceeds byte budget")
    return raw


def _load_static(directory):
    """Freeze manifest-listed public bytes; request paths never reach the filesystem."""
    root_fd = assets_fd = None
    try:
        root_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        manifest = _json(_read_bounded("manifest.json", 32768, dir_fd=root_fd))
        _object(manifest, {"files"})
        files = manifest["files"]
        _require(type(files) is list and 1 <= len(files) <= 64)
        _require(all(type(item) is str for item in files) and len(set(files)) == len(files))
        _require("public.html" in files)
        assets = {}
        total = 0
        for name in files:
            if name == "public.html":
                content = _read_bounded(name, 128 * 1024, dir_fd=root_fd)
                route, suffix = "/", ".html"
            else:
                _require(re.fullmatch(r"assets/[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", name) is not None)
                suffix = Path(name).suffix
                _require(suffix in CONTENT_TYPES and suffix != ".html")
                if assets_fd is None:
                    assets_fd = os.open("assets", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                content = _read_bounded(name.removeprefix("assets/"), 8 * 1024 * 1024, dir_fd=assets_fd)
                route = "/" + name
            total += len(content)
            _require(total <= 16 * 1024 * 1024)
            assets[route] = (content, CONTENT_TYPES[suffix])
        return assets
    except OSError as exc:
        raise ValueError("Public static release unavailable") from exc
    finally:
        for fd in (assets_fd, root_fd):
            if fd is not None:
                os.close(fd)


class PublicApplication:
    def __init__(self, snapshot_path, static_dir, state_path, data_dir, budget_path, allowed_hosts, concurrency_limit, requests_per_minute,
                 ask_socket=None, budget_profile="public"):
        _require(type(concurrency_limit) is int and 1 <= concurrency_limit <= 64)
        _require(type(requests_per_minute) is int and 1 <= requests_per_minute <= 2400)
        _require(not isinstance(allowed_hosts, str))
        hosts = tuple(allowed_hosts)
        _require(0 < len(hosts) <= 4)
        for host in hosts:
            _require(type(host) is str and HOST_PATTERN.fullmatch(host) is not None)
            _require(":" not in host or int(host.rsplit(":", 1)[1]) <= 65535)
        self.allowed_hosts = frozenset(hosts)
        self.state_path = Path(state_path)
        self.concurrency_limit = concurrency_limit
        self.requests_per_minute = requests_per_minute
        self.active = 0
        self.requests = deque()
        self.store = PublicStore(snapshot_path, data_dir)
        self.snapshot_sha256 = self.store.snapshot_sha256
        self.static = _load_static(static_dir)
        self.budget = PublicBudget(budget_path, profile=budget_profile)
        _require(ask_socket is None or Path(ask_socket).is_absolute())
        self.ask_socket = ask_socket
        self.ask_active = 0
        self.ask_open = set()   # visitors (address groups) with a question in flight: one each
        self.ask_failures = {}  # visitor -> monotonic times of recent key/provider rejections

    def _enabled(self):
        try:
            state = _json(_read_bounded(self.state_path, 4096))
            return (type(state) is dict and set(state) == {"enabled", "snapshot_sha256"}
                    and state["enabled"] is True and type(state["snapshot_sha256"]) is str
                    and state["snapshot_sha256"] == self.snapshot_sha256)
        except (ValueError, TypeError, RecursionError):
            return False

    async def _send(self, send, status, body, media="application/json", extra=()):
        headers = list(SECURITY_HEADERS) + [(b"content-type", media.encode("ascii")),
                                            (b"content-length", str(len(body)).encode("ascii"))] + list(extra)
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _error(self, send, status, reason, extra=()):
        await self._send(send, status, _encode({"error": reason}), extra=extra)

    async def _disabled(self, send, path):
        if path == "/healthz":
            return await self._send(send, 200, b'{"enabled":false}')
        if path == "/":
            return await self._send(send, 503, DISABLED_HTML, "text/html; charset=utf-8")
        return await self._error(send, 503, "public_disabled")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                if event["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif event["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return

        headers = scope.get("headers", [])
        if len(headers) > 100 or sum(len(key) + len(value) for key, value in headers) > 16384:
            return await self._error(send, 431, "headers_too_large")
        hosts = [value for key, value in headers if key.lower() == b"host"]
        if len(hosts) != 1 or hosts[0].lower() not in {host.encode("ascii") for host in self.allowed_hosts}:
            return await self._error(send, 421, "unrecognized_host")
        if scope.get("method") != "GET":
            return await self._error(send, 405, "method_not_allowed", ((b"allow", b"GET"),))
        raw_path, query = scope.get("raw_path", b""), scope.get("query_string", b"")
        query_limit = 9216 if raw_path == b"/api/ask/nl" else 2048
        if len(query) > query_limit or len(raw_path) + len(query) + bool(query) > query_limit + 2048:
            return await self._error(send, 414, "target_too_large")
        try:
            path = raw_path.decode("ascii")
        except UnicodeError:
            return await self._error(send, 400, "invalid_path")
        if (not path.startswith("/") or path != scope.get("path") or "%" in path or "\\" in path
                or "//" in path or any(part in (".", "..") for part in path.split("/"))
                or any(ord(char) < 32 or ord(char) == 127 for char in path)):
            return await self._error(send, 400, "invalid_path")
        if path == "/" and query:
            try:
                self._validate_root(self._params(query))
            except (ValueError, UnicodeError):
                return await self._error(send, 400, "invalid_query")
        if query and path not in ("/api/graph/full", "/api/search", "/api/graph/ego", "/api/entity/card", "/api/evidence",
                "/api/ask/binders", "/api/ask/path", "/api/ask/produces", "/api/ask/enzyme", "/api/ask/conflicts",
                "/api/ask/conflict-outcomes", "/api/ask/nl", "/api/graph", "/"):
            return await self._error(send, 400, "query_not_allowed")
        lengths = [value for key, value in headers if key.lower() == b"content-length"]
        if len(lengths) > 1 or (lengths and lengths[0] != b"0") or any(key.lower() == b"transfer-encoding" for key, _ in headers):
            return await self._error(send, 413, "body_not_allowed")
        # Shutdown wins over rate/concurrency exhaustion. This serves only an
        # empty health/disabled response and does not open any public data path.
        if not self._enabled():
            return await self._disabled(send, path)
        now = time.monotonic()
        while self.requests and self.requests[0] <= now - 60:
            self.requests.popleft()
        if len(self.requests) >= self.requests_per_minute:
            return await self._error(send, 429, "rate_limited", ((b"retry-after", b"60"),))
        if self.active >= self.concurrency_limit:
            return await self._error(send, 503, "busy", ((b"retry-after", b"1"),))
        self.requests.append(now)
        self.active += 1
        try:
            try:
                event = await asyncio.wait_for(receive(), timeout=0.5)
            except asyncio.TimeoutError:
                return await self._error(send, 408, "request_timeout")
            if event.get("type") != "http.request" or event.get("body") or event.get("more_body"):
                return await self._error(send, 413, "body_not_allowed")
            enabled = self._enabled()
            if path == "/healthz":
                return await self._send(send, 200, _encode({"enabled": enabled}))
            if not enabled:
                return await self._disabled(send, path)
            release_headers = ((b"x-public-snapshot-sha256", self.snapshot_sha256.encode("ascii")),)
            if path in self.static:
                body, media = self.static[path]
                try:
                    identity = self._client_identity(headers)
                except (ValueError, UnicodeError):
                    return await self._error(send, 400, "invalid_client_identity")
                try:
                    if not self.budget.charge(identity, len(body)):
                        return await self._error(send, 429, "response_quota_exceeded", ((b"retry-after", b"3600"),))
                    if not self._enabled():
                        return await self._disabled(send, path)
                except BudgetError:
                    return await self._error(send, 503, "public_service_unavailable")
                return await self._send(send, 200, body, media, release_headers)
            if path == "/api/ask/nl" and self.ask_socket is not None:
                return await self._ask(send, headers, query, release_headers)
            if path == "/api/quota":
                return await self._quota(send, headers, query, release_headers)
            allowed = {"/api/graph/full", "/api/graph/landmarks", "/api/search", "/api/graph/ego", "/api/entity/card", "/api/evidence",
                       "/api/stats", "/api/model-systems", "/api/evidence-levels", "/api/public/catalog",
                       "/api/ask/options", "/api/ask/binders", "/api/ask/path", "/api/ask/produces", "/api/ask/enzyme",
                       "/api/ask/conflicts", "/api/ask/conflict-outcomes", "/api/dashboard/literature",
                       "/api/dashboard/graph_profile", "/api/traversals", "/api/graph"}
            if path not in allowed:
                return await self._error(send, 404, "not_found")
            try:
                identity = self._client_identity(headers)
                params = self._params(query)
                self._validate_params(path, params)
                # The edge caches the map per URL, so the URL names the one release it belongs to:
                # a later release is a new cache key, never a stale map under a new app. Compared as
                # raw bytes: the edge keys on the undecoded query, so `%62`-style spellings of the
                # same digest would otherwise each be a distinct cacheable URL (forced misses).
                _require(path != "/api/graph/full" or query == b"release=" + self.snapshot_sha256.encode("ascii"))
            except (ValueError, UnicodeError):
                return await self._error(send, 400, "invalid_query_or_identity")
            try:
                if not self.budget.consume(identity, path):
                    return await self._error(send, 429, "query_quota_exceeded", ((b"retry-after", b"3600"),))
                if path == "/api/graph/full":
                    if not self._accepts_gzip(headers):
                        return await self._error(send, 406, "gzip_required", ((b"vary", b"Accept-Encoding"),))
                    if not self.budget.charge(identity, self.store.geometry_bytes):
                        return await self._error(send, 429, "response_quota_exceeded", ((b"retry-after", b"3600"),))
                    return await self._geometry(send, release_headers)
                value = self._data(path, params)
                if value is None:
                    return await self._error(send, 404, "not_found")
                body = _encode(value, 2 * MAX_RESPONSE_BYTES if path == "/api/graph" else MAX_RESPONSE_BYTES)
                if not self.budget.charge(identity, len(body)):
                    return await self._error(send, 429, "response_quota_exceeded", ((b"retry-after", b"3600"),))
                # Shutdown may race a bounded database operation; check before any data headers.
                if not self._enabled():
                    return await self._disabled(send, path)
                return await self._send(send, 200, body, extra=release_headers)
            except (BudgetError, sqlite3.Error, ValueError, KeyError, OSError):
                return await self._error(send, 503, "public_service_unavailable")
        finally:
            self.active -= 1


    async def _quota(self, send, headers, query, release_headers):
        if query:
            return await self._error(send, 400, "invalid_query_or_identity")
        try:
            identity = self._client_identity(headers)
            remaining = self.budget.remaining(identity)
        except (ValueError, UnicodeError):
            return await self._error(send, 400, "invalid_query_or_identity")
        except BudgetError:
            return await self._error(send, 503, "public_service_unavailable")
        body = _encode({**remaining, "ask_cost": 10, "ask_available": self.ask_socket is not None})
        return await self._send(send, 200, body, extra=release_headers)

    async def _ask(self, send, headers, query, release_headers):
        """Relay one free question to the ask worker. The key is checked for shape only, forwarded
        in a header over the Unix socket, and never logged, stored or echoed."""
        try:
            identity = self._client_identity(headers)
            params = self._params(query)
            _require(set(params) == {"q"} and 3 <= len(params["q"].strip()) <= ASK_MAX_QUESTION)
        except (ValueError, UnicodeError):
            return await self._error(send, 400, "invalid_query_or_identity")
        keys = [value for key, value in headers if key.lower() == b"x-gemini-key"]
        if len(keys) != 1 or ASK_KEY.fullmatch(keys[0].strip()) is None:
            return await self._error(send, 400, "byok_required")
        try:
            visitor = address_group(identity)
        except BudgetError:
            return await self._error(send, 400, "invalid_query_or_identity")
        if visitor in self.ask_open:
            return await self._error(send, 429, "question_in_progress", ((b"retry-after", b"10"),))
        now = time.monotonic()
        recent = [t for t in self.ask_failures.get(visitor, ()) if now - t < 3600]
        if recent:
            self.ask_failures[visitor] = recent
        else:
            self.ask_failures.pop(visitor, None)
        if len(recent) >= ASK_FAILURES_PER_HOUR:
            return await self._error(send, 429, "too_many_failed_questions", ((b"retry-after", b"3600"),))
        if self.ask_active >= ASK_CONCURRENCY:
            return await self._error(send, 503, "busy", ((b"retry-after", b"5"),))
        # Post-charge: check the allowance now, debit only when the worker returns an answer (200).
        # An invalid key, the provider's quota, a worker error or a timeout costs nothing.
        try:
            if not self.budget.has_allowance(identity, "/api/ask/nl"):
                return await self._error(send, 429, "query_quota_exceeded", ((b"retry-after", b"3600"),))
        except BudgetError:
            return await self._error(send, 503, "public_service_unavailable")
        self.ask_active += 1
        self.ask_open.add(visitor)
        try:
            request = (b"GET /answer?q=" + quote(params["q"].strip(), safe="").encode("ascii") + b" HTTP/1.1\r\n"
                       b"Host: ask\r\nX-Gemini-Key: " + keys[0].strip() + b"\r\nConnection: close\r\n\r\n")
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(self.ask_socket), 2)
            try:
                writer.write(request)
                await writer.drain()
                # The worker answers with Connection: close; headers and body may arrive in any number
                # of pieces, so read to end of stream under one deadline and one size cap.
                async def whole():
                    chunks, size = [], 0
                    while True:
                        chunk = await reader.read(65536)
                        if not chunk:
                            return b"".join(chunks)
                        size += len(chunk)
                        _require(size <= 2 * MAX_RESPONSE_BYTES)
                        chunks.append(chunk)
                raw = await asyncio.wait_for(whole(), ASK_TIMEOUT_SECONDS)
            finally:
                writer.close()
            head, _, body = raw.partition(b"\r\n\r\n")
            status = int(head.split(b" ", 2)[1])
            _require(status in (200, 400, 500, 502, 503))
            value = _json(body.decode("utf-8"))
            _require(type(value) is dict and type(value.get("ok")) is bool)
            encoded = _encode(value, MAX_RESPONSE_BYTES)
            if status == 200:
                # The answer exists and the visitor's key already paid the provider, so it is delivered
                # even if browsing in the meantime spent the allowance (consume returns False) or the
                try:
                    self.budget.consume(identity, "/api/ask/nl")
                except BudgetError:
                    pass
            elif status in ASK_FAILURE_STATUSES:
                if len(self.ask_failures) > 50_000:   # bound memory: keep only visitors still in window
                    self.ask_failures = {v: ts for v, ts in self.ask_failures.items() if ts and now - ts[-1] < 3600}
                self.ask_failures.setdefault(visitor, []).append(time.monotonic())
            if not self.budget.charge(identity, len(encoded)):
                return await self._error(send, 429, "response_quota_exceeded", ((b"retry-after", b"3600"),))
            if not self._enabled():
                return await self._disabled(send, "/api/ask/nl")
            return await self._send(send, status, encoded, extra=release_headers)
        except (asyncio.TimeoutError, OSError, ValueError, IndexError, UnicodeError, BudgetError):
            return await self._error(send, 503, "ask_unavailable")
        finally:
            self.ask_active -= 1
            self.ask_open.discard(visitor)

    @staticmethod
    def _accepts_gzip(headers):
        qualities = {}
        try:
            for key, value in headers:
                if key.lower() != b"accept-encoding": continue
                for part in value.decode("ascii").split(","):
                    fields = [field.strip().lower() for field in part.split(";")]
                    if not fields[0] or len(fields) > 2 or fields[0] in qualities: return False
                    quality = 1.0
                    if len(fields) == 2:
                        if re.fullmatch(r"q=(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", fields[1]) is None: return False
                        quality = float(fields[1][2:])
                    qualities[fields[0]] = quality
            return qualities.get("gzip", qualities.get("*", 0)) > 0
        except UnicodeError:
            return False

    async def _geometry(self, send, release_headers):
        # Stream the verified, read-only identity-free buffer; never decode the map into process memory.
        descriptor = os.open(self.store.geometry_path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_size == self.store.geometry_bytes)
            if not self._enabled(): return await self._disabled(send, "/api/graph/full")
            # The only edge-cacheable data response: identity-free, release-keyed by URL. A day at the
            # edge; browsers revalidate after five minutes. `off` does not purge the edge copy.
            headers = [h for h in SECURITY_HEADERS if h[0] != b"cache-control"] + [
                (b"cache-control", b"public, max-age=300, s-maxage=86400")] + list(release_headers) + [
                (b"content-type", b"application/octet-stream"), (b"content-encoding", b"gzip"),
                (b"vary", b"Accept-Encoding"), (b"content-length", str(info.st_size).encode("ascii"))]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            while self._enabled():
                block = stream.read(65536)
                if not block: break
                await send({"type": "http.response.body", "body": block, "more_body": True})
            # A concurrent shutdown intentionally yields an incomplete gzip body; no further data is sent.
            await send({"type": "http.response.body", "body": b"", "more_body": False})

    def _validate_root(self, params):
        enums = {"layout": {"3d", "blueprint", "top", "atlas"}, "panel": {"ask", "dashboard", "about"},
                 "ask": {"0", "1"}, "mode": {"full", "ego", "traversal"},
                 "tier": {"all", "mechanistic", "association"},
                 "chain": {"scfa_chain", "four_hop", "densest_hub", "hub_chain", "microbe_outcome", "outcome_evidence", "enzyme_conversion"}}
        allowed = set(enums) | {"from", "to", "seeds", "edepth", "lane", "ms", "deg", "sup", "focus", "plimit"}
        _require(set(params) <= allowed)
        for key, values in enums.items():
            if key in params: _require(params[key] in values)
        for key, low, high in (("edepth", 1, 2), ("deg", 1, 100000), ("sup", 1, 100000), ("plimit", 50, 20000)):
            if key in params:
                _require(re.fullmatch(r"[1-9][0-9]*", params[key]) is not None and low <= int(params[key]) <= high)
        if "seeds" in params:
            seeds = params["seeds"].split(",")
            _require(1 <= len(seeds) <= 8)
            for seed in seeds: _text(seed.strip())
        if "lane" in params and params["lane"] != "all":
            classes = {"Microbe", "Metabolite", "Receptor", "Pathway", "Outcome", "Enzyme", "Cytokine", "Transporter"}
            _require(params["lane"] in {source + "->" + target for source in classes for target in classes})
        if "ms" in params:
            _require(params["ms"] in {"all", *self.store.model_systems()["model_systems"]})

    @staticmethod
    def _client_identity(headers):
        values = [value for key, value in headers if key.lower() == b"x-real-ip"]
        if len(values) != 1 or b"%" in values[0]:
            raise ValueError("missing or invalid identity")
        return str(ipaddress.ip_address(values[0].decode("ascii")))

    @staticmethod
    def _params(query):
        if not query:
            return {}
        text = query.decode("ascii")
        if re.search(r"%(?![0-9a-fA-F]{2})", text):
            raise ValueError("Invalid escape")
        pairs = parse_qsl(text, keep_blank_values=True, strict_parsing=True, encoding="utf-8", errors="strict", max_num_fields=16)
        params = dict(pairs)
        if len(params) != len(pairs) or any(not key.isascii() or not key.replace("_", "").isalpha() for key in params):
            raise ValueError("Duplicate or invalid parameter")
        # A typed question may span lines (textarea); every other parameter stays free of control characters.
        if any(not value or len(value) > (2048 if key in ("ids_json", "seeds") else ASK_MAX_QUESTION if key == "q" else 512)
               or any((ord(char) < 32 and not (key == "q" and char in "\n\t")) or ord(char) == 127 for char in value)
               for key, value in params.items()):
            raise ValueError("Invalid parameter value")
        return params

    @staticmethod
    def _validate_params(path, params):
        preset_fields = {"/api/ask/binders": {"receptor"}, "/api/ask/path": {"microbe", "outcome"},
                         "/api/ask/produces": {"microbe"}, "/api/ask/enzyme": {"microbe"},
                         "/api/ask/conflicts": {"outcome"}, "/api/ask/conflict-outcomes": set()}
        if path in preset_fields:
            required = preset_fields[path]
            _require(required <= set(params) <= required | {"limit"})
            if "limit" in params:
                _require(re.fullmatch(r"[1-9][0-9]*", params["limit"]) is not None and 1 <= int(params["limit"]) <= 20)
        elif path == "/api/search":
            _require(set(params) == {"query"} and 2 <= len(params["query"]) <= 100)
        elif path == "/api/evidence":
            _require(set(params) in ({"src", "dst"}, {"src_idx", "dst_idx"}))
            if "src_idx" in params:
                _require(all(re.fullmatch(r"(?:0|[1-9][0-9]{0,4})", params[key]) is not None for key in ("src_idx", "dst_idx")))
        elif path == "/api/graph/full":
            _require(set(params) == {"release"} and re.fullmatch(r"[a-f0-9]{64}", params["release"]) is not None)
        elif path == "/api/entity/card":
            _require(set(params) in ({"name"}, {"curie"}, {"idx"}))
            if "idx" in params:
                _require(re.fullmatch(r"(?:0|[1-9][0-9]{0,4})", params["idx"]) is not None)
        elif path == "/api/graph/ego":
            _require(("ids" in params) != ("ids_json" in params))
            _require(set(params) <= {"ids", "ids_json", "depth", "min_support", "per_node", "cap"})
            if "ids_json" in params:
                seeds = _json(params["ids_json"])
                _require(type(seeds) is list and 1 <= len(seeds) <= 8)
                for seed in seeds: _text(seed)
                _require(len(set(seeds)) == len(seeds))
            for key, low, high in (("depth", 1, 2), ("min_support", 1, 100000), ("per_node", 1, 100), ("cap", 1, 1500)):
                if key in params:
                    _require(re.fullmatch(r"[1-9][0-9]*", params[key]) is not None and low <= int(params[key]) <= high)
        elif path == "/api/graph":
            _require("traversal" in params and set(params) <= {"traversal", "limit"})
            _require(params["traversal"] in {"scfa_chain", "four_hop", "densest_hub", "hub_chain", "microbe_outcome", "outcome_evidence", "enzyme_conversion"})
            if "limit" in params:
                _require(re.fullmatch(r"[1-9][0-9]*", params["limit"]) is not None and 1 <= int(params["limit"]) <= 5000)
        else:
            _require(not params)

    def _data(self, path, params):
        if path == "/api/ask/options":
            options = self.store.ask_options()
            if self.ask_socket is not None:
                options = {**(options or {}), "nl_available": True, "nl_disabled_reason": ""}
            return options
        if path == "/api/dashboard/literature": return self.store.literature()
        if path == "/api/dashboard/graph_profile": return self.store.graph_profile()
        if path == "/api/traversals": return self.store.traversals()
        if path == "/api/graph": return self.store.traversal(params["traversal"], limit=int(params.get("limit", 5000)))
        if path.startswith("/api/ask/"):
            return self.store.preset(path.removeprefix("/api/ask/"), {key: value for key, value in params.items() if key != "limit"},
                                     limit=int(params.get("limit", 20)))
        if path == "/api/public/catalog": return self.store.catalog()
        if path == "/api/stats": return self.store.stats()
        if path == "/api/model-systems": return self.store.model_systems()
        if path == "/api/evidence-levels": return self.store.evidence_levels()
        if path == "/api/search": return self.store.search(params["query"])
        if path == "/api/graph/landmarks": return self.store.landmarks()
        if path == "/api/entity/card":
            if "idx" in params:
                index = int(params["idx"])
                return self.store.entity(idx=index) if index < self.store.manifest["counts"]["nodes"] else None
            return self.store.entity(**params)
        if path == "/api/evidence":
            if "src_idx" in params:
                indices = (int(params["src_idx"]), int(params["dst_idx"]))
                if max(indices) >= self.store.manifest["counts"]["nodes"]:
                    return None
                src, dst = (self.store.name_of(index) for index in indices)
                result = self.store.evidence(src, dst)
                return None if result is None else {**result, "src_idx": indices[0], "dst_idx": indices[1]}
            return self.store.evidence(params["src"], params["dst"])
        if path == "/api/graph/ego":
            return self.store.ego(_json(params["ids_json"]) if "ids_json" in params else params["ids"], depth=int(params.get("depth", 1)),
                                  min_support=int(params.get("min_support", 1)),
                                  per_node=int(params.get("per_node", 60)), cap=int(params.get("cap", 1500)))
        raise ValueError("Unknown public route")


def create_app(snapshot_path, static_dir, state_path, data_dir, budget_path, allowed_hosts=("biometrail.com",), *,
               concurrency_limit=64, requests_per_minute=2400, ask_socket=None, budget_profile="public"):
    """Create an isolated release with explicit data and persistent quota paths."""
    return PublicApplication(snapshot_path, static_dir, state_path, data_dir, budget_path, allowed_hosts,
                             concurrency_limit, requests_per_minute, ask_socket, budget_profile)


def factory():
    """Uvicorn factory; never consult a production environment file or database."""
    names = ("PUBLIC_SNAPSHOT_PATH", "PUBLIC_STATIC_DIR", "PUBLIC_STATE_PATH", "PUBLIC_DATA_DIR", "PUBLIC_BUDGET_PATH", "PUBLIC_HOST")
    values = [os.environ.get(name) for name in names]
    _require(all(type(value) is str and value for value in values), "Explicit PUBLIC_* configuration required")
    snapshot_path, static_dir, state_path, data_dir, budget_path, host = values
    _require(all(Path(path).is_absolute() for path in (snapshot_path, static_dir, state_path, data_dir, budget_path)),
             "Public runtime paths must be absolute")
    # Optional: the ask worker's socket (free questions) and the stage-only budget profile. The
    # controller sets PUBLIC_BUDGET_PROFILE=stage on the stage container only.
    ask_socket = os.environ.get("PUBLIC_ASK_SOCKET") or None
    profile = os.environ.get("PUBLIC_BUDGET_PROFILE") or "public"
    _require(profile in ("public", "stage"), "Unknown budget profile")
    return create_app(snapshot_path, static_dir, state_path, data_dir, budget_path, (host,),
                      ask_socket=ask_socket, budget_profile=profile)
