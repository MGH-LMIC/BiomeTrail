"""Public BYOK GraphRAG: graph-resolved entities, permitted text only, no key echo, bounded relay."""
import asyncio
import gzip
import json
import os
import tempfile
import urllib.error
from types import SimpleNamespace

import pytest

KEY = "AIzaTESTKEY0123456789abcdefghijk"


class ApprovedFixturePermissions:
    """pmid 123 is quotable; every other source is withheld."""
    def prepare_receipts(self, receipts):
        pass

    def node_label(self, name, grounding):
        return name, "fixture"

    def receipt(self, pmid, sentence, condition=None):
        allowed = pmid == "123"
        return {"pmid": pmid, "sentence": sentence if allowed else None, "condition": condition if allowed else None,
                "permission_status": "permitted_quote" if allowed else "citation_only", "permission_reason": "fixture",
                "license": None, "license_url": None, "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "title": None, "authors": [], "year": None, "copyright": None, "change_note": None}


def write_rows(path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


def build(tmp_path):
    from scripts.build_public_graph import build_public_graph
    node = lambda curie, cls, name: {"id": curie, "labels": ["Entity", cls], "properties": {"name": name, "grounding": curie}}
    nodes = [node("NCBITaxon:1", "Microbe", "lactobacillus plantarum"), node("NCBITaxon:2", "Microbe", "bifidobacterium longum"),
             node("CHEBI:1", "Metabolite", "butyrate"), node("MONDO:1", "Outcome", "colitis"), node("UniProtKB:1", "Receptor", "gpr43")]
    def props(pmids, systems=("Mouse",)):
        return {"support": len(pmids), "ev_pmids": pmids, "pmids": pmids, "model_systems": list(systems),
                "ev_sentences": [f"Sentence {p}." for p in pmids], "ev_conditions": [None] * len(pmids)}
    edge = lambda s, t, k, p: {"source_id": s, "target_id": t, "edge_type": k, "properties": p}
    edges = [edge("NCBITaxon:1", "CHEBI:1", "PRODUCES", props(["123"])),
             edge("NCBITaxon:2", "CHEBI:1", "PRODUCES", props(["123"], ("In vitro",))),
             edge("CHEBI:1", "UniProtKB:1", "ACTIVATES", props(["123"])),
             edge("CHEBI:1", "MONDO:1", "NEGATIVELY_ASSOCIATED_WITH", props(["123", "456"])),
             edge("NCBITaxon:2", "MONDO:1", "NEGATIVELY_ASSOCIATED_WITH", props(["123"], ("Human",)))]
    write_rows(tmp_path / "n.gz", nodes); write_rows(tmp_path / "e.gz", edges)
    build_public_graph(tmp_path / "n.gz", tmp_path / "e.gz", ApprovedFixturePermissions(), tmp_path / "out")
    return tmp_path / "out"


@pytest.fixture
def store(tmp_path):
    from app.public.store import PublicStore
    out = build(tmp_path)
    return PublicStore(out / "snapshot.json", out / "data")


def reply(*contents, seen=None):
    replies = iter(contents)
    def create(**kwargs):
        if seen is not None:
            seen.append(json.dumps(kwargs["messages"]))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=next(replies)))])
    return lambda key: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


# ── configuration pins ───────────────────────────────────────────────────────────────────────
def test_the_public_worker_uses_the_protected_ask_model_and_endpoint():
    from app.public_ask.llm import ASK_MODEL, GEMINI_OPENAI_BASE_URL
    from src.hyperparams_config import FLAG_DEFAULTS
    from src.model_backends import GEMINI_OPENAI_BASE_URL as protected_url
    assert ASK_MODEL == FLAG_DEFAULTS["EVIDENCE_GRAPH_ASK_MODEL"] and GEMINI_OPENAI_BASE_URL == protected_url


def test_every_public_tool_has_one_executor(store):
    from app.public_ask.tools import PUBLIC_TOOLS, PublicGraphTools, executors
    assert set(executors(PublicGraphTools(store))) == set(PUBLIC_TOOLS)


# ── model client ─────────────────────────────────────────────────────────────────────────────
def test_client_sends_the_key_only_in_the_authorization_header_and_hides_errors():
    from app.public_ask.llm import GeminiClient, ProviderError
    sent = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    def opener(request, timeout):
        sent.append(request); return Response()
    out = GeminiClient(KEY, opener=opener).chat.completions.create(model="m", messages=[{"role": "user", "content": "q"}])
    assert out.choices[0].message.content == "ok"
    assert sent[0].get_header("Authorization") == "Bearer " + KEY and KEY not in sent[0].full_url
    assert KEY not in sent[0].data.decode()
    def refusing(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, f"bad key {KEY}", {}, None)
    with pytest.raises(ProviderError) as error:
        GeminiClient(KEY, opener=refusing).chat.completions.create(model="m", messages=[])
    assert error.value.status == 401 and KEY not in str(error.value)


