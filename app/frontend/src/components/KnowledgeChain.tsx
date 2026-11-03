/*
 * KNOWLEDGE CHAIN — the structured traversal behind a chat answer.
 *  Why this exists. The ask panel rendered `nl.answer` as prose and discarded `nl.rows`, so the
 * one thing separating this system from a general model — a typed, cited traversal — was invisible
 * exactly when a user was judging it. Showing the chain is the difference between "here is an
 * answer" and "here is the evidence path it came from".
 *  Generic by construction, and that is the whole lesson of the first version.
 * v1 hand-mapped five tools out of twelve. It was verified against those five and shipped, so the
 * first question a user actually asked routed to `outcome` — one of the seven unmapped ones — and
 * the chain silently rendered nothing. Enumerating per tool means the renderer is wrong by default
 * for every tool nobody remembered, which is the same declared-not-wired shape this repo tracks.
 * So the extractor is now DATA-DRIVEN: it walks the payload for any list of row-shaped objects,
 * at the top level or one level inside a grouping dict (`by_class`, `by_lane`, `groups`, `items`),
 * and renders each as a band. A tool added tomorrow renders without touching this file, and a tool
 * with an unexpected shape degrades to fewer bands rather than to none.
 *  Evidence is named four different ways across the ask layer and all four are read:
 * `pmids`/`sentences` (outcome, explore), `ev_*` (the class tools), `a_*`/`b_*` (anything built
 * through `_hop`, named by hop position), and a flattened scalar `pmid`/`sentence`. v1 read two of
 * them, which produced chains that rendered and could not be opened — worse than not rendering,
 * because it reads as missing evidence rather than unread evidence.

*/
import { useState } from "react";
import { CLASS_COLOR } from "../lib/spine";

type Cls = keyof typeof CLASS_COLOR;
const isCls = (v: unknown): v is Cls => typeof v === "string" && v in CLASS_COLOR;

export interface ChainNode {
  name: string;
  grounding?: string;
  cls: Cls;
  edgeType?: string;
  support?: number;
  pmids: string[];
  sentences: string[];
  /*
* Every predicate this entity was returned under, after merging. One entry in the common case.
*/
  edgeTypes?: { type: string; support: number }[];
}
interface Band { label: string; nodes: ChainNode[] }

const strArr = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string" && x.length > 0) : [];

/*
* Every naming the ask layer uses for a (pmid, sentence) pair.
*/
function evidence(r: Record<string, unknown>): { pmids: string[]; sentences: string[] } {
  const pmids = [...strArr(r.pmids), ...strArr(r.ev_pmids), ...strArr(r.a_pmids), ...strArr(r.b_pmids)];
  const sentences = [...strArr(r.sentences), ...strArr(r.ev_sentences),
                     ...strArr(r.a_sentences), ...strArr(r.b_sentences)];
  if (!pmids.length && typeof r.pmid === "string") pmids.push(r.pmid);
  if (!sentences.length && typeof r.sentence === "string") sentences.push(r.sentence);
  //   Descend one level. `path` carries its evidence on a nested `hop1` object, not on the bridge
  //  row itself, and several tools nest a sub-list the same way. The first generic rewrite read only
  //  the row's own keys and silently regressed `path` from 8 citable hops to 0 — the chain still
  //  rendered, so nothing looked broken; the hops just would not open. One level is deliberate: it
  //  covers every shape the ask layer actually emits without turning this into a whole-tree walk
  //  that could pick up an unrelated PMID from somewhere else in the payload.
  if (!pmids.length) {
    for (const v of Object.values(r)) {
      if (v && typeof v === "object" && !Array.isArray(v)) {
        const inner = v as Record<string, unknown>;
        const p2 = [...strArr(inner.pmids), ...strArr(inner.ev_pmids),
                    ...strArr(inner.a_pmids), ...strArr(inner.b_pmids)];
        const s2 = [...strArr(inner.sentences), ...strArr(inner.ev_sentences),
                    ...strArr(inner.a_sentences), ...strArr(inner.b_sentences)];
        const p3 = p2.length ? p2 : (typeof inner.pmid === "string" ? [inner.pmid] : []);
        const s3 = s2.length ? s2 : (typeof inner.sentence === "string" ? [inner.sentence] : []);
        if (p3.length) { pmids.push(...p3); sentences.push(...s3); break; }
      }
    }
  }
  return { pmids, sentences };
}

