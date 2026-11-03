"""Actual-graph request boundary: default denial, immutable data and persistent quotas."""
import asyncio
import gzip
import hashlib
import json
import subprocess
import sys
from urllib.parse import unquote
import pytest
from test_public_graph import ApprovedFixturePermissions, source_rows, write_rows


@pytest.fixture
def release(tmp_path):
    from scripts.build_public_graph import build_public_graph
    from app.public.budget import PublicBudget
    nodes, edges = source_rows()
    write_rows(tmp_path / "nodes.gz", nodes); write_rows(tmp_path / "edges.gz", edges)
    root = tmp_path / "release"
    build_public_graph(tmp_path / "nodes.gz", tmp_path / "edges.gz", ApprovedFixturePermissions(), root)
    static = root / "static"
    (static / "assets").mkdir(parents=True)
    (static / "public.html").write_text('<!doctype html><title>BiomeTrail</title>')
    (static / "assets/app.js").write_text('console.log("shared interface");')
    (static / "manifest.json").write_text(json.dumps({"files": ["public.html", "assets/app.js"]}))
    PublicBudget.provision(tmp_path / "budget.sqlite")
    return {"snapshot_path": root / "snapshot.json", "data_dir": root / "data", "static_dir": static,
            "state_path": tmp_path / "state.json", "budget_path": tmp_path / "budget.sqlite",
            "allowed_hosts": ("biometrail.com",)}


def enable(release):
    release["state_path"].write_text(json.dumps({"enabled": True,
        "snapshot_sha256": hashlib.sha256(release["snapshot_path"].read_bytes()).hexdigest()}))


def app_for(release, **kwargs):
    from app.public.main import create_app
    return create_app(**release, **kwargs)


FULL_MAP_DEFAULT = object()


