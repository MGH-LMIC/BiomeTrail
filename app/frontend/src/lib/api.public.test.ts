import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const digest = "a".repeat(64);
const classes = ["Microbe", "Enzyme", "Metabolite", "Transporter", "Receptor", "Cytokine", "Pathway", "Outcome"];
const nodes = classes.map((node_class, index) => ({ id: `${node_class.toLowerCase()} entity`, grounding: `TEST:${index}`, node_class, degree: 1 }));
const link = { source: nodes[0].id, target: nodes[7].id, edge_type: "NEGATIVELY_ASSOCIATED_WITH", tier: "association", lane: "Microbe->Outcome", support: 40, primary_support: 7, model_systems: ["human"], strength_tier: "high", hedged: false, provenance: "primary", provenance_tier: "PRIMARY" };
const graph = { nodes, links: [link], meta: { nodes: 8, links: 1, mechanistic: 0, association: 1, papers_excluded: true, note: "Complete display graph", total_nodes: 8, total_links: 1, truncated: false } };
const catalog = { version: "real-graph-release", attribution: "BiomeTrail implementation by Junseong Lee", counts: { nodes: 8, links: 1 }, permissions: { permitted_quotes: 1, citation_only: 1, relabelled_nodes: 0, excluded_nodes: 0, notice: "Publication permissions are recorded per source." } };
const receipt = { pmid: "12345678", permission_status: "citation_only", permission_reason: "Redistribution permission has not been established for this source text.", license: null, license_url: null, source_url: "https://pubmed.ncbi.nlm.nih.gov/12345678/", title: "A source study", authors: ["A. Author"], year: 2025, copyright: null, change_note: "Quotation withheld; factual citation retained." };
const evidence = { src: nodes[0].id, dst: nodes[7].id, edges: [{ edge_type: link.edge_type, support: 40, pmids: [receipt.pmid], sentences: [""], ev_pmids: [receipt.pmid], ev_sentences: [""], ev_conditions: [null], ev_substrates: [null], public_receipts: [receipt] }] };
/*
* Independent BTRL v1 encoder (layout: scripts/public_display.py) for the adapter's decoder.
*/
function geometry(options: { magic?: string; target?: number } = {}): Uint8Array {
  const vocab = new TextEncoder().encode(JSON.stringify({ classes, edge_types: [link.edge_type], lanes: [link.lane],
    strength_tiers: ["high"], model_systems: ["human"], provenance: ["primary", "cited_proxy", "secondary"],
    provenance_tiers: ["PRIMARY", "CITED_PROXY", "SECONDARY"], sectors: { Microbe: ["Firmicutes"] }, mechanistic: 0 }));
  const bytes = new Uint8Array(32 + 8 * 8 + 20 + vocab.length), view = new DataView(bytes.buffer);
  bytes.set(new TextEncoder().encode(options.magic ?? "BTRL"));
  view.setUint16(4, 1, true); view.setUint16(6, 32, true); view.setUint32(8, 8, true); view.setUint32(12, 1, true);
  view.setUint16(16, 8, true); view.setUint16(18, 20, true); view.setUint32(20, vocab.length, true);
  classes.forEach((_, i) => { bytes.set([i, 255, 0, i === 0 ? 0 : 255], 32 + i * 8); });
  const at = 32 + 64;
  view.setUint32(at, 0, true); view.setUint32(at + 4, options.target ?? 7, true);
  bytes.set([0, 0, 0, 1 << 2 | 1 << 4], at + 8);
  view.setUint16(at + 12, 40, true); view.setUint16(at + 14, 7, true); view.setUint16(at + 16, 1, true);
  bytes.set(vocab, at + 20);
  return bytes;
}
function binary(bytes: Uint8Array) { return new Response(bytes as unknown as BodyInit, { headers: { "Content-Type": "application/octet-stream", "X-Public-Snapshot-SHA256": digest } }); }
const decoded = {
  nodes: classes.map((node_class, i) => ({ id: `#${i}`, node_class, degree: i === 0 || i === 7 ? 1 : 0, primary_class: null,
    also_valid_classes: [], sector: i === 0 ? "Firmicutes" : null, ...(i === 0 ? { name: nodes[0].id } : {}) })),
  links: [{ ...link, source: "#0", target: "#7" }],
};
function json(value: unknown, status = 200, hash = digest) { return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json", "X-Public-Snapshot-SHA256": hash } }); }
function serve() {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "https://biometrail.com");
    switch (url.pathname) {
      case "/healthz": return json({ enabled: true });
      case "/api/public/catalog": return json(catalog);
      case "/api/graph/full": return binary(geometry());
      case "/api/graph/landmarks": return json({ landmarks: [{ idx: 0, name: nodes[0].id }] });
      case "/api/search": return json({ results: [{ id: "TEST:7", idx: 7, name: nodes[7].id, label: "Outcome" }] });
      case "/api/graph/ego": return json({ ...graph, meta: { nodes:8, links:1, mechanistic:0, association:1, papers_excluded:true,note:"Bounded neighbours", seeds: JSON.parse(url.searchParams.get("ids_json")!), unresolved: [], depth: Number(url.searchParams.get("depth")), truncated: false, bounds: { min_support: 1, per_node: 30, cap: 1000 } } });
      case "/api/evidence": return json(url.searchParams.has("src_idx") ? { ...evidence, src: nodes[0].id, dst: nodes[7].id, src_idx: 0, dst_idx: 7, src_grounding: "TEST:0", dst_grounding: null } : evidence);
      case "/api/entity/card": return url.searchParams.has("idx")
        ? json({ found: true, asked: url.searchParams.get("idx"), ambiguous: false, reason: null, cards: [{ id: "TEST:7", idx: 7, name: nodes[7].id, grounding: "TEST:7", classes: ["Outcome"], taxon_rank: null, role_facets: null, degree: { edges: 1, neighbours: 1 }, lanes: [], top_neighbours: [{ name: nodes[0].id, grounding: "TEST:0", node_class: "Microbe", n: 1, idx: 0 }] }] })
        : json({ found: false, asked: url.searchParams.get("name") ?? url.searchParams.get("curie"), cards: [], reason: "Not in the approved graph." });
      case "/api/model-systems": return json({ model_systems: ["human", "mouse"] });
      case "/api/stats": return json({ nodes: [{ label: "Microbe", n: 1 }], edges: [{ edge_type: link.edge_type, n: 1 }] });
      default: throw new Error("Unexpected network surface: " + url.pathname);
    }
  });
  vi.stubGlobal("fetch", fetcher); return fetcher;
}
beforeEach(() => vi.resetModules());
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("real graph public adapter", () => {
  it("keeps browsing after an explicit missing relationship in the walkthrough", async () => {
    const fetcher = serve();
    const { api, publicSession } = await import("./api.public");
    const notify = vi.fn();
    publicSession.subscribeUnavailable(notify);
    publicSession.start();
    fetcher.mockResolvedValueOnce(new Response('{"error":"not_found"}', {
      status: 404, headers: { "Content-Type": "application/json" },
    }));
    await expect(api.evidence("a microbe", "a metabolite", true)).rejects.toThrow("Relationship unavailable");
    expect(notify).not.toHaveBeenCalled();
    expect(await publicSession.check()).toBe(true);
  });

  it.each([
    [404, "local_route_unavailable"], [503, "public_disabled"],
  ])("still clears the session on a guided evidence error %d %s", async (status, error) => {
    const fetcher = serve();
    const { api, publicSession } = await import("./api.public");
    const notify = vi.fn();
    publicSession.subscribeUnavailable(notify);
    publicSession.start();
    fetcher.mockResolvedValueOnce(json({ error }, status));
    await expect(api.evidence("a microbe", "a metabolite", true)).rejects.toThrow();
    expect(notify).toHaveBeenCalledTimes(1);
  });

  it.each(["mismatched 404 digest", "headerless 404 after release rollover"])(
    "still clears cached public data on a %s", async (scenario) => {
      const fetcher = serve();
      const { api, publicSession } = await import("./api.public");
      publicSession.start();
      await api.full();
      const notify = vi.fn();
      publicSession.subscribeUnavailable(notify);
      if (scenario === "mismatched 404 digest") {
        fetcher.mockResolvedValueOnce(json({ error: "not_found" }, 404, "b".repeat(64)));
      } else {
        fetcher.mockResolvedValueOnce(new Response('{"error":"not_found"}', {
          status: 404, headers: { "Content-Type": "application/json" },
        })).mockResolvedValueOnce(json(catalog, 200, "b".repeat(64)));
      }
      await expect(api.evidence("a microbe", "a metabolite", true)).rejects.toThrow();
      expect(notify).toHaveBeenCalledTimes(1);
      expect(api.publicMetadata()).toBeNull();
    },
  );

  it("uses anonymous metadata without contacting an authentication endpoint", async () => {
    const fetcher = serve(); const { api } = await import("./api.public");
    expect((await api.authConfig()).configured).toBe(false);
    expect((await api.authMe()).signed_in).toBe(false);
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("decodes the identity-free map into every class, sector, relation tier and model field", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    const full = await api.full();
    expect(full.nodes).toEqual(decoded.nodes);
    expect(full.links).toEqual(decoded.links);
    expect(full.meta).toMatchObject({ nodes: 8, links: 1, mechanistic: 0, association: 1, total_nodes: 8, total_links: 1, truncated: false });
    expect(api.publicMetadata()).toEqual(catalog);
    //  Only the published landmark has a name; every other entity is an opaque token until selected.
    expect(api.displayName("#0")).toBe(nodes[0].id);
    expect(api.displayName("#7")).toBe("Outcome · click to identify");
    expect(api.viewId(nodes[0].id)).toBe("#0"); expect(api.knownName("#7")).toBeNull();
    full.nodes[0].id = "renderer-mutation"; full.links[0].source = "renderer-mutation";
    expect((await api.full()).nodes[0].id).toBe("#0");
    expect((await api.full()).links[0].source).toBe("#0");
    //  The map URL names the release the catalog announced: the edge cache key cannot outlive it.
    expect(fetcher.mock.calls.map(([path]) => path).sort()).toEqual([`/api/graph/full?release=${digest}`, "/api/graph/landmarks", "/api/public/catalog"]);
  });
  it.each([["magic", { magic: "JSON" }], ["out-of-range endpoint", { target: 8 }]])("rejects a geometry buffer with a bad %s", async (_label, options) => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    fetcher.mockImplementation(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), "https://biometrail.com").pathname;
      return path === "/api/graph/full" ? binary(geometry(options)) : path === "/api/graph/landmarks" ? json({ landmarks: [] }) : json(catalog);
    });
    await expect(api.full()).rejects.toThrow(); expect(api.publicMetadata()).toBeNull();
  });
  it("rehydrates one selected entity by its opaque index and learns names from the card", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    await api.full();
    const card = await api.entity("#7");
    const url = new URL(String(fetcher.mock.calls[fetcher.mock.calls.length - 1][0]), "https://biometrail.com");
    expect([...url.searchParams.entries()]).toEqual([["idx", "7"]]);
    expect(card.cards![0].name).toBe(nodes[7].id);
    expect((card.cards![0].top_neighbours[0] as { id?: string }).id).toBe("#0");
    expect(api.displayName("#7")).toBe(nodes[7].id); expect(api.viewId(nodes[7].id)).toBe("#7");
    const pair = await api.evidence("#0", "#7");
    const pairUrl = new URL(String(fetcher.mock.calls[fetcher.mock.calls.length - 1][0]), "https://biometrail.com");
    expect([...pairUrl.searchParams.keys()]).toEqual(["src_idx", "dst_idx"]);
    expect([pair.src, pair.dst]).toEqual(["#0", "#7"]);
    expect([pair.src_grounding, pair.dst_grounding]).toEqual(["TEST:0", null]);
    const ego = await api.ego(["#7"], 1, 1);
    expect(JSON.parse(new URL(String(fetcher.mock.calls[fetcher.mock.calls.length - 1][0]), "https://biometrail.com").searchParams.get("ids_json")!)).toEqual([nodes[7].id]);
    expect(ego.nodes.length).toBe(8);
    await expect(api.ego(["#5"], 1, 1)).rejects.toThrow();
  });
  it("uses the real bounded search endpoint and preserves canonical IDs separately from names", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    const query = "butyrate & limit=999 / ../private";
    const results = await api.search(query);
    expect(results.results[0]).toEqual({ id: "TEST:7", idx: 7, name: nodes[7].id, label: "Outcome" });
    expect(api.viewId(nodes[7].id)).toBe("#7");
    const url = new URL(String(fetcher.mock.calls[0][0]), "https://biometrail.com");
    expect([...url.searchParams.keys()]).toEqual(["query"]); expect(url.searchParams.get("query")).toBe(query);
  });
  it("sends up to eight exact ego seeds including commas, with bounded depth and query cost", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    await expect(api.ego(Array(9).fill("one"), 1, 1)).rejects.toThrow();
    await expect(api.ego(["one"], 3, 1)).rejects.toThrow();
    await expect(api.ego(["one"], 1, 1, 101)).rejects.toThrow();
    expect(fetcher).not.toHaveBeenCalled();
    const name = "interleukin 1, beta";
    await api.ego([name], 2, 1);
    const url = new URL(String(fetcher.mock.calls[0][0]), "https://biometrail.com");
    expect(url.pathname).toBe("/api/graph/ego"); expect(JSON.parse(url.searchParams.get("ids_json")!)).toEqual([name]);
    expect(url.searchParams.get("depth")).toBe("2"); expect(url.searchParams.get("cap")).toBe("1500");
  });
  it("retains citation-only receipt rows and source IDs without manufacturing quotations or support", async () => {
    serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    const result = await api.evidence(nodes[0].id, nodes[7].id);
    expect(result).toEqual(evidence); expect(result.edges[0].support).toBe(40);
    expect(result.edges[0].ev_sentences).toEqual([""]);
    expect(result.edges[0].public_receipts?.[0].permission_status).toBe("citation_only");
  });
  it("rejects a withheld quotation or condition leaked beside a citation-only receipt", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    fetcher.mockImplementationOnce(async () => json({ ...evidence, edges: [{ ...evidence.edges[0], ev_conditions: ["private quotation"], ev_sentences: ["private quotation"] }] }));
    await expect(api.evidence(nodes[0].id, nodes[7].id)).rejects.toThrow();
    expect(api.publicMetadata()).toBeNull();
  });
  it("uses original entity identifiers and carries server model-system filters", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    await api.entity(undefined, "CHEBI:17968");
    const url = new URL(String(fetcher.mock.calls[0][0]), "https://biometrail.com");
    expect(url.pathname).toBe("/api/entity/card"); expect([...url.searchParams.keys()]).toEqual(["curie"]);
    expect(await api.modelSystems()).toEqual({ model_systems: ["human", "mouse"] });
  });
  it("never sends credentials and blocks paid, mutation, session and export methods locally", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start();
    //  A custom question needs a key-shaped value; anything else is refused locally, sending nothing.
    await expect(api.askNl("question", 25, "must-not-transmit")).resolves.toMatchObject({ ok: false });
    await expect(api.authSignIn("must-not-transmit")).rejects.toThrow();
    await expect(api.authSignOut()).rejects.toThrow();
    expect(() => api.exportUrl("all", "all", "all")).toThrow();
    expect(fetcher).not.toHaveBeenCalled();
    await api.full();
    for (const [, init] of fetcher.mock.calls as unknown as [string, RequestInit][]) expect(init).toMatchObject({ method: "GET", credentials: "omit", cache: "no-store", redirect: "error" });
  });
  it("clears cached graph/metadata and rejects stale responses after public shutdown", async () => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); const notify = vi.fn(); publicSession.subscribeUnavailable(notify); publicSession.start();
    await api.full(); fetcher.mockImplementationOnce(async () => json({ enabled: false }));
    expect(await publicSession.check()).toBe(false); expect(notify).toHaveBeenCalledTimes(1);
    expect(api.publicMetadata()).toBeNull(); await expect(api.full()).rejects.toThrow();
    publicSession.start(); await api.full(); expect(fetcher.mock.calls.filter(([path]) => String(path).startsWith("/api/graph/full?release="))).toHaveLength(2);
  });
  it("cannot reinsert a response from an aborted generation even if fetch ignores abort", async () => {
    let finish: (value: Response) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })));
    const { api, publicSession } = await import("./api.public"); publicSession.start();
    const pending = api.search("butyrate"); publicSession.stop(); publicSession.start(); finish(json({ results: [] }));
    await expect(pending).rejects.toThrow(); expect(api.publicMetadata()).toBeNull();
  });
  it("aborts stalled health checks after eight seconds", async () => {
    const { publicSession } = await import("./api.public"); vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_path, init: RequestInit) => new Promise<Response>((_resolve, reject) => { init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))); })));
    const notify = vi.fn(); publicSession.subscribeUnavailable(notify); publicSession.start();
    const check = publicSession.check(); await vi.advanceTimersByTimeAsync(8000);
    expect(await check).toBe(false); expect(notify).toHaveBeenCalledTimes(1);
  });
  it.each(["503", "429", "html", "release-change", "unknown-field"])("fails closed on %s", async (failure) => {
    const fetcher = serve(); const { api, publicSession } = await import("./api.public"); publicSession.start(); await api.modelSystems();
    fetcher.mockImplementationOnce(async () => failure === "html" ? new Response("login", { headers: { "Content-Type": "text/html" } }) : failure === "release-change" ? json({ results: [] }, 200, "b".repeat(64)) : failure === "unknown-field" ? json({ results: [], private: "hidden" }) : json({}, Number(failure)));
    await expect(api.search("butyrate")).rejects.toThrow(); await expect(api.search("butyrate")).rejects.toThrow();
  });
});

describe("mounted public transport", () => {
  it("prefixes binary, JSON, quota and health requests while keeping release binding", async () => {
    vi.stubGlobal("__PUBLIC_API_PREFIX__", "/biometrail/api");
    const fetcher = serve();
    const root = fetcher.getMockImplementation()!;
    fetcher.mockImplementation(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (!path.startsWith("/biometrail/api/")) throw new Error("Request escaped the mount");
      const logical = path === "/biometrail/api/healthz" ? "/healthz" : path.replace("/biometrail/api/", "/api/");
      if (logical === "/api/quota") return json({ hour: { limit: 120, remaining: 100, resets_at: 1 }, day: { limit: 400, remaining: 380, resets_at: 2 }, ask_cost: 10, ask_available: false });
      return root(logical);
    });
    const { api, publicSession } = await import("./api.public");
    publicSession.start();
    expect((await api.full()).nodes).toHaveLength(8);
    expect((await api.search("entity")).results).toHaveLength(1);
    expect(await publicSession.check()).toBe(true);
    expect((await api.quota())?.ask_available).toBe(false);
    expect(fetcher.mock.calls.map(([path]) => path)).toContain(`/biometrail/api/graph/full?release=${digest}`);
    publicSession.stop();
  });
});