# ── graph executors ──────────────────────────────────────────────────────────────────────────
def test_names_resolve_through_the_graph_and_class(store):
    from app.public_ask.tools import PublicGraphTools
    tools = PublicGraphTools(store)
    assert tools.resolve_entity("Butyrate", "Metabolite") == "butyrate"
    assert tools.resolve_entity("butyrate", "Outcome") is None
    assert tools.resolve_entity("propionate", "Metabolite") is None
    assert tools.resolve_entity("colitis", "Entity") == "colitis"


def test_rows_carry_only_permitted_text_conditions_and_model_systems(store):
    from app.public_ask.tools import PublicGraphTools
    rows = PublicGraphTools(store).path("lactobacillus plantarum", "colitis")
    hop = next(r for r in rows if r["edge_type"] == "NEGATIVELY_ASSOCIATED_WITH")
    assert hop["pmids"] == ["123"] and hop["sentences"] == ["Sentence 123."] and hop["withheld_citations"] == 1
    assert hop["model_systems"] == ["Mouse"] and "Sentence 456." not in json.dumps(rows)


def test_microbe_panel_covers_every_named_microbe_within_two_hops(store):
    from app.public_ask.tools import PublicGraphTools
    rows = PublicGraphTools(store).microbe_panel(["lactobacillus plantarum", "bifidobacterium longum"])
    sources = {r["source"] for r in rows}
    assert {"lactobacillus plantarum", "bifidobacterium longum"} <= sources
    assert any(r["source"] == "butyrate" and r["target"] == "gpr43" for r in rows)      # second hop
    assert any(r["source"] == "bifidobacterium longum" and r["target"] == "colitis" for r in rows)
    assert {"In vitro"} in [set(r["model_systems"]) for r in rows]


# ── gateway ──────────────────────────────────────────────────────────────────────────────────
def test_panel_question_routes_resolves_lists_and_reports_unknown_names(store):
    from app.public_ask.gateway import answer
    seen = []
    route = {"tool": "microbe_panel", "args": {"microbes": ["Lactobacillus plantarum", "Bifidobacterium longum", "Lactobacillus imaginarius"]}}
    status, body = answer("Are these strains good?", KEY, store,
                          client_factory=reply(json.dumps(route), "Butyrate is produced [E1].", seen=seen))
    assert status == 200 and body["ok"] and body["tool"] == "microbe_panel"
    assert body["args"]["microbes"] == ["lactobacillus plantarum", "bifidobacterium longum"]
    assert body["unresolved"] == ["Lactobacillus imaginarius"] and "PMID" in body["answer"] or "123" in body["answer"]
    assert KEY not in json.dumps(body) and not any(KEY in message for message in seen)
    assert not any("Sentence 456." in message for message in seen)   # withheld text never reaches the provider


@pytest.mark.parametrize("header", ["", "short", "has space " + KEY, KEY + "\n" + KEY])
def test_a_missing_or_malformed_key_is_refused_before_any_model_call(store, header):
    from app.public_ask.gateway import answer
    status, body = answer("How does butyrate relate to colitis?", header, store,
                          client_factory=lambda key: pytest.fail("no model call without a key"))
    assert status == 400 and body["reason"].startswith("BYOK_REQUIRED")


def test_provider_and_internal_errors_are_reported_without_detail(store):
    from app.public_ask.gateway import answer
    from app.public_ask.llm import ProviderError
    def failing(status):
        def create(**kwargs): raise ProviderError(status)
        return lambda key: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    status, body = answer("How does butyrate relate to colitis?", KEY, store, client_factory=failing(401))
    assert status == 502 and "rejected the key" in body["reason"] and KEY not in json.dumps(body)
    status, body = answer("How does butyrate relate to colitis?", KEY, store, client_factory=failing(429))
    assert "quota" in body["reason"]
    status, body = answer("How does butyrate relate to colitis?", KEY, store, client_factory=reply("{\"tool\":\"path\",\"args\":{}}"))
    assert status == 200 and body["ok"] is False and body["stage"] == "resolve"


# ── worker service ───────────────────────────────────────────────────────────────────────────
def test_worker_accepts_one_question_and_one_key_only(store):
    from app.public_ask.service import AskWorker
    calls = []
    worker = AskWorker(store, answer_fn=lambda q, key, s: calls.append((q, key)) or (200, {"ok": True}))
    scope = lambda query, headers: {"method": "GET", "path": "/answer", "query_string": query, "headers": headers}
    assert asyncio.run(worker.handle(scope(b"q=hello+there", [(b"x-gemini-key", KEY.encode())])))[0] == 200
    assert calls == [("hello there", KEY)]
    assert asyncio.run(worker.handle(scope(b"q=a&x=b", [(b"x-gemini-key", KEY.encode())])))[0] == 400
    assert asyncio.run(worker.handle(scope(b"q=hello", [])))[0] == 400
    assert asyncio.run(worker.handle(scope(b"q=hello", [(b"x-gemini-key", KEY.encode())] * 2)))[0] == 400