/*
* Field names that are never the display name of a row.
 *  The evidence keys are in here because of a real bug. `outcome_edges` rows carry
 * NO name field at all — their keys are edge_type / support / strength_tier / pmid / sentence /
 * n_pmids / conditions / b_pmids / b_sentences. Every one of the first three was already excluded,
 * so the generic "first string value" fallback reached `pmid` and the band rendered three chips
 * labelled `35752764`, `40626716`, `28077427`. A PMID is the CITATION for a claim, never the name
 * of the thing the claim is about, and showing one as an entity name is the single most confusing
 * thing this component could do — it looks like the graph stores numbers as entities.

*/
const NOT_A_NAME = new Set([
  "edge_type", "direction", "node_class", "other_class", "entity_class", "source_class",
  "via_class", "strength_tier", "classification", "grounding", "question", "note", "_note",
  "lane_quality", "provenance_tier",
  //  evidence + provenance payload, never a display name
  "pmid", "pmids", "sentence", "sentences", "n_pmids", "conditions", "condition",
  "a_pmids", "b_pmids", "a_sentences", "b_sentences", "ev_pmids", "ev_sentences",
  "lane", "tier", "provenance", "corroboration_tier", "study_quality_tier", "citation_context",
]);
//  `transporter` added 2026-08-15 with the class itself. This list and `guessCls` below are the two
//  places a new node class has to be taught about here; miss them and its band still renders but
//  unnamed or grey, which looks like a data problem rather than a missing enumeration.
const NAME_KEYS = ["entity", "other", "metabolite", "microbe", "receptor", "transporter", "outcome",
                   "pathway", "enzyme", "cytokine", "source", "name", "id"];

function toNode(r: Record<string, unknown>, fallbackCls: Cls,
                fallbackName = ""): ChainNode | null {
  let name = "";
  for (const k of NAME_KEYS) {
    if (typeof r[k] === "string" && (r[k] as string).trim()) { name = r[k] as string; break; }
  }
  if (!name) {
    for (const [k, v] of Object.entries(r)) {
      if (!NOT_A_NAME.has(k) && typeof v === "string" && v.trim() && !k.endsWith("_id")) {
        name = v; break;
      }
    }
  }
  //  A row with no name of its own is usually an EDGE to the subject the payload is already about:
  //  `outcome_edges` rows are all edges to one outcome, distinguished by edge_type and support. The
  //  subject lives at the payload's top level, so the caller passes it down.
  if (!name) name = fallbackName;
  if (!name) return null;
  const cls = [r.other_class, r.node_class, r.entity_class, r.source_class, r.via_class]
    .find(isCls) ?? fallbackCls;
  const grounding = [r.grounding, r.other_grounding, r.metabolite_id, r.microbe_id,
                     r.receptor_id, r.outcome_id, r.source_id, r.entity_id]
    .find((v): v is string => typeof v === "string");
  return {
    name, grounding, cls,
    edgeType: typeof r.edge_type === "string" ? r.edge_type : undefined,
    support: typeof r.support === "number" ? r.support
           : typeof r.total_support === "number" ? r.total_support : undefined,
    ...evidence(r),
  };
}

/*
* A row-shaped object: a dict carrying at least one plausible name field.
*/
const rowish = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === "object" && !Array.isArray(v);

