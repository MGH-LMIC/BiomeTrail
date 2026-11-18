//  Typed client for the evidence-graph Spine Explorer backend (FastAPI, unchanged this turn).
//  All calls hit /api and are proxied to the backend by Vite in dev (see vite.config.ts).

/*
* `empty_reason` is set ONLY on traversals that return nothing by construction (an excluded lane,
 *  or a lane that was never produced). Its presence is what lets the UI say WHY the canvas is blank
 *  instead of rendering a silent zero that reads as a bug.
*/
export interface Traversal { id: string; name: string; desc: string; empty_reason?: string; bound_note?: string; quality_note?: string }

export interface RawNode { id: string; name?: string; grounding?: string; node_class?: string }

/*
* Index-aligned attribution and redistribution status of a real graph evidence receipt.
*/
export interface PublicReceipt {
  pmid: string; permission_status: "permitted_quote" | "citation_only"; permission_reason: string;
  license: string | null; license_url: string | null; source_url: string; title: string | null;
  authors: string[]; year: number | null; copyright: string | null; change_note: string | null;
}
export interface PublicMetadata {
  version: string; attribution: string;
  counts: { nodes: number; links: number };
  permissions: { permitted_quotes: number; citation_only: number; relabelled_nodes: number;
    excluded_nodes: number; notice: string };
}
export interface EntityCardPayload {
  found: boolean; asked: string; ambiguous?: boolean; _ambiguity_note?: string | null; reason?: string;
  cards?: {
    id: string; name: string; grounding: string | null; classes: string[]; taxon_rank: string | null;
    role_facets: { direct: string[]; inherited: string[]; source: string } | null;
    degree: { edges: number; neighbours: number };
    lanes: { edge_type: string; direction: string; other_class: string; n: number }[];
    top_neighbours: { id?: string; name: string; grounding: string | null; node_class: string; n: number;
      primary_class?: string | null; also_valid_classes?: string[] | null }[];
  }[];
}

/*
* Answer from the natural-language layer.
 * `answer` is prose written by the model from `rows` ONLY — it never sees the corpus, so it cannot
 * introduce an edge the graph does not hold. `ok:false` is a REFUSAL, not an error: the graph
 * deliberately excludes some questions (direct microbe→disease) and an unresolvable entity is
 * declined rather than guessed. Render `reason` in that case; it is the useful answer.
*/
export interface NlAnswer {
  ok: boolean;
  tool?: string;
  args?: Record<string, string | string[]>;
  rows?: unknown;
  answer?: string | null;
  reason?: string;
  stage?: string;
  /*
* Public custom questions: names the graph could not resolve, and legacy → current taxon names.
*/
  unresolved?: string[];
  resolved_as?: Record<string, string>;
  model?: string;
  unsupported_mentions?: string[];
  /*
* Sentence-cited claims carry `cited_pmids`; dataset-record claims carry `cited_references`.
*/
  miscited_claims?: { claim: string; cited_pmids?: string[]; entity_absent_from_cited_sentence?: string;
                      cited_references?: string[]; entity_absent_from_cited_record?: string }[];
  /*
* Dataset records attached to a diet or drug question, with each source file's licence.
*/
  reference_anchors?: {
    status: Record<"food" | "drug", "not_requested" | "unavailable" | "not_anchored" | "anchored">;
    food: { foodb_compound: string }[];
    drug: { drugcentral_struct_id: number }[];
    provenance: Partial<Record<"food" | "drug", { licence_of_this_file?: string; sources?: unknown }>>;
  };
  /*
* Every citation token checked against its own pool; `unknown` = cited but never supplied.
*/
  citation_check?: { ok: boolean } & Record<"pmid" | "foodb" | "drugcentral", { cited: string[]; unknown: string[] }>;
  citation_integrity?: { reference_separation?: { finding: string; section?: string; token?: string }[] };
}

export interface QuotaWindow { limit: number; remaining: number; resets_at: number }
/*
* The public visitor's remaining allowance; a custom question costs `ask_cost` units.
*/
export interface PublicQuota { hour: QuotaWindow; day: QuotaWindow; ask_cost: number; ask_available: boolean }