@pytest.mark.parametrize("head,allowed", [
    (b"CONNECT generativelanguage.googleapis.com:443 HTTP/1.1\r\nHost: x\r\n\r\n", True),
    (b"CONNECT GenerativeLanguage.googleapis.com:443 HTTP/1.1\r\n\r\n", True),
    (b"CONNECT generativelanguage.googleapis.com:80 HTTP/1.1\r\n\r\n", False),
    (b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n", False),
    (b"CONNECT generativelanguage.googleapis.com.evil.example:443 HTTP/1.1\r\n\r\n", False),
    (b"GET http://generativelanguage.googleapis.com/ HTTP/1.1\r\n\r\n", False),
    (b"CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n", False),
])
def test_egress_proxy_tunnels_only_the_model_host(head, allowed):
    from app.public_ask.egress_proxy import target_of
    assert (target_of(head) is not None) is allowed


# ── public app relay ─────────────────────────────────────────────────────────────────────────
@pytest.fixture
def relay(tmp_path):
    from app.public.budget import PublicBudget
    from app.public.main import create_app
    out = build(tmp_path)
    static = out / "static"; static.mkdir()
    (static / "public.html").write_text("<!doctype html><title>BiomeTrail</title>")
    (static / "manifest.json").write_text(json.dumps({"files": ["public.html"]}))
    PublicBudget.provision(tmp_path / "budget.sqlite")
    import hashlib
    (tmp_path / "state.json").write_text(json.dumps({"enabled": True, "snapshot_sha256": hashlib.sha256((out / "snapshot.json").read_bytes()).hexdigest()}))
    folder = tempfile.mkdtemp(prefix="bt", dir="/tmp")
    socket_path = os.path.join(folder, "ask.sock")
    seen = []
    def make(ask_socket):
        return create_app(out / "snapshot.json", static, tmp_path / "state.json", out / "data", tmp_path / "budget.sqlite",
                          ("biometrail.com",), ask_socket=ask_socket)
    return SimpleNamespace(make=make, socket=socket_path, seen=seen)


async def call(app, path, query=b"", headers=()):
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query, "client": ("127.0.0.1", 9),
             "server": ("127.0.0.1", 1), "headers": [(b"host", b"biometrail.com"), (b"x-real-ip", b"192.0.2.10"), *headers]}
    messages = []
    async def receive(): return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message): messages.append(message)
    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    return start["status"], b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")


def relay_run(relay, coroutine_factory):
    async def main():
        async def worker(reader, writer):
            request = await reader.readuntil(b"\r\n\r\n")
            relay.seen.append(request)
            body = json.dumps({"ok": True, "answer": "fine"}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain(); writer.close()
        server = await asyncio.start_unix_server(worker, relay.socket)
        async with server:
            return await coroutine_factory()
    return asyncio.run(main())


def test_app_relays_a_question_charges_ten_units_and_never_echoes_the_key(relay):
    app = relay.make(relay.socket)
    async def flow():
        before = json.loads((await call(app, "/api/quota"))[1])
        status, body = await call(app, "/api/ask/nl", b"q=Are+these+strains+good%3F", [(b"x-gemini-key", KEY.encode())])
        after = json.loads((await call(app, "/api/quota"))[1])
        options = json.loads((await call(app, "/api/ask/options"))[1])
        return before, status, body, after, options
    before, status, body, after, options = relay_run(relay, flow)
    assert status == 200 and json.loads(body) == {"ok": True, "answer": "fine"} and KEY.encode() not in body
    assert before["day"]["remaining"] - after["day"]["remaining"] == 10 and after["ask_cost"] == 10
    assert relay.seen[0].startswith(b"GET /answer?q=Are%20these%20strains%20good%3F HTTP/1.1")
    assert b"X-Gemini-Key: " + KEY.encode() in relay.seen[0] and options["nl_available"] is True


@pytest.mark.parametrize("query,headers,expected", [
    (b"q=hello+world", [], 400),                                         # no key: refused, nothing charged
    (b"q=hello+world", [(b"x-gemini-key", b"short")], 400),
    (b"q=hello+world&key=" + KEY.encode(), [(b"x-gemini-key", KEY.encode())], 400),   # extra parameter
    (b"q=hi", [(b"x-gemini-key", KEY.encode())], 400),                  # too short
])
def test_app_refuses_bad_requests_before_charging(relay, query, headers, expected):
    app = relay.make(relay.socket)
    async def flow():
        status, body = await call(app, "/api/ask/nl", query, headers)
        remaining = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        return status, body, remaining
    status, body, remaining = relay_run(relay, flow)
    assert status == expected and KEY.encode() not in body and remaining == 400 and not relay.seen


def test_without_a_worker_the_route_does_not_exist_and_the_menu_says_so(relay):
    app = relay.make(None)
    status, _ = asyncio.run(call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))
    options = json.loads(asyncio.run(call(app, "/api/ask/options"))[1])
    assert status == 404 and options.get("nl_available") is not True


