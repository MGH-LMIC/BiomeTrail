"""Local routing uses the existing synthetic public service, never a network upstream."""
import asyncio
import gzip
import json
from urllib.parse import unquote, urlencode

import pytest
from test_public_app import app_for, enable, release  # noqa: F401


def request(app, path="/", *, query=b"", method="GET", headers=None, client="127.0.0.1", body=b"", more_body=False):
    async def run():
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "http",
                 "method": method, "path": unquote(path), "raw_path": path.encode(), "query_string": query,
                 "client": (client, 40000), "server": ("127.0.0.1", 8079),
                 "headers": headers if headers is not None else [(b"host", b"127.0.0.1:8079")]}
        messages = []
        async def receive(): return {"type": "http.request", "body": body, "more_body": more_body}
        async def send(message): messages.append(message)
        await app(scope, receive, send)
        start = next(item for item in messages if item["type"] == "http.response.start")
        return start["status"], dict(start["headers"]), b"".join(item.get("body", b"") for item in messages)
    return asyncio.run(run())


def proxy_for(release, base="/", prefix="/api"):
    from scripts.minerva_local import LocalFixtureProxy
    enable(release)
    return LocalFixtureProxy(app_for(release), base_path=base, api_prefix=prefix, port=8079)


@pytest.mark.parametrize("base,prefix", [("/", "/api"), ("/biometrail/", "/biometrail/api")])
def test_browsing_sequence_preserves_exact_identity_and_permission_receipts(release, base, prefix):
    app = proxy_for(release, base, prefix)
    def get(route, **params):
        status, headers, body = request(app, prefix + route, query=urlencode(params).encode())
        assert status == 200
        assert headers[b"cache-control"] == b"no-store"
        assert headers[b"x-public-snapshot-sha256"] == app.public_app.snapshot_sha256.encode()
        return json.loads(body)
    assert get("/public/catalog")["counts"] == {"nodes": 3, "links": 2}
    result = get("/search", query="micro")["results"][0]
    assert result["label"] == "Microbe" and result["id"] == "NCBITaxon:1"
    selected = get("/entity/card", idx=result["idx"])
    assert selected["found"] and not selected.get("ambiguous", False)
    card = selected["cards"][0]
    assert card["grounding"] == "NCBITaxon:1" and "Microbe" in card["classes"]
    assert get("/entity/card", curie=card["grounding"])["cards"][0] == card
    graph = get("/graph/ego", ids_json=json.dumps([card["name"]]), depth=1)
    assert len(graph["links"]) == 1 and graph["meta"]["unresolved"] == []
    link = graph["links"][0]
    evidence = get("/evidence", src=link["source"], dst=link["target"])
    assert (evidence["src"], evidence["dst"]) == ("microbe", "butyrate")
    edge = evidence["edges"][0]
    assert edge["edge_type"] == link["edge_type"]
    assert edge["ev_sentences"] == ["Permitted source words.", ""]
    assert edge["public_receipts"][1]["permission_status"] == "citation_only"
    assert edge["public_receipts"][1]["pmid"] == edge["ev_pmids"][1]
    assert not get("/entity/card", curie="NCBITaxon:999999")["found"]
    assert get("/search", query="absent")["results"] == []