/*
* Exported for `KnowledgeChain.test.ts`. The naming rules here produced a user-visible bug
 *  (PMIDs rendered as entity names), and a rule that cannot be tested will produce another.
*/
/*
 * One chip per entity, not one per predicate.
 *  OPERATOR-REPORTED. Asking "why and how does melanoma happen?" returned a Receptor band reading
 * `pd-1 associated with ·244`, `pd-1 negatively associated with ·22`, `pd-1 positively associated
 * with ·22` — the same receptor three times, and `ctla-4` and `pd-l1` likewise. The retrieval is
 * right: those ARE three different claims. But the chain is a map of WHICH ENTITIES the answer
 * rests on, and rendering an entity once per predicate makes a band of 11 chips that names four
 * receptors, which reads as more evidence than there is.
 *  The predicates are merged, not discarded — and that matters, because the three are not
 * interchangeable: a positive and a negative association on the same pair is the CONDITIONAL TRUTH
 * this project refuses to adjudicate. Collapsing them to a single "associated"
 * would silently resolve a disagreement the graph deliberately preserves. Each entity therefore
 * keeps every predicate it appeared under, with its own support, and the chip shows the split.
 * Evidence is concatenated pairwise so `pmids[i]` still names `sentences[i]` after the merge — the
 * two arrays are index-aligned by contract and a merge that broke that alignment would attach the
 * wrong sentence to a PMID, which is the one error this product cannot make.

*/
export function mergeByName(nodes: ChainNode[]): ChainNode[] {
  const byName = new Map<string, ChainNode>();
  for (const n of nodes) {
    const prev = byName.get(n.name);
    if (!prev) {
      byName.set(n.name, {
        ...n,
        edgeTypes: n.edgeType ? [{ type: n.edgeType, support: n.support ?? 0 }] : [],
      });
      continue;
    }
    if (n.edgeType) {
      const hit = prev.edgeTypes!.find((e) => e.type === n.edgeType);
      if (hit) hit.support += n.support ?? 0;
      else prev.edgeTypes!.push({ type: n.edgeType, support: n.support ?? 0 });
    }
    prev.support = (prev.support ?? 0) + (n.support ?? 0);
    //  Pairwise, so the index alignment that the detail panel relies on survives the merge.
    for (let i = 0; i < n.pmids.length; i++) {
      if (prev.pmids.includes(n.pmids[i])) continue;
      prev.pmids.push(n.pmids[i]);
      prev.sentences.push(n.sentences[i] ?? "");
    }
    prev.grounding = prev.grounding ?? n.grounding;
  }
  //  Strongest first: the entity carrying the most evidence is the one worth reading first, and the
  //  merge would otherwise preserve whatever order the tool happened to return.
  return [...byName.values()].sort((a, b) => (b.support ?? 0) - (a.support ?? 0));
}

/*
 * The entities the question was ABOUT, as opposed to the ones it returned.
 *  OPERATOR-REPORTED: asking about melanoma and pressing "Focus in 3D" lit the receptors,
 * pathways and microbes the answer named — and NOT melanoma. The subject of a query is a scalar on
 * the payload (`{outcome: "melanoma"}`), never a row, so a chain built from rows alone cannot
 * contain it. Focusing an answer without the thing it is about is the one entity a reader is
 * guaranteed to look for.

*/
export function subjectsOf(payload: Record<string, unknown>): string[] {
  const out: string[] = [];
  for (const k of NAME_KEYS) {
    const v = payload[k];
    if (typeof v === "string" && v.trim()) out.push(v.trim());
  }
  return [...new Set(out)];
}

export function bandsFrom(payload: Record<string, unknown>): Band[] {
  const out: Band[] = [];
  /*
* The payload's own subject scalars — `{outcome: "colorectal cancer", metabolite: "butyrate"}`.
   *  A band of nameless rows is about one of these; which one is decided by the band's label.
*/
  const subjects = new Map<string, string>();
  for (const k of NAME_KEYS) {
    if (typeof payload[k] === "string" && (payload[k] as string).trim()) {
      subjects.set(k, payload[k] as string);
    }
  }
  const subjectFor = (label: string): string => {
    const l = label.toLowerCase();
    for (const [k, v] of subjects) if (l.includes(k)) return v;   //  `outcome_edges` -> outcome
    return "";
  };
  const push = (label: string, arr: unknown[], fallback: Cls) => {
    const subject = subjectFor(label);
    const nodes = arr.filter(rowish).map(r => toNode(r, fallback, subject))
                     .filter((n): n is ChainNode => !!n);
    if (nodes.length) out.push({ label: label.replace(/_/g, " "), nodes: mergeByName(nodes) });
  };
  const guessCls = (label: string): Cls => {
    const l = label.toLowerCase();
    if (l.includes("microbe") || l.includes("produc") || l.includes("encoded")) return "Microbe";
    if (l.includes("metabolit") || l.includes("catalys")) return "Metabolite";
    //  Transporter BEFORE Receptor: `TRANSPORTED_BY` bands are named "transporters" and would
    //  otherwise fall through to the generic protein guess only if a "receptor" substring appeared —
    //  but "transport" is the specific signal and must win wherever both could match.
    if (l.includes("transport")) return "Transporter";
    if (l.includes("receptor") || l.includes("bind") || l.includes("engage")) return "Receptor";
    if (l.includes("cytokine")) return "Cytokine";
    if (l.includes("pathway")) return "Pathway";
    if (l.includes("outcome") || l.includes("associated") || l.includes("conflict")) return "Outcome";
    if (l.includes("enzyme")) return "Enzyme";
    return "Unknown";
  };
  for (const [key, val] of Object.entries(payload)) {
    if (key.startsWith("_") || key === "source_nodes") continue;
    if (Array.isArray(val)) {
      push(key, val, guessCls(key));
    } else if (rowish(val)) {
      //  grouping dict: by_class / by_lane / anything shaped like it
      for (const [sub, arr] of Object.entries(val)) {
        if (Array.isArray(arr)) push(sub, arr, isCls(sub) ? sub : guessCls(sub));
      }
    }
  }
  return out;
}