def test_ten_unit_questions_stop_at_the_hourly_allowance(relay):
    app = relay.make(relay.socket)
    async def flow():
        return [(await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0] for _ in range(13)]
    statuses = relay_run(relay, flow)
    assert statuses[:12] == [200] * 12 and statuses[12] == 429   # 120 units/hour, 400/day


def test_stage_profile_is_opt_in_and_production_stays_strict(tmp_path, monkeypatch):
    from app.public.budget import PublicBudget, BudgetError, LIMITS, STAGE_LIMITS
    PublicBudget.provision(tmp_path / "b.sqlite")
    assert PublicBudget(tmp_path / "b.sqlite").limits is LIMITS
    assert PublicBudget(tmp_path / "b.sqlite", profile="stage").limits is STAGE_LIMITS
    with pytest.raises(BudgetError):
        PublicBudget(tmp_path / "b.sqlite", profile="unlimited")
    assert LIMITS["client"][86400][0] == 400 and LIMITS["client"][3600][0] == 120


def test_dotted_keys_and_long_product_questions_are_accepted(store):
    from app.public_ask.gateway import answer, MAX_QUESTION
    dotted = "AQ.Ab8RN6" + "x" * 40
    question = "Are these strains good? " + ", ".join(f"Lactobacillus strain{i}" for i in range(25))
    assert 600 < len(question) <= MAX_QUESTION
    status, body = answer(question, dotted, store, client_factory=reply('{"tool": null, "reason": "none"}'))
    assert status == 200 and body["stage"] == "route"


def test_legacy_lactobacillus_names_resolve_to_the_graphs_one_node_per_taxon(tmp_path):
    from app.public.store import PublicStore
    from app.public_ask.tools import PublicGraphTools
    out = build(tmp_path)
    tools = PublicGraphTools(PublicStore(out / "snapshot.json", out / "data"))
    # The fixture holds the legacy name; the current name maps back to it. Classes still apply.
    assert tools.resolve_entity("Lactiplantibacillus plantarum", "Microbe") == "lactobacillus plantarum"
    assert tools.resolve_entity("Lactiplantibacillus plantarum", "Metabolite") is None
    assert tools.resolve_entity("Lactobacillus imaginarius", "Microbe") is None


def test_a_multi_line_question_reaches_the_worker_but_other_controls_do_not(relay):
    app = relay.make(relay.socket)
    multi = b"q=" + "Garden of Life:\n- Lactobacillus acidophilus,\tBifidobacterium longum".encode().replace(b" ", b"+").replace(b"\n", b"%0A").replace(b"\t", b"%09")
    async def flow():
        ok = (await call(app, "/api/ask/nl", multi, [(b"x-gemini-key", KEY.encode())]))[0]
        bad = (await call(app, "/api/ask/nl", b"q=hello%00world", [(b"x-gemini-key", KEY.encode())]))[0]
        other = (await call(app, "/api/search", b"query=abc%0Adef"))[0]
        return ok, bad, other
    assert relay_run(relay, flow) == (200, 400, 400)
    assert b"%0A-+Lactobacillus" in relay.seen[0] or b"%0A-%20Lactobacillus" in relay.seen[0]


def test_a_relationship_shared_by_several_strains_is_narrated_once(store):
    from app.public_ask.gateway import answer
    seen = []
    route = {"tool": "microbe_panel", "args": {"microbes": ["Lactobacillus plantarum", "Bifidobacterium longum"]}}
    status, body = answer("Compare these strains", KEY, store, client_factory=reply(json.dumps(route), "ok", seen=seen))
    keys = [(r["source"], r["target"], r["edge_type"]) for r in body["rows"]]
    assert status == 200 and len(keys) == len(set(keys))
    assert keys.count(("butyrate", "gpr43", "ACTIVATES")) == 1   # reached from both strains


def relay_with(relay, handler, coroutine_factory):
    async def main():
        server = await asyncio.start_unix_server(handler, relay.socket)
        async with server:
            return await coroutine_factory()
    return asyncio.run(main())


def test_app_reads_a_large_answer_that_arrives_in_pieces(relay):
    app = relay.make(relay.socket)
    answer_text = "x" * 300_000
    async def worker(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps({"ok": True, "answer": answer_text}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: " + str(len(body)).encode() + b"\r\n\r\n")
        await writer.drain(); await asyncio.sleep(0.05)
        for start in range(0, len(body), 7000):            # many small writes, as uvicorn may send
            writer.write(body[start:start + 7000]); await writer.drain(); await asyncio.sleep(0)
        writer.close()
    status, body = relay_with(relay, worker, lambda: call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))
    assert status == 200 and json.loads(body)["answer"] == answer_text


def test_one_open_question_per_visitor(relay):
    app = relay.make(relay.socket)
    async def worker(reader, writer):
        await reader.readuntil(b"\r\n\r\n"); await asyncio.sleep(0.3)
        body = b'{"ok":true}'
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: " + str(len(body)).encode() + b"\r\n\r\n" + body); await writer.drain(); writer.close()
    async def flow():
        ask = lambda: call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())])
        first, second = await asyncio.gather(ask(), ask())
        return sorted([first[0], second[0]]), (first[1] + second[1])
    statuses, bodies = relay_with(relay, worker, flow)
    assert statuses == [200, 429] and b"question_in_progress" in bodies