export interface RawLink {
  source: string;
  target: string;
  edge_type: string;
  model_systems?: string[];
  strength_tier?: string | null;
  support?: number;
  provenance?: string;
  primary_support?: number;
}

export interface GraphPayload extends PublicBoundedResponse {
  nodes: RawNode[];
  links: RawLink[];
  traversal: string;
  model_system_filter: string[];
  evidence_filter?: string[];
}

/*
* One row of /api/evidence. NOTE the response key is `edges` — not `evidence`, not `items`.
 *  Reading the wrong key yields a silently EMPTY drawer that looks like "no provenance"
 *  rather than a bug, so the shape is pinned here in one place.
*/
export interface EvidenceEdge {
  public_receipts?: PublicReceipt[];
  /*
   * Per-lane precision, joined server-side from `data/lane_precision.json`.
   *  NOT `lane_quality`. That is a per-relationship property the loader stamps and it covers only
   * the enzyme lane (16.7%), which made the drawer report UNMEASURED on lanes that have a published
   * number. `/api/evidence` now joins the table by `srcClass-EDGE_TYPE->dstClass`, the same key the
   * dashboard uses, so the two surfaces cannot disagree about one edge.
   * `null` means the lane genuinely has no audit — render it as such, and never substitute a
   * sibling lane's rate.

*/
  lane_precision?: {
    key: string;
    display: string;
    precision_pct: number;
    /*
* Absent on a census (the whole population was enumerated) and on some early entries.
*/
    ci95?: [number, number] | null;
    n: number;
    instrument?: string;
    measured?: string;
  } | null;

  edge_type: string;
  pmids: string[];
  sentences: string[];
  ev_pmids?: string[];
  ev_sentences?: string[];
  /*
* Index-aligned with `ev_sentences`, exactly as `ev_pmids` is. Entries may be null — most
   *  sentences state no condition, and that is not a defect. Render nothing when absent.
*/
  ev_conditions?: (string | null)[];
  ev_condition_kinds?: (string | null)[];
  /*
* Per-sentence provenance verdict, index-aligned with `ev_sentences`.
   *  CONFIRMED = verbatim substring of the cited paper's local full text ·
   *  UNVERIFIABLE = no local full text (FAIL-OPEN, never forgery) ·
   *  NOT_FOUND = full text present, sentence absent.
*/
  ev_prov_verdicts?: (string | null)[];
  model_systems?: string[] | null;
  strength_tier?: string | null;
  study_quality_tier?: string | null;

  /*
 ── DEPTH SERVED 2026-08-12. All of the below were populated on 100% of served
   * relationships and reaching the reader on none of them.
*/

  /*
* SHA-1 of each sentence, index-aligned with `ev_sentences` — `neo4j_load_spine.py:456`
   *  computes it at load so `ev_sentence_sha1s[i]` re-verifies `ev_sentences[i]`.
   *   This is the receipt in its checkable form: without it a reader can read the sentence
   *  but cannot tell it is the one the pipeline hashed.
*/
  ev_sentence_sha1s?: (string | null)[];
  /*
* What the reaction acted ON, index-aligned. Sparse (~5%) — it carries the detail
   *  CONVERTS/CATALYZES otherwise drop (primary → secondary bile acid).
*/
  ev_substrates?: (string | null)[];

  /*
* Build provenance: WHICH vocabulary / gate stack / run produced this edge. Arrays because
   *  an aggregated edge can span runs.
*/
  vocab_versions?: string[];
  ev_vocab_versions?: string[];
  gate_stack_versions?: string[];
  run_manifest_ids?: string[];

  /*
* PRIMARY = the citing paper asserts this directly · CITED_PROXY = it relays another
   *  paper's finding.  An EXACT duplicate of `provenance` and of `citation_context`; they are
   *  ONE fact. Render exactly one of them.
*/
  provenance_tier?: string | null;
  citation_context?: (string | null)[];
  /*
*  The SAME row set as `strength_tier === "hypothesis"` (measured). Do NOT render it as a
   *  second chip beside the tier — that shows one fact as two independent axes.
*/
  hedged?: boolean | null;

