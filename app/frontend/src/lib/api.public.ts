/*
* Read-only adapter for the approved BiomeTrail graph. No protected runtime imports.
*/
import type { AuthConfig, AuthMe, EgoPayload, EntityCardPayload, EvidencePayload, FullLink, FullNode, FullPayload, PublicMetadata, PublicReceipt, AskOptions, BindersPayload, PathPayload, ConflictsPayload, ProducesPayload, EnzymePayload, ConflictOutcomesPayload, LiteraturePayload, GraphProfilePayload, GraphPayload, Traversal, NlAnswer, PublicQuota } from "./api";
import { clear as clearAskSession } from "./askSession";
import { publicApiUrl } from "./publicPaths";
export type * from "./api";
export { dedupeLinks } from "./api.shared";

const UNAVAILABLE = "Public access is unavailable. The graph and citations have been cleared.";
const DISABLED = "This capability is unavailable in the public explorer.";
const RESPONSE_BYTES = 1024 * 1024;
const listeners = new Set<(reason: string) => void>();
let generation = 0;
let active = false;
let controller = new AbortController();
let releaseDigest: string | null = null;
let metadata: PublicMetadata | null = null;
let metadataRequest: Promise<PublicMetadata> | null = null;
let fullRequest: Promise<FullPayload> | null = null;
/*
 * Opaque map tokens (`#<node_idx>`) and the names learned for them. The complete map arrives as an
 * identity-free binary buffer; an entity's name is known here only after a landmark list, search,
 * card or evidence response carried it. Cleared with the rest of the session on shutdown.

*/
const TOKEN = /^#(0|[1-9][0-9]{0,4})$/;
const tokenName = new Map<string, string>();
const nameToken = new Map<string, string>();
const tokenClass = new Map<string, string>();
function remember(idx: unknown, name: unknown) {
  if (!Number.isSafeInteger(idx) || typeof name !== "string" || !name) return;
  const token = `#${idx}`;
  tokenName.set(token, name); nameToken.set(name, token);
}

class MissingEvidence extends Error {}

function requireValue(condition: unknown): asserts condition { if (!condition) throw new Error(UNAVAILABLE); }
function object(value: unknown, required: readonly string[], optional: readonly string[] = []): asserts value is Record<string, unknown> {
  requireValue(value !== null && typeof value === "object" && !Array.isArray(value));
  const keys = Object.keys(value), allowed = new Set([...required, ...optional]);
  requireValue(required.every((key) => keys.includes(key)) && keys.every((key) => allowed.has(key)));
}
function text(value: unknown, max = 10000): asserts value is string { requireValue(typeof value === "string" && value.length <= max); }
function count(value: unknown): asserts value is number { requireValue(Number.isSafeInteger(value) && Number(value) >= 0); }
function strings(value: unknown) { requireValue(Array.isArray(value)); value.forEach((item) => text(item)); }
function assertCurrent(epoch: number) { if (!active || epoch !== generation) throw new Error(UNAVAILABLE); }
function stop(reason?: string) {
  const wasActive = active;
  active = false; generation += 1; controller.abort();
  metadata = null; metadataRequest = null; fullRequest = null; releaseDigest = null;
  tokenName.clear(); nameToken.clear(); tokenClass.clear();
  clearAskSession();
  if (reason && wasActive) for (const listener of listeners) listener(reason);
}
function fail(epoch: number, error: unknown): never {
  if (active && generation === epoch) stop(UNAVAILABLE);
  throw error instanceof Error ? error : new Error(UNAVAILABLE);
}

export const publicSession = {
  start(): number { stop(); controller = new AbortController(); active = true; return generation; },
  stop,
  subscribeUnavailable(listener: (reason: string) => void): () => void { listeners.add(listener); return () => { listeners.delete(listener); }; },
  async check(): Promise<boolean> {
    const epoch = generation;
    try { const health = await request("/healthz", epoch); object(health, ["enabled"]); requireValue(health.enabled === true); return true; }
    catch { if (active && generation === epoch) stop(UNAVAILABLE); return false; }
  },
};

/*
* Stream caps apply after browser gzip decoding, before a complete response is allocated.
*/
async function request(path: string, epoch: number, allowMissingEvidence = false): Promise<unknown> {
  const bytes = await requestBytes(path, epoch, "application/json", allowMissingEvidence);
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)) as unknown;
}
async function requestBytes(path: string, epoch: number, media: string, allowMissingEvidence = false): Promise<Uint8Array> {
  assertCurrent(epoch);
  const route = path.split("?")[0];
  const maxBytes = route === "/api/graph/full" ? 64 * 1024 * 1024 : route === "/api/graph" ? 2 * RESPONSE_BYTES : RESPONSE_BYTES;
  const local = new AbortController(), current = controller;
  const abort = () => local.abort();
  current.signal.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, route === "/api/graph/full" ? 45000 : 8000);
  try {
    const response = await fetch(publicApiUrl(path), { method: "GET", credentials: "omit", cache: "no-store", redirect: "error", headers: { Accept: media }, signal: local.signal });
    assertCurrent(epoch);
    // A guided source can be absent from a release. Only this API's explicit missing response
    // is recoverable. Shutdown, quota, malformed responses and release changes still clear data.
    const missing = allowMissingEvidence && route === "/api/evidence" && response.status === 404;
    requireValue((response.ok || missing) && response.headers.get("Content-Type")?.includes(media));
    if (!missing && path !== "/healthz") {
      const digest = response.headers.get("X-Public-Snapshot-SHA256");
      requireValue(digest !== null && /^[a-f0-9]{64}$/.test(digest));
      requireValue(releaseDigest === null || releaseDigest === digest); releaseDigest = digest;
    }
    const contentLength = response.headers.get("Content-Length");
    requireValue(contentLength === null || (Number.isFinite(Number(contentLength)) && Number(contentLength) <= maxBytes));
    const reader = response.body?.getReader(); requireValue(reader);
    const chunks: Uint8Array[] = []; let size = 0;
    try {
      while (true) {
        const next = await reader.read(); assertCurrent(epoch);
        if (next.done) break;
        size += next.value.byteLength;
        if (size > maxBytes) { await reader.cancel(); throw new Error(UNAVAILABLE); }
        chunks.push(next.value);
      }
    } finally { reader.releaseLock(); }
    const bytes = new Uint8Array(size); let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
    assertCurrent(epoch);
    if (missing) {
      const payload: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
      object(payload, ["error"]);
      requireValue(payload.error === "not_found");
      const declared = response.headers.get("X-Public-Snapshot-SHA256");
      // The backend's error responses omit the release header. Confirm the current release and
      // enabled state with a fresh catalog read, which uses normal digest and response checks.
      validateMetadata(await request("/api/public/catalog", epoch));
      assertCurrent(epoch);
      requireValue(declared === null || declared === releaseDigest);
      throw new MissingEvidence("Relationship unavailable");
    }
    return bytes;
  } catch (error) {
    if (error instanceof MissingEvidence) throw error;
    return fail(epoch, error);
  }
  finally { clearTimeout(timer); current.signal.removeEventListener("abort", abort); }
}