def test_listed_names_are_capped_before_any_lookup(store, monkeypatch):
    from app.public_ask import gateway
    from app.public_ask.tools import MAX_PANEL_MICROBES, PublicGraphTools
    looked_up = []
    original = PublicGraphTools.resolve_entity
    monkeypatch.setattr(PublicGraphTools, "resolve_entity", lambda self, n, l: looked_up.append(n) or original(self, n, l))
    route = {"tool": "microbe_panel", "args": {"microbes": [f"strain {i}" for i in range(500)] + ["lactobacillus plantarum"]}}
    gateway.answer("Many strains?", KEY, store, client_factory=reply(json.dumps(route), "ok"))
    assert len(looked_up) == MAX_PANEL_MICROBES


def test_provider_redirects_are_refused_so_the_key_cannot_follow_them():
    from app.public_ask.llm import _OPENER, _NoRedirect
    handler = next(h for h in _OPENER.handlers if isinstance(h, _NoRedirect))
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


def worker_replying(status, body=b'{"ok":false,"reason":"x"}'):
    async def worker(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 %d X\r\ncontent-length: %d\r\n\r\n" % (status, len(body)) + body)
        await writer.drain(); writer.close()
    return worker


@pytest.mark.parametrize("status", [400, 500, 502, 503])
def test_a_failed_answer_costs_nothing(relay, status):
    app = relay.make(relay.socket)
    async def flow():
        before = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        got = (await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0]
        after = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        return got, before - after
    assert relay_with(relay, worker_replying(status), flow) == (status, 0)


def test_only_a_delivered_answer_is_charged_ten_units(relay):
    app = relay.make(relay.socket)
    async def flow():
        before = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        got = (await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0]
        after = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        return got, before - after
    assert relay_with(relay, worker_replying(200, b'{"ok":true,"answer":"fine"}'), flow) == (200, 10)


def test_an_unreachable_worker_costs_nothing(relay):
    app = relay.make(relay.socket)   # no server listening on the socket
    async def flow():
        got = (await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0]
        return got, json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
    assert asyncio.run(flow()) == (503, 400)


def test_an_exhausted_allowance_is_refused_before_the_worker_is_asked(relay, tmp_path):
    app = relay.make(relay.socket)
    for _ in range(12):
        assert app.budget.consume("192.0.2.10", "/api/ask/nl")       # spend the hour (120 units)
    assert app.budget.has_allowance("192.0.2.10", "/api/ask/nl") is False
    status, body = relay_with(relay, worker_replying(200), lambda: call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))
    assert status == 429 and b"query_quota_exceeded" in body and not relay.seen


def test_a_graph_refusal_is_an_answer_and_is_charged(relay):
    app = relay.make(relay.socket)
    async def flow():
        before = json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
        got = (await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0]
        return got, before - json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
    body = b'{"ok":false,"stage":"resolve","reason":"\'x\' is not a Microbe in this graph"}'
    assert relay_with(relay, worker_replying(200, body), flow) == (200, 10)


def test_key_rejections_are_free_but_capped_per_visitor(relay):
    app = relay.make(relay.socket)
    async def flow():
        statuses = [(await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0] for _ in range(11)]
        return statuses, json.loads((await call(app, "/api/quota"))[1])["day"]["remaining"]
    statuses, remaining = relay_with(relay, worker_replying(502), flow)
    assert statuses == [502] * 10 + [429] and remaining == 400


def test_our_own_errors_never_count_against_the_visitor(relay):
    app = relay.make(relay.socket)
    async def flow():
        return [(await call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))[0] for _ in range(12)]
    assert set(relay_with(relay, worker_replying(503), flow)) == {503}


def test_a_ledger_fault_after_a_paid_answer_still_delivers_it(relay, monkeypatch):
    from app.public.budget import BudgetError
    app = relay.make(relay.socket)
    monkeypatch.setattr(app.budget, "consume", lambda *a: (_ for _ in ()).throw(BudgetError("busy")))
    status, body = relay_with(relay, worker_replying(200, b'{"ok":true,"answer":"fine"}'),
                              lambda: call(app, "/api/ask/nl", b"q=hello+world", [(b"x-gemini-key", KEY.encode())]))
    assert status == 200 and json.loads(body)["answer"] == "fine"