  corroboration_tier?: string | null;
  prov_confirmed?: number | null;
  prov_total?: number | null;
  support?: number | null;
  primary_support?: number | null;

  /*
* Measured precision for this KIND of edge. Present on only ~17% of relationships, so a
   *  null is UNMEASURED — never a good score. `data/lane_precision.json` is the authority and
   *  its rule is "never infer a rate from a sibling lane".
*/
  lane_quality?: string | null;
  lane_mis_binding_pct?: number | null;
}

export interface EvidencePayload { src: string; dst: string; edges: EvidenceEdge[];
  /*
* Public audience only: the identity-free map carries no CURIE, so the evidence route supplies them.
*/
  src_grounding?: string | null; dst_grounding?: string | null }

/*
* FULL-GRAPH payload — every spine node and every edge, no traversal and no limit.
 *  Unlike /api/graph, nodes carry `node_class` from the Neo4j LABEL rather than leaving the
 *  client to infer it from the CURIE prefix, and `degree` is computed server-side (the client
 *  would otherwise recount 25,751 links to size the hubs).
*/
export interface FullNode { id: string; name?: string; grounding?: string; node_class: string; degree: number;
  /*
* Precomputed declared sector. Only the public map carries it, because its nodes carry no name
   *  for `getSectorForNode` to match; `null` is the same "no declared sector" result.
*/
  sector?: string | null }
export interface FullLink extends RawLink {
  tier: "mechanistic" | "association";
  lane: string;
  /*
* The source sentence stated this claim tentatively. Measured 100% populated; true on 2,450
   *  links (3.6%) — the SAME row set as `strength_tier === "hypothesis"`, so the two carry one
   *  fact between them. Do not present them as independent axes.
*/
  hedged?: boolean;
  /*
* Measured 100% populated and an EXACT duplicate of `provenance` (PRIMARY 57,043 /
   *  CITED_PROXY 10,719). Typed so it is not mistaken for a third signal.
*/
  provenance_tier?: string;
}
export interface FullPayload {
  nodes: FullNode[];
  links: FullLink[];
  meta: {
    nodes: number; links: number; mechanistic: number; association: number;
    papers_excluded: boolean; note: string;
    total_nodes?: number; total_links?: number; truncated?: boolean;
    bounds?: { nodes: number; links: number } | { min_support: number; per_node: number; cap: number };
  };
}

/*
 * EGO NETWORK. Identical node/link shape to `FullPayload` — deliberately, so `FullGraph` renders
 * it with no branch — plus the bounds the server applied.
 *  `truncated` AND `unresolved` are not optional decoration. A capped ego network looks exactly
 * like a complete one on screen, and a seed the graph could not resolve looks exactly like a seed
 * with no neighbours. Both must reach the user or the view lies by omission.

*/
export interface EgoPayload {
  nodes: FullNode[];
  links: FullLink[];
  meta: Omit<FullPayload["meta"], "bounds"> & {
    seeds: string[];
    unresolved: string[];
    depth: number;
    truncated: boolean;
    bounds: { min_support: number; per_node: number; cap: number };
  };
}