/*
 * Custom questions spend the visitor's own key, and a refusal (bad key, provider quota, our quota,
 * an entity the graph lacks) is an ordinary answer for the panel to show. These two calls therefore
 * bypass `fail()`, which would tear down the whole public session, and never throw on a status.

*/
const ASK_TIMEOUT_MS = 60000;
const ASK_MESSAGES: Record<string, string> = {
  byok_required: "Paste a valid Google AI Studio key to ask a custom question.",
  query_quota_exceeded: "This address has used its question allowance for now; it resets within the hour or day shown below.",
  response_quota_exceeded: "This address has used its data allowance for now.",
  busy: "The question service is busy; try again in a few seconds.",
  question_in_progress: "Your previous question is still being answered; wait for it to finish.",
  too_many_failed_questions: "Too many questions from this address failed (invalid key or provider refusal) in the last hour. Check the key, then try again later.",
  ask_unavailable: "The question service did not answer; try again shortly.",
  invalid_query_or_identity: "Ask a question of 3 to 1,000 characters.",
};
async function askFetch(path: string, headers: Record<string, string>): Promise<{ status: number; value: unknown }> {
  const local = new AbortController(), current = controller;
  const abort = () => local.abort();
  current.signal.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, ASK_TIMEOUT_MS);
  try {
    const response = await fetch(publicApiUrl(path), { method: "GET", credentials: "omit", cache: "no-store", redirect: "error",
                                         headers: { Accept: "application/json", ...headers }, signal: local.signal });
    const raw = new Uint8Array(await response.arrayBuffer());
    if (raw.byteLength > RESPONSE_BYTES) return { status: 0, value: null };
    return { status: response.status, value: JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw)) };
  } catch {
    return { status: 0, value: null };
  } finally { clearTimeout(timer); current.signal.removeEventListener("abort", abort); }
}
async function publicQuota(): Promise<PublicQuota | null> {
  const { status, value } = await askFetch("/api/quota", {});
  try {
    requireValue(status === 200);
    object(value, ["hour", "day", "ask_cost", "ask_available"]);
    for (const name of ["hour", "day"] as const) {
      object(value[name], ["limit", "remaining", "resets_at"]);
      for (const field of ["limit", "remaining", "resets_at"]) count((value[name] as Record<string, unknown>)[field]);
    }
    count(value.ask_cost); requireValue(typeof value.ask_available === "boolean");
    return value as unknown as PublicQuota;
  } catch { return null; }
}
async function publicAskNl(question: string, userKey: string): Promise<NlAnswer> {
  const q = question.trim();
  if (q.length < 3 || q.length > 1000) return { ok: false, reason: ASK_MESSAGES.invalid_query_or_identity };
  if (!/^[A-Za-z0-9_.-]{20,200}$/.test(userKey.trim())) return { ok: false, reason: ASK_MESSAGES.byok_required };
  const { status, value } = await askFetch(`/api/ask/nl?${new URLSearchParams({ q }).toString()}`, { "X-Gemini-Key": userKey.trim() });
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const body = value as Record<string, unknown>;
    if (typeof body.ok === "boolean") {
      if (body.answer != null) text(body.answer, 200000);
      if (body.rows != null) boundedRows(body.rows, 200);
      return body as unknown as NlAnswer;
    }
    if (typeof body.error === "string") return { ok: false, reason: ASK_MESSAGES[body.error] ?? "The question could not be answered." };
  }
  return { ok: false, reason: status === 429 ? ASK_MESSAGES.query_quota_exceeded : ASK_MESSAGES.ask_unavailable };
}

function queryPath(path: string, params: Record<string, string | number>): string {
  for (const value of Object.values(params)) if (typeof value === "string"
    && (!value.length || value.length > 512 || /[\u0000-\u001f\u007f]/.test(value))) throw new Error(DISABLED);
  const query = new URLSearchParams(Object.entries(params).map(([key, value]) => [key, String(value)])).toString();
  if (query.length > 2048 || path.length + query.length + 1 > 4096) throw new Error(DISABLED);
  return `${path}?${query}`;
}

function validateMetadata(value: unknown): PublicMetadata {
  object(value, ["version", "attribution", "counts", "permissions"]); text(value.version, 256); text(value.attribution, 2048);
  object(value.counts, ["nodes", "links"]); count(value.counts.nodes); count(value.counts.links);
  object(value.permissions, ["permitted_quotes", "citation_only", "relabelled_nodes", "excluded_nodes", "notice"]);
  for (const key of ["permitted_quotes", "citation_only", "relabelled_nodes", "excluded_nodes"]) count(value.permissions[key]);
  text(value.permissions.notice);
  return value as unknown as PublicMetadata;
}
async function loadMetadata(): Promise<PublicMetadata> {
  const epoch = generation; assertCurrent(epoch);
  if (!metadataRequest) metadataRequest = (async () => {
    try { const value = validateMetadata(await request("/api/public/catalog", epoch)); assertCurrent(epoch); metadata = value; return value; }
    catch (error) { return fail(epoch, error); }
  })();
  return metadataRequest;
}