# ── translational context (per quoted sentence, never the edge-wide model_systems union) ─────────
class TitledPermissions(ApprovedFixturePermissions):
    """Every source is quotable and carries a title, as release receipts do."""
    TITLES = {"901": "Effects of high concentrate rations on ruminal fermentation of yaks",
              "905": "Lactobacillus acidophilus in adults with antibiotic-associated diarrhea"}

    def receipt(self, pmid, sentence, condition=None):
        return {**super().receipt("123", sentence, condition), "pmid": pmid, "title": self.TITLES.get(pmid),
                "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"}


BENCHMARK_SENTENCES = {
    # PMID 36246255 shape: rumen acidosis, on an edge whose union tags read Animal + Human.
    "901": ("When high concentrate diets are fed for a long period, the concentrate is rapidly fermented "
            "in the rumen, producing lactic acid causing rumen acidosis.", "When high concentrate diets are fed for a long period"),
    # Laboratory ZnO nanoparticle synthesis, on an edge tagged Human.
    "902": ("Novel approach for biosynthesizing of zinc oxide nanoparticles using Lactobacillus gasseri.", None),
    # A substrate-dependent SCFA claim.
    "903": ("Inulin and Lactobacillus rhamnosus GG combination released the highest concentrations of SCFAs.",
            "Inulin and Lactobacillus rhamnosus GG combination"),
    "904": ("Lactobacillus acidophilus produces lactic acid.", None),
    "905": ("Lactobacillus acidophilus reduced diarrhea in patients receiving antibiotics.", "patients receiving antibiotics"),
}


@pytest.fixture
def benchmark_store(tmp_path):
    from app.public.store import PublicStore
    from scripts.build_public_graph import build_public_graph
    node = lambda curie, cls, name: {"id": curie, "labels": ["Entity", cls], "properties": {"name": name, "grounding": curie}}
    nodes = [node("NCBITaxon:10", "Microbe", "lactobacillus acidophilus"), node("NCBITaxon:11", "Microbe", "lactobacillus gasseri"),
             node("NCBITaxon:12", "Microbe", "lactobacillus rhamnosus"), node("CHEBI:10", "Metabolite", "lactic acid"),
             node("CHEBI:11", "Metabolite", "zno"), node("CHEBI:12", "Metabolite", "scfas"),
             node("MONDO:10", "Outcome", "acidosis"), node("MONDO:11", "Outcome", "diarrhea")]
    def props(pmid, systems, substrate=None):
        sentence, condition = BENCHMARK_SENTENCES[pmid]
        return {"support": 1, "ev_pmids": [pmid], "pmids": [pmid], "model_systems": list(systems),
                "ev_sentences": [sentence], "ev_conditions": [condition],
                "ev_condition_kinds": ["intervention" if condition else None], "ev_substrates": [substrate]}
    edge = lambda s, t, k, p: {"source_id": s, "target_id": t, "edge_type": k, "properties": p}
    edges = [edge("CHEBI:10", "MONDO:10", "POSITIVELY_ASSOCIATED_WITH", props("901", ("Animal", "Human"))),
             edge("NCBITaxon:11", "CHEBI:11", "PRODUCES", props("902", ("Human",))),
             edge("NCBITaxon:12", "CHEBI:12", "PRODUCES", props("903", ("Human", "In vitro"), "Inulin")),
             edge("NCBITaxon:10", "CHEBI:10", "PRODUCES", props("904", ("Human",))),
             edge("NCBITaxon:10", "MONDO:11", "NEGATIVELY_ASSOCIATED_WITH", props("905", ("Clinical Trial", "Human")))]
    write_rows(tmp_path / "n.gz", nodes); write_rows(tmp_path / "e.gz", edges)
    build_public_graph(tmp_path / "n.gz", tmp_path / "e.gz", TitledPermissions(), tmp_path / "out")
    return PublicStore(tmp_path / "out" / "snapshot.json", tmp_path / "out" / "data")


@pytest.mark.parametrize("text,tier", [
    ("lactic acid causing rumen acidosis in dairy cows", "veterinary"),
    ("ZnO addition to pig diets decreased diarrhea", "veterinary"),
    ("biosynthesis of ZnO nanoparticles by Lactobacillus gasseri", "in_vitro"),
    ("anticancer effects of ZnO nanoparticles in human breast cancer cell lines", "in_vitro"),
    ("riboflavin protects against chemically induced colitis in mice", "animal_model"),
    ("vitamin-deficient guinea pigs were susceptible to infection", "animal_model"),
    ("folate concentrations are lower in obese patients", "human"),
    ("infants with cow's milk allergy tolerated the formula", "human"),
    ("B. infantis with human milk oligosaccharides increases SCFA production", "unspecified"),
    ("acids produced by L. salivarius in the medium-chain fraction", "unspecified"),
])
def test_the_tier_is_read_from_the_sentence(text, tier):
    from app.public_ask.translational import study_context
    assert study_context(text)["tier"] == tier