async def request_async(app, path="/", *, query=FULL_MAP_DEFAULT, method="GET", headers=None, body=b"", more_body=False, receive=None):
    if query is FULL_MAP_DEFAULT:
        # The map URL names its release (edge cache key); tests that probe that contract pass `query`.
        query = b"release=" + app.snapshot_sha256.encode() if path == "/api/graph/full" else b""
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": unquote(path), "raw_path": path.encode("ascii"), "query_string": query,
             "client": ("127.0.0.1", 9000), "server": ("127.0.0.1", 8079),
             "headers": headers if headers is not None else [(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"), (b"accept-encoding", b"gzip")]}
    messages = []
    async def default_receive(): return {"type": "http.request", "body": body, "more_body": more_body}
    async def send(message): messages.append(message)
    await app(scope, receive or default_receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    data = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), data


def request(app, *args, **kwargs): return asyncio.run(request_async(app, *args, **kwargs))


def test_import_has_no_production_or_database_client_dependencies():
    code = "import sys; import app.public.main; assert not any(n.startswith(('app.backend', 'neo4j', 'dotenv', 'src.')) for n in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_disabled_is_default_for_data_assets_and_bulk_paths(release):
    app = app_for(release)
    status, _, body = request(app)
    assert status == 503 and b"https://protected.biometrail.com" in body
    for path in ("/assets/app.js", "/api/graph/full", "/api/graph/full", "/api/public/catalog", "/data/graph.sqlite"):
        assert request(app, path)[0::2] == (503, b'{"error":"public_disabled"}')
    assert request(app, "/healthz")[0::2] == (200, b'{"enabled":false}')


def test_actual_bounded_graph_search_entity_and_licensed_evidence_work(release):
    enable(release); app = app_for(release)
    from test_public_graph import decode_geometry
    nodes, links, _vocab = decode_geometry(gzip.decompress(request(app, "/api/graph/full")[2]))
    assert len(nodes) == 3 and len(links) == 2
    assert b"ev_sentences" not in gzip.decompress(request(app, "/api/graph/full")[2])
    catalog = json.loads(request(app, "/api/public/catalog")[2])
    assert set(catalog) == {"version", "attribution", "counts", "permissions"}
    assert json.loads(request(app, "/api/search", query=b"query=butyr")[2])["results"][0]["name"] == "butyrate"
    card = json.loads(request(app, "/api/entity/card", query=b"name=butyrate")[2])["cards"][0]
    assert card["degree"]["edges"] == 2
    assert json.loads(request(app, "/api/entity/card", query=f"idx={card['idx']}".encode())[2])["cards"][0]["name"] == "butyrate"
    microbe = json.loads(request(app, "/api/entity/card", query=b"name=microbe")[2])["cards"][0]["idx"]
    by_index = json.loads(request(app, "/api/evidence", query=f"src_idx={microbe}&dst_idx={card['idx']}".encode())[2])
    assert (by_index["src"], by_index["dst"], by_index["src_idx"]) == ("microbe", "butyrate", microbe)
    # The identity-free map carries no CURIE; the evidence route supplies each endpoint's (2026-10-12 drawer RCA).
    assert by_index["dst_grounding"] == card["grounding"] and "src_grounding" in by_index
    by_name = json.loads(request(app, "/api/evidence", query=b"src=microbe&dst=butyrate")[2])
    assert (by_name["src_grounding"], by_name["dst_grounding"]) == (by_index["src_grounding"], by_index["dst_grounding"])
    for query in (b"idx=3", b"idx=-1", b"idx=01", b"idx=x", b"idx=1&name=butyrate", b"idx=100000"):
        assert request(app, "/api/entity/card", query=query)[0] in (400, 404)
    assert request(app, "/api/evidence", query=b"src_idx=0&dst=butyrate")[0] == 400
    landmarks = json.loads(request(app, "/api/graph/landmarks")[2])["landmarks"]
    assert {item["name"] for item in landmarks} == {"microbe", "butyrate", "GENE"}
    evidence = json.loads(request(app, "/api/evidence", query=b"src=microbe&dst=butyrate")[2])
    assert evidence["edges"][0]["ev_sentences"] == ["Permitted source words.", ""]
    assert evidence["edges"][0]["public_receipts"][1]["permission_status"] == "citation_only"
    assert len(json.loads(request(app, "/api/graph/ego", query=b"ids=microbe&depth=1&per_node=30&cap=1000")[2])["links"]) == 1
    for path in ("/api/stats", "/api/model-systems", "/api/evidence-levels"): assert request(app, path)[0] == 200


@pytest.mark.parametrize("path", ["/api/graph/overview", "/api/export", "/api/ask/nl", "/api/auth/config", "/api/auth/session",
    "/docs", "/redoc", "/openapi.json", "/api/public/overview", "/api/public/graph", "/api/public/evidence/x",
    "/data/graph.sqlite", "/data/full.json.gz", "/graph.sqlite", "/snapshot.json", "/manifest.json", "/public.html",
    "/.env", "/assets/../snapshot.json", "/assets/%2e%2e/snapshot.json", "/%61pi/stats", "/api%2fstats",
    "//api/stats", "/api/stats/", "/assets/app.js.map", "/api/evidence/../../.env", "/assets/app.js%00"])
def test_no_bulk_file_alternate_or_private_route_exists(release, path):
    enable(release); status, headers, body = request(app_for(release), path)
    assert status in (400, 404)
    assert b"location" not in headers and b"WITHHELD" not in body and b"Traceback" not in body


@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT"])
def test_only_get_is_allowed(release, method):
    enable(release); assert request(app_for(release), "/api/graph/full", method=method)[0] == 405


@pytest.mark.parametrize("path,query", [("/api/graph/full", b"page=2"), ("/api/graph/full", b"seed=microbe"),
    ("/api/search", b"query=bu&query=GE"), ("/api/search", b"query=bu&offset=25"), ("/api/search", b"query=b"),
    ("/api/search", b"query=%GG"), ("/api/search", b"query=%FF"), ("/api/search", b"query=bu&"),
    ("/api/graph/ego", b"ids=microbe&depth=3"), ("/api/graph/ego", b"ids=microbe&depth=01"),
    ("/api/graph/ego", b"ids=microbe&per_node=101"), ("/api/graph/ego", b"ids=microbe&cap=1501"),
    ("/api/graph/ego", b"ids=microbe&ids=butyrate"), ("/api/graph/ego", b"ids=microbe&cursor=20"),
    ("/api/entity/card", b"name=butyrate&curie=CHEBI:1"), ("/api/entity/card", b"file=/etc/passwd"),
    ("/api/evidence", b"src=microbe&dst=butyrate&sql=SELECT"), ("/api/evidence", b"src=microbe"),
    ("/healthz", b"url=http://169.254.169.254/"), ("/assets/app.js", b"debug=true")])
def test_queries_reject_injection_duplication_pagination_and_excess_cost(release, path, query):
    enable(release); assert request(app_for(release), path, query=query)[0] == 400


def test_escaped_utf8_and_sql_tokens_remain_parameters(release):
    enable(release); app = app_for(release)
    assert json.loads(request(app, "/api/search", query=b"query=%27%20OR%201%3D1%20--")[2]) == {"results": []}
    assert json.loads(request(app, "/api/search", query=b"query=%CE%B2%20cell")[2]) == {"results": []}
    assert request(app, "/api/evidence", query=b"src=..%2F.env&dst=butyrate")[0] == 404
    assert json.loads(request(app, "/api/graph/ego", query=b"ids=microbe%2Cbutyrate")[2])["meta"]["unresolved"] == ["microbe,butyrate"]


@pytest.mark.parametrize("host", [b"127.0.0.1", b"evil.example", b"biometrail.com.evil.example", b"biometrail.com.", b"biometrail.com:8079"])
def test_host_is_exact(release, host):
    enable(release); assert request(app_for(release), headers=[(b"host", host)])[0] == 421


@pytest.mark.parametrize("headers", [[], [(b"host", b"biometrail.com"), (b"host", b"evil.example")]])
def test_missing_or_duplicate_host_is_rejected(release, headers):
    assert request(app_for(release), headers=headers)[0] == 421


@pytest.mark.parametrize("identity", [None, b"not an IP", b"192.0.2.1,192.0.2.2"])
def test_missing_or_invalid_proxy_identity_fails_closed(release, identity):
    enable(release); headers = [(b"host", b"biometrail.com")]
    if identity is not None: headers.append((b"x-real-ip", identity))
    assert request(app_for(release), "/api/graph/full", headers=headers)[0] == 400


def test_forged_access_identity_does_not_enable_data(release):
    headers = [(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"),
               (b"cf-access-authenticated-user-email", b"owner@example.com"), (b"cf-access-jwt-assertion", b"forged"),
               (b"x-forwarded-for", b"8.8.8.8"), (b"cookie", b"CF_Authorization=forged")]
    assert request(app_for(release), "/api/graph/full", headers=headers)[0] == 503


@pytest.mark.parametrize("state", [None, "broken", "{}", '{"enabled":true}', '{"enabled":1}',
    '{"enabled":true,"snapshot_sha256":"' + "0" * 64 + '"}', " " * 4097])
def test_state_loss_invalidity_and_restart_stay_off(release, state):
    enable(release); app = app_for(release)
    assert request(app, "/api/graph/full")[0] == 200
    if state is None: release["state_path"].unlink()
    else: release["state_path"].write_text(state)
    for current in (app, app_for(release)):
        assert request(current, "/api/graph/full")[0] == 503
        assert request(current, "/assets/app.js")[0] == 503
        assert request(current, "/healthz")[0::2] == (200, b'{"enabled":false}')


@pytest.mark.parametrize("layout", [b"3d", b"blueprint", b"top", b"atlas"])
def test_root_has_only_existing_layout_queries(release, layout):
    enable(release); assert request(app_for(release), query=b"layout=" + layout)[0] == 200


@pytest.mark.parametrize("query", [b"layout=other", b"layout=%2561tlas", b"layout=atlas&layout=top", b"layout=atlas&", b"layout=atlas&seed=x"])
def test_other_root_queries_are_denied(release, query):
    enable(release); assert request(app_for(release), query=query)[0] == 400


def test_security_headers_and_release_binding(release):
    app = app_for(release)
    assert b"x-public-snapshot-sha256" not in request(app)[1]
    enable(release)
    for path in ("/", "/assets/app.js", "/api/graph/full", "/not-found", "/healthz"):
        status, headers, _ = request(app, path)
        expected = b"public, max-age=300, s-maxage=86400" if path == "/api/graph/full" else b"no-store"
        assert headers[b"cache-control"] == expected and headers[b"x-content-type-options"] == b"nosniff"
        assert b"frame-ancestors 'none'" in headers[b"content-security-policy"]
        assert b"set-cookie" not in headers and b"access-control-allow-origin" not in headers
        if status == 200 and path != "/healthz":
            assert headers[b"x-public-snapshot-sha256"] == hashlib.sha256(release["snapshot_path"].read_bytes()).hexdigest().encode()


def test_request_and_asset_bounds(release):
    enable(release); app = app_for(release)
    assert request(app, "/" + "a" * 4096)[0] == 414
    assert request(app, "/api/search", query=b"a" * 2049)[0] == 414
    assert request(app, body=b"write")[0] == 413 and request(app, more_body=True)[0] == 413
    assert request(app, headers=[(b"host", b"biometrail.com"), (b"content-length", b"5")])[0] == 413
    assert request(app, headers=[(b"host", b"biometrail.com"), (b"x-long", b"a" * 16384)])[0] == 431
    (release["static_dir"] / "assets/private.js").write_text("PRIVATE")
    assert request(app, "/assets/private.js")[0] == 404


def test_quota_persists_and_forged_forwarding_cannot_reset_it(release):
    enable(release); app = app_for(release)
    for _ in range(120): assert request(app, "/api/search", query=b"query=bu")[0] == 200
    status, headers, _ = request(app_for(release), "/api/search", query=b"query=bu", headers=[
        (b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"), (b"x-forwarded-for", b"8.8.8.8")])
    assert status == 429 and headers[b"retry-after"] == b"3600"
    release["state_path"].write_text('{"enabled":false}')
    assert request(app, "/healthz")[0::2] == (200, b'{"enabled":false}')


def test_budget_error_has_no_raw_exception(release, monkeypatch):
    from app.public.budget import BudgetError
    enable(release); app = app_for(release)
    def fail(*args): raise BudgetError("PRIVATE filesystem detail")
    monkeypatch.setattr(app.budget, "consume", fail)
    status, _, body = request(app, "/api/graph/full")
    assert status == 503 and b"PRIVATE" not in body


def test_enabled_static_requires_the_trusted_proxy_identity(release):
    enable(release)
    assert request(app_for(release), "/assets/app.js", headers=[(b"host", b"biometrail.com")])[0] == 400


def test_static_bytes_are_charged_and_persist_after_restart(release):
    (release["static_dir"] / "assets/app.js").write_bytes(b"a" * (2 * 1024 * 1024))
    enable(release); app = app_for(release)
    for _ in range(32):
        assert request(app, "/assets/app.js")[0] == 200
    assert request(app_for(release), "/assets/app.js")[0] == 429
    assert request(app, "/healthz")[0] == 200
    release["state_path"].write_text('{"enabled":false}')
    assert request(app, "/assets/app.js")[0] == 503


def test_static_global_byte_budget_applies_across_clients(release, monkeypatch):
    from app.public import budget
    monkeypatch.setitem(budget.LIMITS, "global", {3600: (5000, 64), 86400: (8000, 64)})
    enable(release); app = app_for(release)
    for address in (b"192.0.2.11", b"192.0.2.12"):
        assert request(app, "/assets/app.js", headers=[(b"host", b"biometrail.com"), (b"x-real-ip", address)])[0] == 200
    assert request(app, "/assets/app.js", headers=[(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.13")])[0] == 429


def test_static_budget_failure_returns_no_asset_bytes(release, monkeypatch):
    from app.public.budget import BudgetError
    enable(release); app = app_for(release)
    def fail(*args): raise BudgetError("PRIVATE filesystem detail")
    monkeypatch.setattr(app.budget, "charge", fail)
    status, _, body = request(app, "/assets/app.js")
    assert status == 503 and b"PRIVATE" not in body and b"console.log" not in body


def test_off_preempts_concurrency_and_inflight_data(release):
    enable(release); app = app_for(release, concurrency_limit=1)
    async def exercise():
        started, finish = asyncio.Event(), asyncio.Event()
        async def slow():
            started.set(); await finish.wait()
            return {"type": "http.request", "body": b"", "more_body": False}
        pending = asyncio.create_task(request_async(app, "/api/graph/full", receive=slow))
        await started.wait()
        assert (await request_async(app))[0] == 503
        release["state_path"].write_text('{"enabled":false}')
        assert (await request_async(app, "/healthz"))[0::2] == (200, b'{"enabled":false}')
        finish.set(); assert (await pending)[0] == 503
    asyncio.run(exercise())


def test_factory_requires_explicit_data_and_budget_paths(release, monkeypatch):
    from app.public.main import factory
    mapping = {"PUBLIC_SNAPSHOT_PATH": "snapshot_path", "PUBLIC_STATIC_DIR": "static_dir", "PUBLIC_STATE_PATH": "state_path",
               "PUBLIC_DATA_DIR": "data_dir", "PUBLIC_BUDGET_PATH": "budget_path"}
    for key, source in mapping.items(): monkeypatch.setenv(key, str(release[source]))
    monkeypatch.setenv("PUBLIC_HOST", "biometrail.com")
    assert request(factory())[0] == 503
    monkeypatch.delenv("PUBLIC_DATA_DIR")
    with pytest.raises(ValueError): factory()


def test_full_map_is_identity_free_binary_and_charges_encoded_bytes(release, monkeypatch):
    enable(release); app = app_for(release)
    charged = []
    original = app.budget.charge
    def charge(identity, nbytes):
        charged.append(nbytes); return original(identity, nbytes)
    monkeypatch.setattr(app.budget, "charge", charge)
    status, headers, body = request(app, "/api/graph/full")
    assert status == 200 and headers[b"content-encoding"] == b"gzip"
    assert headers[b"content-type"] == b"application/octet-stream"
    assert int(headers[b"content-length"]) == len(body) == charged[0]
    raw = gzip.decompress(body)
    assert raw[:4] == b"BTRL"
    assert not any(token in raw for token in (b"butyrate", b"microbe", b"CHEBI", b"NCBITaxon", b"pmid",
                                              b"ev_sentences", b"public_receipts", b"artifacts/"))
    for accept in (b"identity", b"gzip;q=0", b"gzip;q=0,*;q=1", b"gzip;q=invalid"):
        assert request(app, "/api/graph/full", headers=[(b"host",b"biometrail.com"), (b"x-real-ip",b"192.0.2.10"), (b"accept-encoding", accept)])[0] == 406
    for path in ("/data/display.json.gz", "/data/geometry.bin.gz"):
        assert request(app, path)[0] == 404
    assert request(app, "/api/graph/full", query=b"refresh=1")[0] == 400
    # Edge-cacheable only because it is identity-free and keyed to exactly this release.
    assert headers[b"cache-control"] == b"public, max-age=300, s-maxage=86400"
    sha = app.snapshot_sha256.encode()
    escaped_first = b"%" + format(sha[0], "02x").encode() + sha[1:]
    for query in (b"", b"release=" + b"0" * 64, b"release=" + sha + b"&release=" + sha,
                  b"release=" + sha + b"&refresh=1", b"release=" + sha[:63],
                  # Percent-encoded spellings decode to the same digest but are distinct edge cache keys.
                  b"release=" + escaped_first, b"release=" + escaped_first.upper(), b"%72elease=" + sha,
                  b"release=" + sha.upper()):
        assert request(app, "/api/graph/full", query=query)[0] == 400, query
    status, error_headers, _ = request(app, "/api/graph/full", query=b"release=" + b"0" * 64)
    assert error_headers[b"cache-control"] == b"no-store"


def test_ego_accepts_up_to_eight_exact_json_seeds_and_preserves_unknowns(release):
    from urllib.parse import urlencode
    enable(release); app = app_for(release)
    value = json.loads(request(app, "/api/graph/ego", query=urlencode({"ids_json": json.dumps(["microbe", "butyrate", "unknown"]), "depth":2, "per_node":100, "cap":1500}).encode())[2])
    assert value["meta"]["seeds"] == ["microbe", "butyrate"]
    assert value["meta"]["unresolved"] == ["unknown"]
    assert len(value["links"]) == 2
    for seeds in (["x"] * 9, [[]], [], [None], ["x", "x"]):
        assert request(app, "/api/graph/ego", query=urlencode({"ids_json":json.dumps(seeds)}).encode())[0] == 400
    assert request(app, "/api/graph/ego", query=b"ids_json=%5B%22microbe%22%5D&ids=microbe")[0] == 400


@pytest.mark.parametrize("query", [b"panel=ask", b"panel=dashboard&layout=atlas", b"panel=about", b"ask=1",
    b"mode=ego&seeds=microbe,butyrate&edepth=2", b"mode=traversal&chain=scfa_chain&from=microbe&to=butyrate",
    b"tier=all&lane=Microbe-%3EMetabolite&ms=all&deg=1&sup=2&focus=butyrate&plimit=5000"])
def test_original_root_deep_links_are_bounded_and_work(release, query):
    enable(release); assert request(app_for(release), query=query)[0] == 200


@pytest.mark.parametrize("query", [b"panel=admin", b"edepth=3", b"deg=-1", b"plimit=20001", b"lane=arbitrary",
    b"focus=x%00", b"chain=cypher", b"seeds=a,b,c,d,e,f,g,h,i", b"ms=private", b"panel=ask&panel=about"])
def test_root_deep_link_invalid_values_remain_denied(release, query):
    enable(release); assert request(app_for(release), query=query)[0] == 400


def test_full_display_byte_limit_persists_and_off_preempts_it(release, monkeypatch):
    from app.public import budget
    enable(release); app = app_for(release)
    size = app.store.geometry_bytes
    monkeypatch.setitem(budget.LIMITS,"client",{3600:(120,size),86400:(400,size)})
    assert request(app, "/api/graph/full")[0] == 200
    assert request(app_for(release), "/api/graph/full")[0] == 429
    assert request(app, "/")[0] == 429
    release["state_path"].write_text('{}')
    assert request(app, "/api/graph/full")[0] == 503
    assert request(app, "/healthz")[0::2] == (200,b'{"enabled":false}')


def test_app_concurrency_matches_the_uvicorn_limit():
    import inspect
    from app.public.main import create_app
    from pathlib import Path
    dockerfile = (Path(__file__).parents[1] / "app/public/deploy/Dockerfile").read_text()
    uvicorn_limit = int(dockerfile.split('"--limit-concurrency", "')[1].split('"')[0])
    assert inspect.signature(create_app).parameters["concurrency_limit"].default == uvicorn_limit == 64