const NODE_FIELDS = ["name", "grounding", "primary_class", "also_valid_classes"];
const LINK_FIELDS = ["model_systems", "strength_tier", "support", "provenance", "primary_support", "hedged", "provenance_tier"];
function validateGraph(value: unknown, ego = false): FullPayload | EgoPayload {
  object(value, ["nodes", "links", "meta"]); requireValue(Array.isArray(value.nodes) && Array.isArray(value.links));
  requireValue(value.nodes.length <= (ego ? 3000 : 25000) && value.links.length <= (ego ? 1500 : 250000));
  const ids = new Set<string>();
  for (const node of value.nodes) {
    object(node, ["id", "node_class", "degree"], NODE_FIELDS); text(node.id, 512); text(node.node_class, 80); count(node.degree);
    requireValue(node.id.length > 0 && !ids.has(node.id)); ids.add(node.id);
    for (const key of ["name", "grounding", "primary_class"]) if (node[key] != null) text(node[key], 512);
    if (node.also_valid_classes != null) strings(node.also_valid_classes);
  }
  for (const link of value.links) {
    object(link, ["source", "target", "edge_type", "tier", "lane"], LINK_FIELDS);
    text(link.source, 512); text(link.target, 512); text(link.edge_type, 100); text(link.lane, 200);
    requireValue(ids.has(link.source) && ids.has(link.target) && (link.tier === "mechanistic" || link.tier === "association"));
    for (const key of ["support", "primary_support"]) if (link[key] != null) count(link[key]);
    if (link.model_systems != null) strings(link.model_systems);
    for (const key of ["strength_tier", "provenance", "provenance_tier"]) if (link[key] != null) text(link[key], 100);
    if (link.hedged != null) requireValue(typeof link.hedged === "boolean");
  }
  object(value.meta, ["nodes", "links", "mechanistic", "association", "papers_excluded", "note"], ego ? ["seeds", "unresolved", "depth", "truncated", "bounds"] : ["total_nodes", "total_links", "truncated", "bounds"]);
  for (const key of ["nodes", "links", "mechanistic", "association"]) count(value.meta[key]);
  requireValue(value.meta.nodes === value.nodes.length && value.meta.links === value.links.length && Number(value.meta.mechanistic) + Number(value.meta.association) === value.links.length);
  requireValue(typeof value.meta.papers_excluded === "boolean"); text(value.meta.note);
  if (ego) {
    strings(value.meta.seeds); strings(value.meta.unresolved);
    requireValue((value.meta.depth === 1 || value.meta.depth === 2) && typeof value.meta.truncated === "boolean");
    object(value.meta.bounds, ["min_support", "per_node", "cap"]);
    requireValue(Number(value.meta.bounds.cap) <= 1500 && Number(value.meta.bounds.per_node) <= 100);
    requireValue(value.links.length <= Number(value.meta.bounds.cap));
  } else {
    count(value.meta.total_nodes); count(value.meta.total_links);
    requireValue(Number(value.meta.total_nodes) === value.nodes.length && Number(value.meta.total_links) === value.links.length && typeof value.meta.truncated === "boolean");
    requireValue(value.meta.truncated === false);
  }
  return value as unknown as FullPayload | EgoPayload;
}