def test_the_title_is_a_labelled_fallback_and_substrates_and_sites_are_named():
    from app.public_ask.translational import study_context
    fallback = study_context("Lactic acid accumulated.", title="Rumen fermentation in dairy goats")
    assert fallback["tier"] == "veterinary" and fallback["basis"] == "paper title"
    assert study_context("Lactic acid accumulated.")["basis"] == "no cue in sentence or title"
    context = study_context("Inulin and LGG combination released SCFAs and lowered vaginal pH.", substrate="Inulin")
    assert context["substrates_named"] == ["Inulin"] and context["sites"] == ["vaginal"]
    assert study_context("ZnO nanoparticles were synthesized")["lab_synthesis"] is True
    assert study_context("L. salivarius colonies")["sites"] == []          # neither saliva nor colon


def test_rows_tier_each_sentence_even_when_the_edge_union_says_human(benchmark_store):
    from app.public_ask.tools import PublicGraphTools
    tools = PublicGraphTools(benchmark_store)
    rumen = tools.metabolite_outcome("lactic acid", "acidosis")[0]
    assert rumen["model_systems"] == ["Animal", "Human"]
    context = rumen["sentence_context"][0]
    assert context["study_context"]["tier"] == "veterinary" and context["study_context"]["sites"] == ["rumen"]
    assert context["experimental_condition"] == "When high concentrate diets are fed for a long period"
    zno = tools.produces("lactobacillus gasseri")[0]["sentence_context"][0]["study_context"]
    assert zno["tier"] == "in_vitro" and zno["lab_synthesis"] is True
    inulin = tools.produces("lactobacillus rhamnosus")[0]["sentence_context"][0]
    assert inulin["substrate"] == "Inulin" and inulin["condition_kind"] == "intervention"


def test_each_condition_reaches_the_model_inside_its_own_sentences_evidence_object(benchmark_store):
    from app.backend.ask_nl import pair_evidence
    from app.public_ask.tools import PublicGraphTools
    rows = PublicGraphTools(benchmark_store).metabolite_outcome("lactic acid", "acidosis")
    tags = {}
    paired = pair_evidence(rows, tags=tags)
    item = next(row for row in paired if row["target"] == "acidosis")
    assert "conditions" not in item and "sentence_context" not in item
    evidence = item["evidence"][0]
    assert evidence["sentence"].startswith("When high concentrate") and evidence["study_context"]["tier"] == "veterinary"
    assert evidence["experimental_condition"] == "When high concentrate diets are fed for a long period"
    assert tags[evidence["ref"]]["tier"] == "veterinary" and "pmid" not in evidence


def test_a_human_question_orders_rows_by_their_own_sentences(benchmark_store):
    from app.public_ask.gateway import answer
    route = json.dumps({"tool": "microbe_panel", "args": {"microbes": ["Lactobacillus acidophilus", "Lactobacillus gasseri",
                                                                       "Lactobacillus rhamnosus"]}})
    status, body = answer("Under what condition are these good for the human body?", KEY, benchmark_store,
                          client_factory=reply(route, "ok"))
    tiers = [min((c["study_context"]["tier"] for c in r["sentence_context"]), key=["human", "animal_model", "unspecified",
                                                                                   "veterinary", "in_vitro"].index)
             for r in body["rows"]]
    assert status == 200 and body["rows_ordered_by_human_proximity"] is True
    assert tiers[0] == "human" and tiers == sorted(tiers, key=["human", "animal_model", "unspecified", "veterinary", "in_vitro"].index)
    status, body = answer("Which metabolites do these strains make?", KEY, benchmark_store, client_factory=reply(route, "ok"))
    assert body["rows_ordered_by_human_proximity"] is False


def test_a_citation_under_the_wrong_translational_heading_is_reported(benchmark_store):
    from app.public_ask.gateway import answer
    route = json.dumps({"tool": "metabolite_outcome", "args": {"metabolite": "lactic acid", "outcome": "acidosis"}})
    wrong = "## 1. Human Clinical Evidence & Direct Benefits\nLactic acid causes acidosis [E1].\n## 3. Contextual Caveats"
    # Not a human-focused question, so rows keep query order and E1 is the rumen sentence.
    status, body = answer("How is lactic acid linked to acidosis?", KEY, benchmark_store, client_factory=reply(route, wrong))
    assert body["rows_ordered_by_human_proximity"] is False and body["citation_integrity"]["translational_misplacements"] == [
        {"section": 1, "ref": "E1", "pmid": "901", "tier": "veterinary"}]
    right = ("## 1. Human Clinical Evidence & Direct Benefits\nNo such evidence in these rows.\n"
             "## 3. Contextual Caveats & Non-Human Boundary Warnings\nIn yaks, rumen acidosis [E1] is livestock-specific.")
    status, body = answer("How is lactic acid linked to acidosis?", KEY, benchmark_store, client_factory=reply(route, right))
    assert body["citation_integrity"]["translational_misplacements"] == []