/*
 ── ASK: the preset questions ──────────────────────────────────────────────────────────────
 * Each hop carries its own PMID + VERBATIM sentence, rendered inline rather than behind a
 * second click. `Hop.sentence` is the protected novelty — it is the source span, never a
 * paraphrase, and the UI must never truncate it silently.
*/
export interface Hop {
  public_receipt?: PublicReceipt;
  n_pmids_scope?: "complete" | "retained";
  edge_type: string;
  support: number;
  strength_tier?: string | null;
  pmid?: string | null;
  sentence?: string | null;
  n_pmids: number;
  /*
* Distinct VERBATIM condition spans on this edge's evidence — each a literal substring of the
   *  sentence it came from. Empty on a graph built before the loader carried `condition`.
*/
  conditions?: string[];
}
export interface AskOptions {
  nl_available?: boolean;
  nl_disabled_reason?: string;
  receptors: { name: string; grounding?: string; microbes: number; metabolites: number }[];
  conflict_outcomes: { name: string; conflicting: number }[];
  path_pairs: { microbe: string; outcome: string; bridges: number }[];
  /*
* Absent on a backend predating the 2026-08-07 Enzyme-lane restore — the UI must tolerate that
   *  rather than render an empty picker.
*/
  enzyme_microbes?: { name: string; grounding?: string; enzymes: number; metabolites: number }[];
  /*
   * Does the DEPLOYMENT carry its own model key? `false` means free-text asking needs the
   * visitor's own AI Studio key; everything else on this payload keeps working either way.
   *  `undefined` on a backend predating BYOK. Treat that as `true` (the old behaviour: the server
   * always had a key) — assuming `false` would prompt every user of an older deployment for a key
   * they do not need.

*/
  server_key_present?: boolean;
}

export interface EnzymeItem {
  enzyme: string; enzyme_id?: string; encodes: Hop;
  metabolites: { metabolite: string; grounding?: string; edge_type: string; support: number }[];
  n_metabolites: number; lane_quality?: string | null;
}
export interface PublicBoundedResponse {
  public_bounds?: { max_items: number; returned_items: number; available_items: number;
    truncated: boolean; note: string };
}
export interface EnzymePayload extends PublicBoundedResponse {
  question: "enzyme"; microbe: string; n: number; n_catalysing: number;
  items: EnzymeItem[]; quality_note: string;
}
export interface BinderGroup {
  metabolite: string; metabolite_id?: string;
  receptor: string; receptor_id?: string;
  binds: Hop; n_microbes: number;
  microbes: { name: string; grounding?: string; produces: Hop }[];
}
export interface BindersPayload extends PublicBoundedResponse {
  question: "binders"; receptor: string;
  n_microbes: number; n_metabolites: number; groups: BinderGroup[];
}
export interface Bridge {
  metabolite: string; metabolite_id?: string;
  hop1: Hop; outcome_edges: Hop[]; contradicted: boolean;
  receptors: { receptor: string; grounding?: string; edge_type: string; support: number }[];
}
export interface PathPayload extends PublicBoundedResponse {
  question: "path"; microbe: string; outcome: string;
  n_bridges: number; bridges: Bridge[]; note: string;
}
export interface ConflictItem {
  entity: string; entity_id?: string; entity_class: string;
  positive: Hop; negative: Hop;
  /*
* CONDITIONAL = both sides state conditions and they are disjoint · UNRESOLVED = they overlap ·
   *  UNCLASSIFIABLE = at least one side states none (missing evidence, NOT a finding).
*/
  classification?: "CONDITIONAL" | "UNRESOLVED" | "UNCLASSIFIABLE";
}
export interface ConflictsPayload extends PublicBoundedResponse {
  question: "conflicts"; outcome: string; n: number; items: ConflictItem[];
  /*
* FALSE on this graph build — `condition` reaches 0 of 25,751 served relationships. The UI
   *  must therefore NOT claim the CONDITIONAL/UNRESOLVED classification.
*/
  condition_available: boolean;
  classification_counts?: Record<string, number>;
  note: string;
}

export interface ProducesItem {
  metabolite: string; metabolite_id?: string; produces: Hop; n_receptors: number;
  receptors: { receptor: string; grounding?: string; edge_type: string; support: number }[];
}
export interface ProducesPayload extends PublicBoundedResponse {
  question: "produces"; microbe: string; n: number; n_reaching_receptor: number;
  items: ProducesItem[];
}
export interface ConflictOutcomesPayload extends PublicBoundedResponse {
  question: "conflict_outcomes"; n: number;
  /*
   * `positive_support` / `negative_support` split `total_support` into its two sides so the BALANCE
   * of a disagreement is drawable, not only its volume. Optional on the type because a NEW BUNDLE
   * Can meet an old backend — the server serves `dist/` from disk, so a rebuilt frontend is live
   * immediately while the Python only updates on restart. Readers must treat them as possibly
   * absent and fall back to the total rather than rendering two zero-width wings.

*/
  items: { outcome: string; outcome_id?: string; conflicting: number;
           total_support: number; with_conditions: number;
           positive_support?: number; negative_support?: number }[];
  condition_available: boolean; note: string;
}