@pytest.mark.parametrize("base,prefix", [("/", "/api"), ("/biometrail/", "/biometrail/api")])
def test_static_and_geometry_keep_release_headers_and_allowlist(release, base, prefix):
    app = proxy_for(release, base, prefix)
    query = b"layout=atlas&mode=ego&seeds=microbe&focus=butyrate"
    assert request(app, base, query=query)[0] == 200
    assert request(app, base, query=b"panel=admin")[0] == 400
    assert request(app, base + "assets/app.js")[2] == b'console.log("shared interface");'
    assert request(app, base + "assets/private.js")[0] == 404
    status, headers, body = request(app, prefix + "/graph/full", query=b"release=" + app.public_app.snapshot_sha256.encode())
    assert status == 200 and gzip.decompress(body).startswith(b"BTRL")
    assert headers[b"content-encoding"] == b"gzip"
    assert headers[b"cache-control"] == b"public, max-age=300, s-maxage=86400"
    assert headers[b"x-public-snapshot-sha256"] == app.public_app.snapshot_sha256.encode()
    assert request(app, prefix + "/graph/full", query=b"release=" + b"0" * 64)[0] == 400
    if base != "/":
        status, headers, _ = request(app, base[:-1], query=query)
        assert status == 308 and headers[b"location"] == base.encode() + b"?" + query
        assert request(app, "/assets/app.js")[0] == 404
        assert request(app, "/api/search", query=b"query=micro")[0] == 404
    health = "/healthz" if prefix == "/api" else prefix + "/healthz"
    assert request(app, health)[0::2] == (200, b'{"enabled":true}')