/*
 * Decode the `BTRL` v1 geometry buffer (layout: `scripts/public_display.py`) into the shared
 * `FullPayload` shape. Node ids are opaque `#idx` tokens; classes, sectors and edge fields arrive as
 * codes into the buffer's schema vocabulary. Entity names are not in the buffer and are attached
 * only for the published landmarks; everything else is rehydrated one entity at a time.

*/
function decodeGeometry(bytes: Uint8Array, counts: { nodes: number; links: number }, landmarks: Map<number, string>): FullPayload {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  requireValue(bytes.byteLength >= 32 && String.fromCharCode(...bytes.subarray(0, 4)) === "BTRL");
  requireValue(view.getUint16(4, true) === 1 && view.getUint16(6, true) === 32);
  const n = view.getUint32(8, true), e = view.getUint32(12, true);
  requireValue(view.getUint16(16, true) === 8 && view.getUint16(18, true) === 20);
  for (let at = 24; at < 32; at++) requireValue(bytes[at] === 0);
  requireValue(n === counts.nodes && e === counts.links && n <= 25000 && e <= 250000);
  const vocabStart = 32 + n * 8 + e * 20, vocabBytes = view.getUint32(20, true);
  requireValue(bytes.byteLength === vocabStart + vocabBytes && vocabBytes <= 65536);
  const vocab = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(vocabStart))) as unknown;
  object(vocab, ["classes", "edge_types", "lanes", "strength_tiers", "model_systems", "provenance", "provenance_tiers", "sectors", "mechanistic"]);
  for (const [key, max] of [["classes", 8], ["edge_types", 254], ["lanes", 254], ["strength_tiers", 254], ["model_systems", 16], ["provenance", 3], ["provenance_tiers", 3]] as const) {
    requireValue(Array.isArray(vocab[key]) && (vocab[key] as unknown[]).length <= max); strings(vocab[key]);
  }
  requireValue(vocab.sectors !== null && typeof vocab.sectors === "object" && !Array.isArray(vocab.sectors));
  for (const names of Object.values(vocab.sectors as Record<string, unknown>)) { requireValue(Array.isArray(names) && names.length < 255); strings(names); }
  count(vocab.mechanistic);
  const classes = vocab.classes as string[], sectors = vocab.sectors as Record<string, string[]>;
  const edgeTypes = vocab.edge_types as string[], lanes = vocab.lanes as string[], strength = vocab.strength_tiers as string[];
  const tags = vocab.model_systems as string[], provenance = [null, ...vocab.provenance as string[]];
  const provenanceTier = [null, ...vocab.provenance_tiers as string[]];
  const nodes: FullNode[] = new Array(n);
  for (let i = 0; i < n; i++) {
    const at = 32 + i * 8, cls = classes[bytes[at]], primary = bytes[at + 1], also = bytes[at + 2], sector = bytes[at + 3];
    requireValue(cls !== undefined && (primary === 255 || primary < classes.length) && (sector === 255 || sector < (sectors[cls] ?? []).length));
    requireValue(also < (1 << classes.length) && view.getUint32(at + 4, true) === 0);
    const token = `#${i}`, name = landmarks.get(i);
    tokenClass.set(token, cls);
    nodes[i] = { id: token, node_class: cls, degree: 0, ...(name ? { name } : {}),
      primary_class: primary === 255 ? null : classes[primary],
      also_valid_classes: classes.filter((_, bit) => also & (1 << bit)),
      sector: sector === 255 ? null : sectors[cls][sector] } as FullNode;
  }
  const links: FullLink[] = new Array(e);
  let mechanistic = 0;
  for (let i = 0; i < e; i++) {
    const at = 32 + n * 8 + i * 20;
    const source = view.getUint32(at, true), target = view.getUint32(at + 4, true);
    const type = edgeTypes[bytes[at + 8]], lane = lanes[bytes[at + 9]], tierCode = bytes[at + 10], flags = bytes[at + 11];
    const support = view.getUint16(at + 12, true), primarySupport = view.getUint16(at + 14, true), mask = view.getUint16(at + 16, true);
    requireValue(source < n && target < n && type !== undefined && lane !== undefined && support > 0);
    requireValue((tierCode === 255 || tierCode < strength.length) && (flags >> 2 & 3) < provenance.length && (flags >> 4 & 3) < provenanceTier.length && flags < 64);
    requireValue(mask < (1 << tags.length) && view.getUint16(at + 18, true) === 0);
    const mech = (flags & 1) === 1; mechanistic += Number(mech);
    nodes[source].degree++; nodes[target].degree++;
    links[i] = { source: `#${source}`, target: `#${target}`, edge_type: type, tier: mech ? "mechanistic" : "association", lane,
      model_systems: tags.filter((_, bit) => mask & (1 << bit)), strength_tier: tierCode === 255 ? null : strength[tierCode],
      support, primary_support: primarySupport === 65535 ? null : primarySupport, provenance: provenance[flags >> 2 & 3],
      hedged: (flags & 2) === 2, provenance_tier: provenanceTier[flags >> 4 & 3] } as FullLink;
  }
  requireValue(mechanistic === vocab.mechanistic);
  return { nodes, links, meta: { nodes: n, links: e, mechanistic, association: e - mechanistic, papers_excluded: true,
    total_nodes: n, total_links: e, truncated: false,
    note: "Complete public map. Entity names and identifiers load per entity on selection; source quotations are inspected separately under per-source permissions." } } as FullPayload;
}
function validateLandmarks(value: unknown, nodes: number): Map<number, string> {
  object(value, ["landmarks"]); requireValue(Array.isArray(value.landmarks) && value.landmarks.length <= 2000);
  const result = new Map<number, string>();
  for (const row of value.landmarks as unknown[]) {
    object(row, ["idx", "name"]); count(row.idx); text(row.name, 512);
    requireValue(Number(row.idx) < nodes && !result.has(Number(row.idx))); result.set(Number(row.idx), row.name as string);
  }
  return result;
}
async function lookupCards(names: string[]): Promise<void> {
  for (const name of names.filter((value) => !TOKEN.test(value) && !nameToken.has(value)).slice(0, 8)) await api.entity(name);
}