function Chip({ n, onOpen, open }: { n: ChainNode; onOpen: () => void; open: boolean }) {
  const colour = CLASS_COLOR[n.cls] ?? CLASS_COLOR.Unknown;
  const citable = n.pmids.length > 0;
  return (
    <button onClick={onOpen} aria-expanded={open}
      title={citable ? `${n.pmids.length} cited source(s) — click to open` : "no citation on this hop"}
      style={{
        display: "inline-flex", alignItems: "center", gap: 6,
        border: `1px solid ${colour}`, borderLeft: `4px solid ${colour}`,
        background: open ? `${colour}22` : "var(--panel)",
        color: "var(--ink)", borderRadius: 5, padding: "3px 8px",
        font: "inherit", fontSize: 12, cursor: citable ? "pointer" : "default",
        maxWidth: 260, textAlign: "left", lineHeight: 1.3,
      }}>
      <span style={{ fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
        {n.name}
      </span>
      {/*
  Every predicate this entity came back under, not just the first. `mergeByName` folds
        * `pd-1 associated`, `pd-1 positively associated` and `pd-1 negatively associated` into ONE
        * chip; showing only `edgeType` here would have hidden the split and made the merge look
        * like data loss. Polarity is abbreviated to +/− because a chip cannot carry three
        * "…ASSOCIATED_WITH" strings, and the full predicate stays in the tooltip.
*/}
      {(n.edgeTypes?.length ? n.edgeTypes : n.edgeType ? [{ type: n.edgeType, support: n.support ?? 0 }] : [])
        .map((e) => (
          <span key={e.type} title={`${e.type.toLowerCase().replace(/_/g, " ")} · ${e.support}`}
                style={{ fontSize: 10, whiteSpace: "nowrap", opacity: .75,
                         color: e.type.startsWith("POSITIVELY") ? "var(--pos)"
                              : e.type.startsWith("NEGATIVELY") ? "var(--neg)" : undefined }}>
            {e.type.startsWith("POSITIVELY") ? "+"
              : e.type.startsWith("NEGATIVELY") ? "−"
              : e.type.toLowerCase().replace(/_/g, " ").replace(/ with$/, "")}
            <span style={{ opacity: .7 }}>·{e.support}</span>
          </span>
        ))}
      {citable && <span style={{ fontSize: 10, opacity: .55 }}>▾</span>}
    </button>
  );
}

export default function KnowledgeChain(
  { tool, rows, onFocus3D }:
  { tool?: string; rows?: unknown;
    /*
     * Light this answer's entities on the 3D canvas.
     *  The names come from the chain, not from the prose, and that is the whole reason this is
     * safe to wire. `bandsFrom` walks the RETRIEVED ROWS — the same rows the answer was written
     * from — so every name handed over is one the graph actually returned. Reading names out of
     * `nl.answer` would hand the highlighter model-generated text and let a hallucinated entity
     * drive the canvas, which is precisely the failure the `/api/ask` design exists to prevent
     * (the model routes and narrates; it is never a source of biology).
     * Optional so the chain still renders anywhere no canvas is listening.

*/
    onFocus3D?: (names: string[]) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!rows || typeof rows !== "object" || Array.isArray(rows)) return null;

  let bands: Band[] = [];
  try {
    bands = bandsFrom(rows as Record<string, unknown>);
  } catch {
    return null;                    //  never take the answer down with the diagram
  }
  if (!bands.length) return null;

  const detail = (() => {
    if (!open) return null;
    for (const b of bands) for (const n of b.nodes) {
      if (`${b.label}:${n.name}` === open && n.pmids.length) return n;
    }
    return null;
  })();
  const citableTotal = bands.reduce((a, b) => a + b.nodes.filter(n => n.pmids.length).length, 0);
  //  Every entity the retrieval actually returned, de-duplicated across bands. Deliberately NOT
  //  capped at the 14 chips a band renders: the chip cap is a layout decision about a sidebar, and
  //  silently focusing 14 of 60 retrieved entities would make the canvas disagree with the answer.
  //   SUBJECTS FIRST. The focus caps its seed list, so ordering decides what survives the cap —
  //  and the entity the user asked about must never be the one that gets dropped.
  const chainNames = [...new Set([
    ...subjectsOf(rows as Record<string, unknown>),
    ...bands.flatMap((b) => b.nodes.map((n) => n.name)),
  ])].filter((n) => typeof n === "string" && n.length > 0);

  return (
    <div style={{ border: "1px solid var(--line)", borderRadius: 6,
                  padding: "var(--s3)", marginBottom: "var(--s2)" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "var(--s2)", marginBottom: 8 }}>
        <div style={{ fontSize: 11, color: "var(--ink-2)", flex: 1,
                      textTransform: "uppercase", letterSpacing: ".04em" }}>
          knowledge chain{tool ? ` · ${tool}` : ""} · {citableTotal} cited hop{citableTotal === 1 ? "" : "s"}
        </div>
        {/*
  Rendered only when there is something to focus. A button that dims the whole graph
          * and lights nothing is worse than no button — the canvas would read as broken and the
          * user would have no way to connect that state back to the click that caused it.
          * `BatchedGraph.setHighlight` also treats an empty set as "clear", so the two guards agree
          * rather than one relying on the other.
*/}
        {onFocus3D && chainNames.length > 0 && (
          <button className="btn" style={{ padding: "2px 9px", fontSize: 11, whiteSpace: "nowrap" }}
                  title={`Light these ${chainNames.length} entities on the 3D map and dim the rest`}
                  onClick={() => onFocus3D(chainNames)}>Focus in 3D</button>
        )}
      </div>
      {bands.map((b, i) => (
        <div key={b.label + i} style={{ marginBottom: 8 }}>
          <div style={{ fontSize: 10, color: "var(--ink-2)", marginBottom: 4 }}>
            {i > 0 && <span style={{ opacity: .5 }}>↓ </span>}{b.label}
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            {b.nodes.slice(0, 14).map((n, j) => {
              const key = `${b.label}:${n.name}`;
              return <Chip key={key + j} n={n} open={open === key}
                           onOpen={() => setOpen(open === key ? null : key)} />;
            })}
            {b.nodes.length > 14 && (
              <span style={{ fontSize: 11, color: "var(--ink-2)", alignSelf: "center" }}>
                +{b.nodes.length - 14} more
              </span>
            )}
          </div>
        </div>
      ))}
      {detail && (
        <div style={{ marginTop: 8, padding: "8px 10px", background: "var(--panel-2)",
                      borderRadius: 5, fontSize: 12, lineHeight: 1.5 }}>
          <div style={{ fontSize: 10, color: "var(--ink-2)", marginBottom: 4 }}>
            source sentence{detail.pmids.length > 1 ? `s (${detail.pmids.length})` : ""}
          </div>
          {detail.sentences.slice(0, 3).map((s, i) => (
            <div key={i} style={{ marginBottom: 6 }}>
              <span style={{ fontStyle: "italic" }}>“{s}”</span>{" "}
              {detail.pmids[i] && (
                <a href={`https://pubmed.ncbi.nlm.nih.gov/${detail.pmids[i]}/`} target="_blank"
                   rel="noreferrer" style={{ whiteSpace: "nowrap" }}>PMID {detail.pmids[i]}</a>
              )}
            </div>
          ))}
          {!detail.sentences.length && (
            <div>{detail.pmids.slice(0, 6).map(p => (
              <a key={p} href={`https://pubmed.ncbi.nlm.nih.gov/${p}/`} target="_blank"
                 rel="noreferrer" style={{ marginRight: 8 }}>PMID {p}</a>))}</div>
          )}
        </div>
      )}
    </div>
  );
}