def test_headers_are_reconstructed_and_query_bytes_are_unchanged(release):
    from scripts.minerva_local import LocalFixtureProxy
    enable(release)
    upstream = app_for(release)
    captured = []
    async def inspect(scope, receive, send):
        captured.append(scope)
        await upstream(scope, receive, send)
    app = LocalFixtureProxy(inspect, base_path="/biometrail/", api_prefix="/biometrail/api", port=8079)
    headers = [(b"host", b"localhost:8079"), (b"x-real-ip", b"203.0.113.50"),
               (b"x-forwarded-for", b"8.8.8.8"), (b"forwarded", b"for=8.8.8.8"),
               (b"cf-connecting-ip", b"8.8.4.4"), (b"cf-access-jwt-assertion", b"forged"),
               (b"authorization", b"Bearer forged"), (b"cookie", b"session=forged"), (b"x-gemini-key", b"forged")]
    query = b"query=micro%26limit%3D999"
    assert request(app, "/biometrail/api/search", query=query, headers=headers)[0] == 200
    assert captured[0]["query_string"] == query
    assert captured[0]["headers"] == [(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"), (b"accept-encoding", b"gzip")]


@pytest.mark.parametrize("path", ["/api/export", "/api/ask/nl", "/api/auth/config", "/api/ask/explore",
    "/data/graph.sqlite", "/snapshot.json", "/manifest.json", "/public.html", "/api/search/",
    "//api/search", "/%61pi/search", "/api%2fsearch", "/assets/../snapshot.json", "/assets/%2e%2e/snapshot.json",
    "/assets/app.js.map", "/api/evidence/../../.env", "/api/search\\x"])
def test_routes_outside_reference_contract_never_reach_upstream(path):
    from scripts.minerva_local import LocalFixtureProxy
    async def forbidden(scope, receive, send):
        pytest.fail("A route outside the contract reached the upstream application")
    app = LocalFixtureProxy(forbidden)
    status, headers, _ = request(app, path)
    assert status in (400, 404) and b"location" not in headers


@pytest.mark.parametrize("method", ["POST", "HEAD", "OPTIONS", "PUT", "DELETE", "PATCH", "TRACE", "CONNECT"])
def test_only_get_with_no_body(release, method):
    assert request(proxy_for(release), "/api/search", method=method)[0] == 405


@pytest.mark.parametrize("body,more_body", [(b"payload", False), (b"", True)])
def test_request_body_is_denied(release, body, more_body):
    assert request(proxy_for(release), "/api/search", body=body, more_body=more_body)[0] == 413


@pytest.mark.parametrize("headers", [[], [(b"host", b"evil.example:8079")], [(b"host", b"127.0.0.1:9999")],
    [(b"host", b"127.0.0.1:8079"), (b"host", b"localhost:8079")]])
def test_host_must_name_this_loopback_listener(release, headers):
    assert request(proxy_for(release), "/api/public/catalog", headers=headers)[0] == 421


@pytest.mark.parametrize("client", ["192.0.2.20", "10.0.0.2", "invalid"])
def test_nonlocal_clients_cannot_use_synthetic_identity(release, client):
    assert request(proxy_for(release), "/api/public/catalog", client=client)[0] == 403


def test_quota_disabled_and_bad_queries_remain_distinct(release):
    app = proxy_for(release, "/biometrail/", "/biometrail/api")
    path = "/biometrail/api/search"
    assert request(app, path, query=b"query=micro&query=other")[0] == 400
    for _ in range(120):
        assert request(app, path, query=b"query=micro")[0] == 200
    status, headers, body = request(app, path, query=b"query=micro", headers=[(b"host", b"127.0.0.1:8079"), (b"x-real-ip", b"192.0.2.90")])
    assert status == 429 and headers[b"retry-after"] == b"3600"
    assert json.loads(body)["error"] == "query_quota_exceeded"
    quota = json.loads(request(app, "/biometrail/api/quota")[2])
    assert quota["hour"]["remaining"] == 0
    release["state_path"].write_text('{"enabled":false}')
    assert request(app, path, query=b"query=micro")[0::2] == (503, b'{"error":"public_disabled"}')
    assert request(app, "/biometrail/api/healthz")[0::2] == (200, b'{"enabled":false}')


@pytest.mark.parametrize("base,prefix", [("https://example.test/", "/api"), ("//host/", "/api"),
    ("/a/../", "/api"), ("/biometrail/", "https://example.test/api"), ("/", "/api?x"),
    ("/", "/api/%2e%2e"), ("/", "/"), ("/", "api")])
def test_config_accepts_only_canonical_same_origin_paths(base, prefix):
    from scripts.minerva_local import LocalFixtureProxy
    with pytest.raises(ValueError):
        LocalFixtureProxy(None, base_path=base, api_prefix=prefix, port=8079)


@pytest.mark.parametrize("base,prefix", [("/biometrail/", "/biometrail"), ("/a/b/", "/a"),
    ("/", "/assets"), ("/biometrail/", "/biometrail/assets")])
def test_config_rejects_api_prefix_that_shadows_shell_or_assets(base, prefix):
    from scripts.minerva_local import LocalFixtureProxy
    with pytest.raises(ValueError, match="overlap"):
        LocalFixtureProxy(None, base_path=base, api_prefix=prefix, port=8079)


def test_fixture_context_uses_temporary_data_and_cleans_only_its_own_directory(release):
    from scripts.minerva_local import fixture_app
    from scripts import build_public_graph
    original = build_public_graph.public_precision_index
    with fixture_app(release["static_dir"], base_path="/biometrail/", api_prefix="/biometrail/api") as app:
        state_path = app.public_app.state_path
        assert state_path.is_file() and state_path != release["state_path"]
        assert request(app, "/biometrail/api/healthz")[0::2] == (200, b'{"enabled":true}')
        assert app.public_app.ask_socket is None
        assert app.public_app.budget.limits is __import__("app.public.budget", fromlist=["LIMITS"]).LIMITS
        status, _, raw = request(app, "/biometrail/api/traversals")
        assert status == 200
        chains = json.loads(raw)["traversals"]
        assert len(chains) == 7 and all("synthetic" in row["empty_reason"] for row in chains)
        status, _, raw = request(app, "/biometrail/api/graph", query=b"traversal=scfa_chain")
        assert status == 200 and json.loads(raw)["nodes"] == []
        assert json.loads(raw)["public_bounds"]["available_items"] == 0
        status, _, raw = request(app, "/biometrail/api/ask/options")
        assert status == 200
        options = json.loads(raw)
        assert options["nl_available"] is False and options["server_key_present"] is False
        assert options["receptors"] == [] and options["path_pairs"] == []
    assert not state_path.parent.exists()
    assert release["static_dir"].exists()
    assert build_public_graph.public_precision_index is original