const EVIDENCE_FIELDS = ["ev_pmids", "ev_sentences", "ev_conditions", "ev_condition_kinds", "ev_prov_verdicts", "ev_sentence_sha1s", "ev_substrates", "model_systems", "strength_tier", "study_quality_tier", "vocab_versions", "ev_vocab_versions", "gate_stack_versions", "run_manifest_ids", "provenance_tier", "citation_context", "hedged", "corroboration_tier", "prov_confirmed", "prov_total", "support", "primary_support", "lane_quality", "lane_mis_binding_pct", "lane_precision", "public_receipts"];
function validateReceipt(value: unknown): PublicReceipt {
  object(value, ["pmid", "permission_status", "permission_reason", "license", "license_url", "source_url", "title", "authors", "year", "copyright", "change_note"]);
  for (const key of ["pmid", "permission_reason", "source_url"]) text(value[key]);
  for (const key of ["license", "license_url", "title", "copyright", "change_note"]) if (value[key] !== null) text(value[key]);
  requireValue(Array.isArray(value.authors) && value.authors.length <= 1024); value.authors.forEach(author => text(author, 16384)); if (value.year !== null) count(value.year);
  requireValue(value.permission_status === "permitted_quote" || value.permission_status === "citation_only");
  return value as unknown as PublicReceipt;
}
function validateEvidence(value: unknown, src: string, dst: string): EvidencePayload {
  object(value, ["src", "dst", "edges"], ["src_grounding", "dst_grounding"]); requireValue(value.src === src && value.dst === dst && Array.isArray(value.edges));
  optionalText(value.src_grounding); optionalText(value.dst_grounding);
  for (const edge of value.edges) {
    object(edge, ["edge_type", "pmids", "sentences"], EVIDENCE_FIELDS); text(edge.edge_type, 100); strings(edge.pmids); strings(edge.sentences);
    const sentences = edge.ev_sentences ?? edge.sentences, pmids = edge.ev_pmids ?? edge.pmids;
    strings(sentences); strings(pmids);
    requireValue(Array.isArray(edge.public_receipts) && Array.isArray(sentences) && Array.isArray(pmids));
    requireValue(edge.public_receipts.length === sentences.length && pmids.length === sentences.length);
    for (let index = 0; index < edge.public_receipts.length; index++) {
      const receipt = validateReceipt(edge.public_receipts[index]); requireValue(receipt.pmid === pmids[index]);
      if (receipt.permission_status === "citation_only") {
        requireValue(!sentences[index]);
        for (const field of ["ev_conditions", "ev_substrates"]) {
          const spans = edge[field]; requireValue(spans == null || (Array.isArray(spans) && !spans[index]));
        }
      } else requireValue(typeof sentences[index] === "string" && sentences[index].length > 0);
    }
    const permitted = new Set(sentences.filter((sentence) => !!sentence));
    requireValue((edge.sentences as string[]).every((sentence) => !sentence || permitted.has(sentence)));
  }
  return value as unknown as EvidencePayload;
}
function boundedRows(value: unknown, maximum: number): Record<string, unknown>[] {
  requireValue(Array.isArray(value) && value.length <= maximum);
  return value as Record<string, unknown>[];
}
function optionalText(value: unknown) { if (value != null) text(value, 16384); }
function validateHop(value: unknown) {
  object(value, ["edge_type", "support", "n_pmids"], ["strength_tier", "pmid", "sentence", "conditions", "public_receipt", "n_pmids_scope"]);
  text(value.edge_type, 100); count(value.support); count(value.n_pmids);
  optionalText(value.strength_tier); optionalText(value.pmid); optionalText(value.sentence);
  if (value.n_pmids_scope != null) requireValue(value.n_pmids_scope === "complete" || value.n_pmids_scope === "retained");
  if (value.conditions != null) { requireValue(Array.isArray(value.conditions) && value.conditions.length <= 1); strings(value.conditions); }
  if (value.public_receipt != null) {
    const receipt = validateReceipt(value.public_receipt); requireValue(receipt.pmid === value.pmid);
    requireValue(receipt.permission_status === "permitted_quote" ? !!value.sentence : !value.sentence);
  } else requireValue(!value.sentence);
  if (Array.isArray(value.conditions)) for (const condition of value.conditions) requireValue(typeof value.sentence === "string" && value.sentence.includes(String(condition)));
}
function validateOptions(value: unknown): AskOptions {
  object(value, ["receptors", "conflict_outcomes", "path_pairs", "enzyme_microbes", "server_key_present", "nl_available", "nl_disabled_reason"]);
  requireValue(value.server_key_present === false && typeof value.nl_available === "boolean"); text(value.nl_disabled_reason);
  for (const row of boundedRows(value.receptors, 40)) { object(row, ["name", "microbes", "metabolites"], ["grounding"]); text(row.name, 512); optionalText(row.grounding); count(row.microbes); count(row.metabolites); }
  for (const row of boundedRows(value.conflict_outcomes, 40)) { object(row, ["name", "conflicting"]); text(row.name, 512); count(row.conflicting); }
  for (const row of boundedRows(value.path_pairs, 60)) { object(row, ["microbe", "outcome", "bridges"]); text(row.microbe, 512); text(row.outcome, 512); count(row.bridges); }
  for (const row of boundedRows(value.enzyme_microbes, 40)) { object(row, ["name", "enzymes", "metabolites"], ["grounding"]); text(row.name, 512); optionalText(row.grounding); count(row.enzymes); count(row.metabolites); }
  return value as unknown as AskOptions;
}
function validatePreset(value: unknown, kind: string): unknown {
  const shapes: Record<string, string[]> = {
    binders: ["receptor", "n_microbes", "n_metabolites", "groups"],
    path: ["microbe", "outcome", "n_bridges", "bridges", "note"],
    conflicts: ["outcome", "n", "items", "condition_available", "note"],
    produces: ["microbe", "n", "n_reaching_receptor", "items"],
    enzyme: ["microbe", "n", "n_catalysing", "items", "quality_note"],
    conflict_outcomes: ["n", "items", "condition_available", "note"],
  };
  object(value, ["question", "public_bounds", ...shapes[kind]], kind === "conflicts" ? ["classification_counts"] : []);
  requireValue(value.question === kind);
  object(value.public_bounds, ["max_items", "returned_items", "available_items", "truncated", "note"]);
  for (const key of ["max_items", "returned_items", "available_items"]) count(value.public_bounds[key]);
  requireValue(value.public_bounds.max_items === 20 && Number(value.public_bounds.returned_items) <= 20 && Number(value.public_bounds.available_items) >= Number(value.public_bounds.returned_items) && typeof value.public_bounds.truncated === "boolean");
  text(value.public_bounds.note);
  for (const key of ["microbe", "receptor", "outcome", "note", "quality_note"]) if (key in value) text(value[key]);
  for (const key of ["n", "n_microbes", "n_metabolites", "n_bridges", "n_reaching_receptor", "n_catalysing"]) if (key in value) count(value[key]);
  if ("condition_available" in value) requireValue(typeof value.condition_available === "boolean");
  function neighbours(items: unknown, name: string) {
    for (const row of boundedRows(items, 8)) { object(row, [name, "edge_type", "support"], ["grounding"]); text(row[name], 512); text(row.edge_type, 100); count(row.support); optionalText(row.grounding); }
  }
  if (kind === "binders") {
    let producers = 0;
    for (const row of boundedRows(value.groups, 20)) {
      object(row, ["metabolite", "receptor", "binds", "n_microbes", "microbes"], ["metabolite_id", "receptor_id"]);
      text(row.metabolite, 512); text(row.receptor, 512); optionalText(row.metabolite_id); optionalText(row.receptor_id); count(row.n_microbes); validateHop(row.binds);
      for (const microbe of boundedRows(row.microbes, 20)) { object(microbe, ["name", "produces"], ["grounding"]); text(microbe.name, 512); optionalText(microbe.grounding); validateHop(microbe.produces); producers++; }
    }
    requireValue(producers <= 20);
  } else if (kind === "path") {
    for (const row of boundedRows(value.bridges, 20)) {
      object(row, ["metabolite", "hop1", "outcome_edges", "contradicted", "receptors"], ["metabolite_id"]);
      text(row.metabolite, 512); optionalText(row.metabolite_id); validateHop(row.hop1); requireValue(typeof row.contradicted === "boolean");
      for (const hop of boundedRows(row.outcome_edges, 8)) validateHop(hop);
      neighbours(row.receptors, "receptor");
    }
  } else if (kind === "produces" || kind === "enzyme") {
    for (const row of boundedRows(value.items, 20)) {
      if (kind === "produces") { object(row, ["metabolite", "produces", "n_receptors", "receptors"], ["metabolite_id"]); text(row.metabolite, 512); optionalText(row.metabolite_id); validateHop(row.produces); count(row.n_receptors); neighbours(row.receptors, "receptor"); }
      else { object(row, ["enzyme", "encodes", "metabolites", "n_metabolites"], ["enzyme_id", "lane_quality"]); text(row.enzyme, 512); optionalText(row.enzyme_id); optionalText(row.lane_quality); validateHop(row.encodes); count(row.n_metabolites); neighbours(row.metabolites, "metabolite"); }
    }
  } else if (kind === "conflicts") {
    for (const row of boundedRows(value.items, 20)) {
      object(row, ["entity", "entity_class", "positive", "negative"], ["entity_id", "classification"]);
      text(row.entity, 512); text(row.entity_class, 80); optionalText(row.entity_id); validateHop(row.positive); validateHop(row.negative);
      if (row.classification != null) requireValue(["CONDITIONAL", "UNRESOLVED", "UNCLASSIFIABLE"].includes(String(row.classification)));
    }
    if (value.classification_counts != null) { object(value.classification_counts, [], ["CONDITIONAL", "UNRESOLVED", "UNCLASSIFIABLE"]); Object.values(value.classification_counts).forEach(count); }
  } else {
    for (const row of boundedRows(value.items, 20)) {
      object(row, ["outcome", "conflicting", "total_support", "with_conditions"], ["outcome_id", "positive_support", "negative_support"]);
      text(row.outcome, 512); optionalText(row.outcome_id);
      for (const key of ["conflicting", "total_support", "with_conditions", "positive_support", "negative_support"]) if (key in row) count(row[key]);
    }
  }
  return value;
}
function validateLiterature(value: unknown): LiteraturePayload {
  object(value, ["available", "graph"], ["harvest", "harvested_total", "domains", "source", "error"]);
  requireValue(typeof value.available === "boolean"); object(value.graph, [], ["papers", "with_mesh"]); Object.values(value.graph).forEach(count);
  for (const key of ["domains", "harvested_total"]) if (key in value) count(value[key]);
  optionalText(value.source); optionalText(value.error);
  if (value.harvest != null) {
    object(value.harvest, ["meta", "years", "per_axis", "union", "ondisk_total", "axis_totals"], ["ondisk_all_years"]);
    const h = value.harvest;
    object(h.meta, ["from_year", "to_year", "basis", "overlap_note", "recent_year_note", "ondisk_note", "axis_order_by_total"]);
    count(h.meta.from_year); count(h.meta.to_year); strings(h.meta.axis_order_by_total);
    requireValue(Array.isArray(h.meta.axis_order_by_total) && h.meta.axis_order_by_total.length <= 12);
    for (const key of ["basis", "overlap_note", "recent_year_note", "ondisk_note"]) text(h.meta[key]);
    for (const key of ["years", "union", "ondisk_total"]) { requireValue(Array.isArray(h[key]) && h[key].length <= 200); (h[key] as unknown[]).forEach(count); }
    requireValue(typeof h.per_axis === "object" && h.per_axis !== null && !Array.isArray(h.per_axis));
    object(h.per_axis, h.meta.axis_order_by_total as string[]); object(h.axis_totals, h.meta.axis_order_by_total as string[]); Object.values(h.axis_totals).forEach(count);
    for (const series of Object.values(h.per_axis)) { requireValue(Array.isArray(series) && series.length === (h.years as unknown[]).length); series.forEach(count); }
    if (h.ondisk_all_years != null) { requireValue(typeof h.ondisk_all_years === "object" && !Array.isArray(h.ondisk_all_years)); for (const [year, n] of Object.entries(h.ondisk_all_years as Record<string, unknown>)) { requireValue(/^\d{4}$/.test(year)); count(n); } }
  }
  return value as unknown as LiteraturePayload;
}
const NAMED_CHAINS = new Set(["scfa_chain", "four_hop", "densest_hub", "hub_chain", "microbe_outcome", "outcome_evidence", "enzyme_conversion"]);
function validateTraversals(value: unknown): { traversals: Traversal[] } {
  object(value, ["traversals"]);
  const ids = new Set<string>();
  for (const row of boundedRows(value.traversals, 7)) {
    object(row, ["id", "name", "desc"], ["empty_reason", "bound_note", "quality_note"]);
    text(row.id, 64); requireValue(NAMED_CHAINS.has(row.id) && !ids.has(row.id)); ids.add(row.id);
    for (const key of ["name", "desc", "empty_reason", "bound_note", "quality_note"]) if (key in row) text(row[key]);
  }
  requireValue(ids.size === NAMED_CHAINS.size);
  return value as unknown as { traversals: Traversal[] };
}
function validateNamedGraph(value: unknown, traversal: string): GraphPayload {
  object(value, ["nodes", "links", "traversal", "model_system_filter"], ["evidence_filter", "public_bounds"]);
  requireValue(value.traversal === traversal && Array.isArray(value.nodes) && Array.isArray(value.links));
  strings(value.model_system_filter); if (value.evidence_filter != null) strings(value.evidence_filter);
  const mechanistic = value.links.filter(link => link.tier === "mechanistic").length;
  validateGraph({ nodes: value.nodes, links: value.links, meta: {
    nodes: value.nodes.length, links: value.links.length, mechanistic,
    association: value.links.length - mechanistic, papers_excluded: true,
    note: "Fixed named-chain display response", total_nodes: value.nodes.length,
    total_links: value.links.length, truncated: false,
  } });
  if (value.public_bounds != null) {
    object(value.public_bounds, ["max_items", "returned_items", "available_items", "truncated", "note"]);
    for (const key of ["max_items", "returned_items", "available_items"]) count(value.public_bounds[key]);
    requireValue(typeof value.public_bounds.truncated === "boolean"); text(value.public_bounds.note);
  }
  return value as unknown as GraphPayload;
}
function validateGraphProfile(value: unknown): GraphProfilePayload {
  object(value, ["lanes", "coverage", "evidence_depth", "connectivity", "corpus", "integrity"]);
  const percent = (p: unknown) => requireValue(typeof p === "number" && Number.isFinite(p) && p >= 0 && p <= 100);
  for (const row of boundedRows(value.lanes, 256)) {
    object(row, ["lane", "edges", "precision"]); text(row.lane, 256); count(row.edges);
    if (row.precision !== null) {
      const p = row.precision;
      object(p, ["display", "precision_pct", "ci95", "n", "instrument", "measured", "source"], ["note", "corroboration", "dominant_defect"]);
      percent(p.precision_pct); count(p.n);
      for (const key of ["display", "instrument", "measured", "source", "note", "corroboration", "dominant_defect"]) if (key in p) text(p[key]);
      if (p.ci95 !== null) { requireValue(Array.isArray(p.ci95) && p.ci95.length === 2); p.ci95.forEach(percent); requireValue(p.ci95[0] <= p.ci95[1]); }
    }
  }
  object(value.coverage, ["edges_total", "edges_with_precision", "pct", "_note"]);
  count(value.coverage.edges_total); count(value.coverage.edges_with_precision); percent(value.coverage.pct); text(value.coverage._note);
  requireValue(value.coverage.edges_with_precision <= value.coverage.edges_total);
  for (const key of ["evidence_depth", "connectivity"]) for (const row of boundedRows(value[key], 16)) { object(row, ["bucket", "n"]); text(row.bucket, 100); count(row.n); }
  object(value.corpus, ["papers", "with_mesh", "top_mesh"]); count(value.corpus.papers); count(value.corpus.with_mesh);
  for (const row of boundedRows(value.corpus.top_mesh, 15)) { object(row, ["term", "n"]); text(row.term, 512); count(row.n); }
  object(value.integrity, ["self_pairs", "multi_class", "above_genus", "_note"], ["multi_class_unadjudicated"]);
  for (const key of ["self_pairs", "multi_class", "above_genus", "multi_class_unadjudicated"]) if (key in value.integrity) count(value.integrity[key]);
  text(value.integrity._note);
  return value as unknown as GraphProfilePayload;
}
function limitRows(limit: number) { requireValue(Number.isInteger(limit) && limit >= 1); return Math.min(limit, 20); }
async function checked<T>(path: string, validate: (value: unknown) => T, allowMissingEvidence = false): Promise<T> {
  const epoch = generation;
  try { const result = validate(await request(path, epoch, allowMissingEvidence)); assertCurrent(epoch); return result; }
  catch (error) {
    if (error instanceof MissingEvidence) throw error;
    return fail(epoch, error);
  }
}
const disabled = async (): Promise<never> => { throw new Error(DISABLED); };