/*
 * Where the corpus came from. `harvest` is a frozen $0 measurement (count-only esearch) produced by
 * `scripts/eda_axis_by_year.py`; `graph` is a live Cypher count of Paper nodes. Two instruments,
 * two populations — the UI renders them as a funnel so neither is quotable as the other.
 *  `per_axis` curves must never be stacked or summed. The eight harvest axes OVERLAP (a paper
 * matching N axes is counted in N curves), so a stack height would be a total that does not exist.
 * `meta.overlap_note` carries the same warning from the producing script.
 * `available: false` is a normal response, not an error — the artifact lives under `artifacts/`,
 * which the deployment sync excludes by default.

*/
export interface GraphPrecision {
  display: string; precision_pct: number; ci95: [number, number] | null; n: number;
  instrument: string; measured: string; source: string;
  note?: string; corroboration?: string; dominant_defect?: string;
}
export interface GraphProfilePayload {
  lanes: { lane: string; edges: number; precision: GraphPrecision | null }[];
  coverage: { edges_total: number; edges_with_precision: number; pct: number; _note: string };
  evidence_depth: { bucket: string; n: number }[];
  connectivity: { bucket: string; n: number }[];
  corpus: { papers: number; with_mesh: number; top_mesh: { term: string; n: number }[] };
  integrity: { self_pairs: number; multi_class: number; multi_class_unadjudicated?: number; above_genus: number; _note: string };
}

export interface LiteraturePayload {
  available: boolean;
  graph: { papers?: number; with_mesh?: number };
  error?: string;
  source?: string;
  domains?: number;
  harvested_total?: number;
  harvest?: {
    meta: {
      from_year: number; to_year: number; basis: string;
      overlap_note: string; recent_year_note: string; ondisk_note: string;
      axis_order_by_total: string[];
    };
    years: number[];
    per_axis: Record<string, number[]>;
    union: number[];
    ondisk_total: number[];
    ondisk_all_years?: Record<string, number>;
    axis_totals: Record<string, number>;
  };
}

/*
 ── AUTH ────────────────────────────────────────────────────────────────────────────────────
 * `configured:false` means no GOOGLE_CLIENT_ID is set on the server. That is the NORMAL local
 * state, not an error: nothing is gated, every endpoint stays open, and the control says so
 * plainly. Same fail-visible shape `ask_nl` already uses for a missing model key.
*/
/*
 *  SWITCH ON `provider`, NEVER ON `client_id` BEING NULL.
 * Inferring "no Google button" from a null client id is what makes the app lock itself out: the
 * server can be fully `configured` (so the whole-app middleware default-denies every `/api/` path)
 * while carrying no client id at all, which is exactly the Cloudflare Access case. `App.tsx`'s
 * sign-in gate requires a truthy `clientId`, so it would be skipped, the app would render, and
 * every request behind it would 401 — a working-looking UI with no data and no way in.
 * `"cloudflare"` means the user was already identified at the edge before any byte of this bundle
 * reached them, so there is NO in-app sign-in to render — only the identity, and a sign-out that is
 * a navigation to `logout_url` rather than an API call.

*/
export interface AuthConfig {
  audience?: "public";
  configured: boolean;
  provider: "google" | "cloudflare" | null;
  client_id: string | null;
  /*
* Cloudflare only — the edge logout path. Null under Google.
*/
  logout_url: string | null;
}
export interface AuthUser { email: string; name?: string; picture?: string }
export interface AuthMe { signed_in: boolean; user: AuthUser | null; configured: boolean; audience?: "public" }