def test_the_writer_is_told_the_translational_boundaries_and_the_three_headings():
    from app.backend.ask_nl import _WRITER_TRANSLATIONAL
    for phrase in ("never call a sentence human evidence because `model_systems` lists Human",
                   "Rumen processes", "SUBSTRATE DEPENDENCY", "ANATOMICAL SITE", "lab_synthesis",
                   "**1. Human Clinical Evidence & Direct Benefits**", "**2. Mechanistic & Preclinical Evidence**",
                   "**3. Contextual Caveats & Non-Human Boundary Warnings**"):
        assert phrase in _WRITER_TRANSLATIONAL


def test_rows_without_tiers_get_the_base_writer_prompt_only():
    """The protected backend's rows carry no `study_context`; its narrator prompt must not change."""
    from app.backend import ask_nl
    seen = []
    client = reply("ok", "ok", seen=seen)("k")
    ask_nl.narrate("q", "path", [{"pmids": ["1"], "sentences": ["S."], "conditions": ["c"]}], client=client, model="m")
    ask_nl.narrate("q", "path", [{"pmids": ["1"], "sentences": ["S."],
                                  "sentence_context": [{"study_context": {"tier": "human"}}]}], client=client, model="m")
    base, tiered = (json.loads(message)[0]["content"] for message in seen)
    assert base == ask_nl._WRITER_SYSTEM and tiered == ask_nl._WRITER_SYSTEM + "\n\n" + ask_nl._WRITER_TRANSLATIONAL


def test_misaligned_sentence_context_is_never_sent_as_a_loose_array():
    from app.backend.ask_nl import pair_evidence
    paired = pair_evidence({"pmids": ["1", "2"], "sentences": ["A.", "B."], "sentence_context": [{"x": 1}]}, tags={})
    assert "sentence_context" not in paired and "x" not in json.dumps(paired["evidence"])


@pytest.mark.parametrize("text,tier", [
    ("Secondary bile acid biosynthesis by gut bacteria was reduced in patients with IBD.", "human"),
    ("Silver nanoparticles reduced plaque in patients.", "human"),
    ("Infants with cow milk protein allergy improved.", "human"),
    ("cows' milk allergy in infants", "human"),
    ("Bovine colostrum supplementation in athletes", "human"),
    ("Butyrate steers macrophage differentiation in patients", "human"),
    ("Dog ownership in infancy reduced atopy in children", "human"),
    ("Caco-2 cells were grown with 10% fetal bovine serum", "in_vitro"),
])
def test_human_exposures_and_reagents_are_not_read_as_livestock_or_lab_synthesis(text, tier):
    from app.public_ask.translational import study_context
    context = study_context(text)
    assert context["tier"] == tier and context["lab_synthesis"] is False


@pytest.mark.parametrize("prose,expected", [
    ("**2. Mechanistic & Preclinical Evidence**\n1. Human clinical relevance is shown in mice [E3].", []),
    ("## Human Clinical Evidence & Direct Benefits\nZ [E3, E2]", [3]),
    ("### 1) Human Clinical Evidence\nZ [E1]", [1]),
    ("**3. Contextual Caveats & Non-Human Boundary Warnings**\nRumen [E1]", []),
    ("**2. Mechanistic & Preclinical Evidence**\nRumen [E1]", [1]),
])
def test_section_headings_are_whole_lines_named_by_title(prose, expected):
    from app.backend.ask_nl import translational_misplacements
    tags = {"E1": {"pmid": "1", "tier": "veterinary"}, "E2": {"pmid": "2", "tier": "human"},
            "E3": {"pmid": "3", "tier": "animal_model"}}
    assert [int(item["pmid"]) for item in translational_misplacements(prose, tags)] == expected


def test_body_weight_is_not_a_question_about_people():
    from app.public_ask.translational import human_focused
    assert not human_focused("What changes body weight in mice?") and human_focused("Is this good for the human body?")


@pytest.mark.parametrize("text", [" " * 50_000, " " * 50_000 + "1. x", "\t" * 50_000, "#* " * 20_000 + "Human"])
def test_the_section_detector_is_linear_on_adversarial_model_output(text):
    """It runs on raw model output that a question can steer; a backtracking prefix took 11.9 s
    on 8,000 spaces. 50,000 characters must stay far below one second."""
    import time
    from app.backend.ask_nl import translational_misplacements
    start = time.perf_counter()
    translational_misplacements(text, {"E1": {"pmid": "1", "tier": "veterinary"}})
    assert time.perf_counter() - start < 0.5


def test_cue_matching_is_linear_on_long_hyphenated_tokens():
    import time
    from app.public_ask.translational import study_context
    start = time.perf_counter()
    study_context("a-" * 20_000 + " glucose-containing medium")
    assert time.perf_counter() - start < 0.5