export const api = {
  displayName: (id: string) => TOKEN.test(id) ? tokenName.get(id) ?? `${tokenClass.get(id) ?? "Entity"} · click to identify` : id,
  publicMetadata: (): PublicMetadata | null => metadata,
  health: async () => ({ ok: await publicSession.check() }),
  full: async (): Promise<FullPayload> => {
    const epoch = generation; assertCurrent(epoch);
    if (!fullRequest) fullRequest = (async () => {
      try {
        //  The map URL names the release so the edge-cached copy can never outlive it.
        const catalog = await loadMetadata(); assertCurrent(epoch); requireValue(releaseDigest !== null);
        const [raw, marks] = await Promise.all([requestBytes(`/api/graph/full?release=${releaseDigest}`, epoch, "application/octet-stream"),
                                                         request("/api/graph/landmarks", epoch)]);
        assertCurrent(epoch);
        const landmarks = validateLandmarks(marks, catalog.counts.nodes);
        const graph = decodeGeometry(raw, catalog.counts, landmarks);
        for (const [idx, name] of landmarks) remember(idx, name);
        return graph;
      } catch (error) { return fail(epoch, error); }
    })();
    const graph = await fullRequest; assertCurrent(epoch);
    return { nodes: graph.nodes.map((node) => ({ ...node })), links: graph.links.map((link) => ({ ...link, ...(link.model_systems ? { model_systems: [...link.model_systems] } : {}) })), meta: { ...graph.meta } };
  },
  /*
* The id the complete map uses for a name, when this session has learned it; otherwise unchanged.
*/
  viewId: (nameOrId: string): string => TOKEN.test(nameOrId) ? nameOrId : nameToken.get(nameOrId) ?? nameOrId,
  knownName: (id: string): string | null => TOKEN.test(id) ? tokenName.get(id) ?? null : id,
  /*
* Learn map tokens for up to eight names through the budgeted entity-card route.
*/
  locate: async (names: string[]): Promise<void> => { await lookupCards(names); },
  ego: async (ids: string[], depth: number, minSupport: number, perNode = 60): Promise<EgoPayload> => {
    if (ids.length < 1 || ids.length > 8 || (depth !== 1 && depth !== 2) || !Number.isInteger(minSupport) || minSupport < 1 || minSupport > 100000 || !Number.isInteger(perNode) || perNode < 1 || perNode > 100) throw new Error(DISABLED);
    const names = ids.map((id) => TOKEN.test(id) ? tokenName.get(id) : id);
    if (names.some((name) => !name)) throw new Error(DISABLED);
    ids = names as string[];
    return checked(queryPath("/api/graph/ego", { ids_json: JSON.stringify(ids), depth, min_support: minSupport, per_node: perNode, cap: 1500 }), (value) => validateGraph(value, true) as EgoPayload);
  },
  search: async (query: string) => checked(queryPath("/api/search", { query }), (value) => {
    object(value, ["results"]); requireValue(Array.isArray(value.results) && value.results.length <= 25);
    for (const row of value.results) { object(row, ["id", "idx", "name", "label"]); text(row.name, 512); count(row.idx); if (row.id !== null) text(row.id, 512); if (Array.isArray(row.label)) strings(row.label); else text(row.label, 80); remember(row.idx, row.name); }
    return value as unknown as { results: { id: string; name: string; label: string }[] };
  }),
  evidence: async (src: string, dst: string, allowMissingEvidence = false): Promise<EvidencePayload> => {
    if (!TOKEN.test(src) || !TOKEN.test(dst)) return checked(queryPath("/api/evidence", { src, dst }),
      (value) => validateEvidence(value, src, dst), allowMissingEvidence);
    const [srcIdx, dstIdx] = [src, dst].map((token) => Number(token.slice(1)));
    return checked(queryPath("/api/evidence", { src_idx: srcIdx, dst_idx: dstIdx }), (value) => {
      object(value, ["src", "dst", "src_idx", "dst_idx", "edges"], ["src_grounding", "dst_grounding"]); text(value.src, 512); text(value.dst, 512);
      requireValue(value.src_idx === srcIdx && value.dst_idx === dstIdx);
      remember(srcIdx, value.src); remember(dstIdx, value.dst);
      return validateEvidence({ src, dst, src_grounding: value.src_grounding ?? null, dst_grounding: value.dst_grounding ?? null, edges: value.edges }, src, dst);
    });
  },
  entity: async (name?: string, curie?: string | null): Promise<EntityCardPayload> => checked(queryPath("/api/entity/card",
      name && TOKEN.test(name) ? { idx: Number(name.slice(1)) } : curie ? { curie } : { name: name ?? "" }), (value) => {
    object(value, ["found", "asked"], ["ambiguous", "_ambiguity_note", "cards", "reason"]); requireValue(typeof value.found === "boolean"); text(value.asked, 512);
    if (value.cards != null) {
      requireValue(Array.isArray(value.cards));
      for (const card of value.cards) {
        object(card, ["id", "idx", "name", "grounding", "classes", "taxon_rank", "role_facets", "degree", "lanes", "top_neighbours"]);
        text(card.id, 512); text(card.name, 512); strings(card.classes); count(card.idx); remember(card.idx, card.name);
        object(card.degree, ["edges", "neighbours"]); count(card.degree.edges); count(card.degree.neighbours);
        requireValue(Array.isArray(card.lanes) && Array.isArray(card.top_neighbours) && card.top_neighbours.length <= 8);
        for (const neighbour of card.top_neighbours as Record<string, unknown>[]) {
          object(neighbour, ["name", "grounding", "node_class", "n", "idx"]); text(neighbour.name, 512);
          if (neighbour.idx !== null) { count(neighbour.idx); remember(neighbour.idx, neighbour.name); neighbour.id = `#${neighbour.idx}`; }
        }
      }
    }
    return value as unknown as EntityCardPayload;
  }),
  stats: async () => checked("/api/stats", (value) => {
    object(value, ["nodes", "edges"], ["provenance"]); requireValue(Array.isArray(value.nodes) && Array.isArray(value.edges));
    return value as unknown as { nodes: { label: string; n: number }[]; edges: { edge_type: string; n: number }[] };
  }),
  modelSystems: async () => checked("/api/model-systems", (value) => { object(value, ["model_systems"]); strings(value.model_systems); return value as { model_systems: string[] }; }),
  traversals: () => checked("/api/traversals", validateTraversals),
  graph: async (traversal: string, limit: number, modelSystems: string[] = []): Promise<GraphPayload> => {
    if (!NAMED_CHAINS.has(traversal) || !Number.isInteger(limit) || limit < 1 || modelSystems.length) throw new Error(DISABLED);
    return checked(queryPath("/api/graph", { traversal, limit: Math.min(limit, 5000) }), value => validateNamedGraph(value, traversal));
  },
  exportUrl: (_tier: string, _lane: string, _ms: string, _limit = 5000): string => { throw new Error(DISABLED); },
  askOptions: () => checked("/api/ask/options", validateOptions),
  askBinders: (receptor: string, limit = 24) => checked(queryPath("/api/ask/binders", { receptor, limit: limitRows(limit) }), value => validatePreset(value, "binders") as BindersPayload),
  askPath: (microbe: string, outcome: string, limit = 12) => checked(queryPath("/api/ask/path", { microbe, outcome, limit: limitRows(limit) }), value => validatePreset(value, "path") as PathPayload),
  askProduces: (microbe: string, limit = 20) => checked(queryPath("/api/ask/produces", { microbe, limit: limitRows(limit) }), value => validatePreset(value, "produces") as ProducesPayload),
  askEnzyme: (microbe: string, limit = 20) => checked(queryPath("/api/ask/enzyme", { microbe, limit: limitRows(limit) }), value => validatePreset(value, "enzyme") as EnzymePayload),
  askConflictOutcomes: (limit = 25) => checked(queryPath("/api/ask/conflict-outcomes", { limit: limitRows(limit) }), value => validatePreset(value, "conflict_outcomes") as ConflictOutcomesPayload),
  askConflicts: (outcome: string, limit = 12) => checked(queryPath("/api/ask/conflicts", { outcome, limit: limitRows(limit) }), value => validatePreset(value, "conflicts") as ConflictsPayload),
  literature: () => checked("/api/dashboard/literature", validateLiterature),
  graphProfile: () => checked("/api/dashboard/graph_profile", validateGraphProfile),
  askNl: async (question: string, _limit = 25, userKey = "") => publicAskNl(question, userKey),
  quota: publicQuota,
  authConfig: async (): Promise<AuthConfig> => ({ configured: false, provider: null, client_id: null, logout_url: null, audience: "public" }),
  authMe: async (): Promise<AuthMe> => ({ configured: false, signed_in: false, user: null, audience: "public" }),
  authSignIn: async (_credential: string) => disabled(), authSignOut: disabled,
} satisfies typeof import("./api").api;