async function get<T>(path: string, headers?: Record<string, string>): Promise<T> {
  const r = await fetch(path, { credentials: "same-origin", headers });
  if (!r.ok) {
    //   Carry the server's reason, not just its status. A 503 from the ask layer says WHY in its
    //  detail (missing key, BYOK required, bad credential), and that sentence is the entire useful
    //  content of the failure — collapsing it to "503 Service Unavailable" throws away the only
    //  thing that tells the user what to do next.
    let detail = "";
    try { detail = ((await r.json()) as { detail?: string })?.detail || ""; } catch { /* not json */ }
    throw new Error(detail || `${r.status} ${r.statusText} — ${path}`);
  }
  return (await r.json()) as T;
}

async function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw new Error(`${r.status} ${r.statusText} — ${path}`);
  return (await r.json()) as T;
}

export const api = {
  displayName: (id: string) => id,
  /*
* Ids are names on this audience, so view lookups are the identity. The public adapter maps
   *  names to its opaque map tokens here.
*/
  viewId: (nameOrId: string): string => nameOrId,
  knownName: (id: string): string | null => id,
  locate: async (_names: string[]): Promise<void> => {},
  publicMetadata: (): PublicMetadata | null => null,
  /*
* Centralize the existing entity-card request without changing its protected behavior.
*/
  entity: (name?: string, curie?: string | null): Promise<EntityCardPayload> => {
    const qs = curie ? `curie=${encodeURIComponent(curie)}` : `name=${encodeURIComponent(name || "")}`;
    return fetch(`/api/entity/card?${qs}`).then((response) => response.json());
  },
  health: () => get<{ ok: boolean }>("/api/health"),
  full: () => get<FullPayload>("/api/graph/full"),
  /*
* Ego network around `ids`, expanded `depth` hops. Same node/link shape as `full`, so the same
   *  renderer draws it — only `meta` is richer, and `meta.truncated` MUST be surfaced when true.
*/
  ego: (ids: string[], depth: number, minSupport: number, perNode = 60) =>
    get<EgoPayload>(
      `/api/graph/ego?ids=${encodeURIComponent(ids.join(","))}` +
      `&depth=${depth}&min_support=${minSupport}&per_node=${perNode}`),
  traversals: () => get<{ traversals: Traversal[] }>("/api/traversals"),
  modelSystems: () => get<{ model_systems: string[] }>("/api/model-systems"),
  stats: () => get<{ nodes: { label: string; n: number }[]; edges: { edge_type: string; n: number }[] }>(
    "/api/stats"),
  graph: (traversal: string, limit: number, modelSystems: string[] = []) =>
    get<GraphPayload>(
      `/api/graph?traversal=${encodeURIComponent(traversal)}` +
      `&model_systems=${encodeURIComponent(modelSystems.join(","))}` +
      `&limit=${limit}`),
  evidence: (src: string, dst: string, _allowMissingEvidence = false) =>
    get<EvidencePayload>(
      `/api/evidence?src=${encodeURIComponent(src)}&dst=${encodeURIComponent(dst)}`),

  search: (query: string) =>
    get<{ results: { name: string; label: string; id: string }[] }>(
      `/api/search?query=${encodeURIComponent(query)}`),
  /*
* CSV of the current view WITH evidence. Returns the URL — the browser does the download, so a
   *  large export never buffers through JS memory.
*/
  exportUrl: (tier: string, lane: string, ms: string, limit = 5000) =>
    `/api/export?tier=${encodeURIComponent(tier)}&lane=${encodeURIComponent(lane)}` +
    `&model_system=${encodeURIComponent(ms)}&limit=${limit}`,
  askOptions: () => get<AskOptions>("/api/ask/options"),
  askBinders: (receptor: string, limit = 24) =>
    get<BindersPayload>(`/api/ask/binders?receptor=${encodeURIComponent(receptor)}&limit=${limit}`),
  askPath: (microbe: string, outcome: string, limit = 12) =>
    get<PathPayload>(`/api/ask/path?microbe=${encodeURIComponent(microbe)}` +
                     `&outcome=${encodeURIComponent(outcome)}&limit=${limit}`),
  askProduces: (microbe: string, limit = 20) =>
    get<ProducesPayload>(`/api/ask/produces?microbe=${encodeURIComponent(microbe)}&limit=${limit}`),
  askEnzyme: (microbe: string, limit = 20) =>
    get<EnzymePayload>(`/api/ask/enzyme?microbe=${encodeURIComponent(microbe)}&limit=${limit}`),
  askConflictOutcomes: (limit = 25) =>
    get<ConflictOutcomesPayload>(`/api/ask/conflict-outcomes?limit=${limit}`),
  askConflicts: (outcome: string, limit = 12) =>
    get<ConflictsPayload>(`/api/ask/conflicts?outcome=${encodeURIComponent(outcome)}&limit=${limit}`),
  /*
* The harvested corpus and how much of it reached the graph. See `LiteraturePayload` — the two
   *  counts are different instruments and are rendered as a funnel, never as one number.
*/
  literature: () => get<LiteraturePayload>("/api/dashboard/literature"),
  graphProfile: () => get<GraphProfilePayload>("/api/dashboard/graph_profile"),
  /*
* Plain-language question. Returns the prose AND the rows it was written from — render
   *  citations from `rows`, never by parsing `answer`. 503 when GEMINI_API_KEY is unset; the
   *  preset questions above keep working without it.
*/
  /*
   *  The key goes in a header. Never put it in the query string.
   * This is a GET and uvicorn logs the full request line — this repo's own `uvicorn.log` contains
   * `"GET /api/ask/nl?q=…&limit=10 HTTP/1.1"` entries — so a key in the URL would be written to the
   * server log, to Cloudflare's request logs, and to the visitor's browser history. It is THEIR
   * credential; leaking it is worse than leaking ours. Headers appear in none of those.

*/
  /*
* Public visitor allowance; the protected site has no per-visitor quota.
*/
  quota: async (): Promise<PublicQuota | null> => null,

  askNl: (q: string, limit = 25, userKey = "") =>
    get<NlAnswer>(`/api/ask/nl?q=${encodeURIComponent(q)}&limit=${limit}`,
                  userKey ? { "X-Gemini-Key": userKey } : undefined),

  /*
   *  Normalised, because a new bundle can meet an old backend — observed 2026-08-17, not
   * hypothesised. The server serves `dist/` from disk per request, so `npm run build` makes a
   * frontend change live IMMEDIATELY while the Python only updates on restart. During that window
   * `/api/auth/config` still returns the pre-provider shape `{configured, client_id}`.
   * Left raw, `provider` would be `undefined`, `clientId` would resolve to null, and a CONFIGURED
   * Google deployment would skip its own sign-in gate and render an app in which every request
   * 401s — the exact lockout the provider field was introduced to prevent, arriving from the other
   * direction. Inferring `google` from a present client id closes it in one line.

*/
  authConfig: async (): Promise<AuthConfig> => {
    const c = await get<Partial<AuthConfig>>("/api/auth/config");
    return {
      configured: Boolean(c.configured),
      provider: c.provider ?? (c.client_id ? "google" : null),
      client_id: c.client_id ?? null,
      logout_url: c.logout_url ?? null,
    };
  },
  authMe: () => get<AuthMe>("/api/auth/me"),
  authSignIn: (credential: string) =>
    send<AuthMe>("/api/auth/session", "POST", { credential }),
  authSignOut: () => send<{ ok: boolean }>("/api/auth/session", "DELETE"),
};

/*
 * DE-DUPLICATE the link list.
 * The traversal endpoints return one row per PATH, so an edge repeats once for every chain it
 * participates in: Measured on this slice, `four_hop` returns 1,800 links that collapse to 55
 * distinct (source, edge_type, target) triples — a 32.7x inflation. Rendering the raw list draws
 * ~33 coincident lines per edge, which is both a hairball and a lie about edge count.
 * This is a FRONTEND adaptation on purpose: the backend is out of scope this turn. It is,
 * however, a genuine backend candidate later — de-duplicating server-side would cut payload
 * size ~30x for the same information.

*/
export { dedupeLinks } from "./api.shared";
