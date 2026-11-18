import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { EvidenceEdge, EvidencePayload, FullNode, RawLink } from "../lib/api";
import { CLASS_COLOR, strengthColor, classLabel, type DualRole } from "../lib/spine";
import type { SpineClass } from "../lib/spine";
import { openCurie } from "../lib/curie";
import { IS_PUBLIC } from "../lib/audience";
import { safePublicUrl } from "../lib/publicLinks";
import type { PublicReceipt } from "../lib/api";
import { walkthroughReceiptLabel, walkthroughReceipts, type WalkthroughSource } from "../lib/roseburiaWalkthrough";

export function EvidenceQuote({ text }: { text: string }) {
  return <blockquote className="ed-quote" data-testid="verbatim-sentence" style={{
    margin: 0, color: "var(--ink)", overflowWrap: "anywhere", whiteSpace: "pre-wrap",
  }}>{text}</blockquote>;
}

/*
 * Why a quote is held back, in three honest categories. The recorded reason decides the category;
 * nothing here claims the relationship is validated beyond what the Breakdown tab measures.

*/
export function withheldNotice(reason: string): { heading: string; body: string } {
  if (reason.startsWith("This stored quotation could not be matched"))
    return { heading: "Quote not shown · sentence not found in the open-access text",
             body: "The stored sentence could not be located in this article's open-access text, so it is not shown as a quote. Check the relationship against the source." };
  if (reason.startsWith("This sentence is in the PubMed abstract, but excerpts already shown"))
    return { heading: "Quote limit reached for this abstract",
             body: "This sentence is in the PubMed abstract, but excerpts already shown from it reach the short-quotation limit of half the abstract." };
  return { heading: "Quote held back · publisher copyright",
           body: "The relationship is cited to this article, whose text is under publisher copyright, so the source sentence is not reproduced here. Read it at the source." };
}

/*
 * Receipts to render for one relationship, in API order. A withheld receipt shows no text, so two
 * withheld sentences of one paper with the same reason looked like a duplicated, incomplete card.
 * They are folded into the first card, which states how many sentences it stands for and how many
 * other sentences of that paper are quoted. Nothing is dropped: every index is in exactly one item.

*/
export interface ReceiptItem { index: number; folded: number[]; quotedFromPaper: number }

export function receiptItems(count: number, receipts?: readonly (PublicReceipt | undefined)[]): ReceiptItem[] {
  const items: ReceiptItem[] = [];
  const withheld = new Map<string, ReceiptItem>();
  for (let index = 0; index < count; index++) {
    const receipt = receipts?.[index];
    if (receipt?.permission_status !== "citation_only") { items.push({ index, folded: [], quotedFromPaper: 0 }); continue; }
    const key = `${receipt.pmid}\u0000${withheldNotice(receipt.permission_reason).heading}`;
    const first = withheld.get(key);
    if (first) { first.folded.push(index); continue; }
    const quoted = (receipts ?? []).filter((r) => r?.pmid === receipt.pmid && r.permission_status === "permitted_quote").length;
    const item = { index, folded: [], quotedFromPaper: quoted };
    withheld.set(key, item); items.push(item);
  }
  return items;
}

export function hasEvidenceReceipt(edge: EvidenceEdge): boolean {
  return !!edge.public_receipts?.length || (edge.ev_sentences ?? edge.sentences ?? []).some((sentence) => !!sentence);
}

export function CitationAttribution({ citation, held }: { citation: PublicReceipt; held?: ReceiptItem }) {
  const source = safePublicUrl(citation.source_url), license = citation.license_url ? safePublicUrl(citation.license_url) : null;
  return <figcaption className="public-citation-attribution">
    {citation.permission_status === "citation_only" && (() => {
      const notice = withheldNotice(citation.permission_reason);
      const doi = source && new URL(source).hostname === "doi.org" ? source : null;
      return <div className="public-withheld" data-testid="withheld-notice">
        <div className="public-withheld-head">{notice.heading}</div>
        <p>{notice.body}</p>
        {held && (held.folded.length > 0 || held.quotedFromPaper > 0) && <p className="dim" data-testid="withheld-count">
          {held.folded.length > 0 && `${held.folded.length + 1} sentences from this paper support this relationship and are held back for this reason. `}
          {held.quotedFromPaper > 0 && `${held.quotedFromPaper} other sentence${held.quotedFromPaper === 1 ? " from this paper is" : "s from this paper are"} quoted in this section.`}
        </p>}
        <div className="public-withheld-links">
          {doi && <a className="chip" href={doi} target="_blank" rel="noopener noreferrer">Full text via DOI ↗</a>}
          <a className="chip" href={`https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(citation.pmid)}/`} target="_blank" rel="noopener noreferrer">PubMed ↗</a>
        </div>
      </div>;
    })()}
    <div className="lbl">Source{citation.year ? ` · ${citation.year}` : ""}</div>
    <strong>{source ? <a href={source} target="_blank" rel="noopener noreferrer">{citation.title || `PMID ${citation.pmid}`} ↗</a> : citation.title || `PMID ${citation.pmid}`}</strong>
    {citation.authors.length > 0 && <p>{citation.authors.join(", ")}</p>}
    {citation.license && <p>{license ? <a href={license} target="_blank" rel="noopener noreferrer">{citation.license} ↗</a> : citation.license}</p>}
    {citation.copyright && <p>{citation.copyright}</p>}
    {citation.change_note && <p>{citation.change_note}</p>}
  </figcaption>;
}

/*
 * The PROVENANCE drill-down — the protected novelty.
 * Every served edge must show the PMID(s) it rests on AND the VERBATIM source sentence. Nothing
 * here paraphrases, truncates, re-wraps or ellipsises: the sentence is rendered exactly as the
 * backend returns it, because a summarised sentence would destroy the one property the whole
 * project is built to guarantee.
 *  THE 2026-08-07 redesign is purely presentational. The data contract (`api.evidence(src,dst)`
 * → `edges[]`, with `ev_pmids` / `ev_sentences` / `ev_conditions` / `ev_prov_verdicts` all
 * index-aligned) is untouched, and so is the sentence text node. A browser test asserts the
 * rendered sentence is byte-identical to the API response, because a restyle that quietly clipped
 * a quote would look perfectly fine in a screenshot.
 * Preserved deliberately from the previous version:
 *   · `noEvidence` is a LOUD failure — an edge with no sentence is a provenance defect, not an
 *     empty state, and rendering a blank panel would read as "no evidence exists".
 *   · `UNVERIFIABLE` is rendered as plainly as `CONFIRMED`. It means "we hold no full text for
 *     that paper", NOT "suspect". Collapsing the two would violate in the UI the fail-open rule
 *     the pipeline honours.

*/

/*
 * Put the relation the reader CLICKED at the top of the drill-down.
 *  The bug this fixes was visible in a published figure before it was visible in the app.
 * `/api/evidence` matches on the PAIR, so it returns every edge_type between the two entities in
 * whatever order Cypher walked them — and that is almost never the one the reader clicked. The
 * header renders `link.edge_type`, the body rendered `edges[0]`, so clicking a
 * `NEGATIVELY ASSOCIATED WITH` link on the graph opened a drawer whose title said
 * Negatively associated with and whose first receipt was an `ASSOCIATED_WITH` row with a fraction
 * of the support. Measured on `acetate → colitis`: the clicked relation carries 40
 * supporting sentences, `ASSOCIATED_WITH` carries 3, and `ASSOCIATED_WITH` was painted first.
 * The consequence is not cosmetic. The reader asked a specific question by clicking a specific
 * relation, and the first sentence they read answered a different one — on a surface whose entire
 * purpose is letting them check a claim against its source.
 * Nothing is hidden or dropped. Every other edge_type still renders, in the order the API sent
 * them; only the clicked one is lifted. Re-ranking by "quality" is deliberately NOT done here —
 * sorting receipts by how good they look is how a provenance surface starts lying.

*/
export function rowsClickedFirst<T extends { edge_type?: string }>(
  rows: readonly T[],
  clicked?: string,
): T[] {
  if (!clicked) return [...rows];
  const i = rows.findIndex((e) => e.edge_type === clicked);
  if (i <= 0) return [...rows];
  return [rows[i], ...rows.slice(0, i), ...rows.slice(i + 1)];
}

/*
* Colour-coded entity badge. Colour is the node's CLASS colour from the graph palette, so the
 *  badge and the sphere the user just clicked are visibly the same thing.
*/
function EntityBadge(props: { name: string; node?: FullNode; grounding?: string | null; align?: "start" | "end" }) {
  const { name, node, grounding, align = "start" } = props;
  const cls = (node?.node_class ?? "Unknown") as SpineClass;
  const color = CLASS_COLOR[cls] ?? CLASS_COLOR.Unknown;
  //  The badge states the primary class and DISCLOSES a judge-confirmed second role rather than
  //  picking one — `zip-9` is a zinc transporter AND a membrane androgen receptor. Colour stays on
  //  the primary so the badge and the sphere the user clicked remain visibly the same thing.
  const label = classLabel(cls, node as DualRole | undefined);
  const curie = node?.grounding ?? grounding;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0,
                  alignItems: align === "end" ? "flex-end" : "flex-start" }}>
      <span className="ed-kicker" style={{ color }}>{label}</span>
      <span style={{
        fontSize: 16, fontWeight: 600, letterSpacing: "-.012em", lineHeight: 1.25,
        color: "var(--ink)", wordBreak: "break-word",
        textAlign: align === "end" ? "right" : "left",
      }}>{name}</span>
      {curie ? (
        /*
  One line, whatever the identifier's length (operator-reported). This was
           `{curie} ↗` in a plain button, so a long CURIE wrapped and left the arrow stranded on a
           second line reading "NCBITaxon:1350 / ↗" — the badge grew, the row it sits in grew with
           it, and the predicate capsule beside it shifted. The arrow is now its OWN non-shrinking
           element and the identifier is the only part allowed to truncate, so the control keeps a
           fixed height no matter what it contains and the full value stays in the tooltip.
*/
        <button
          className="btn mono"
          onClick={() => openCurie(curie)}
          title={`Open ${curie} at identifiers.org`}
          style={{
            display: "inline-flex", alignItems: "center", gap: 4, maxWidth: "100%",
            padding: "1px 7px", fontSize: 10, borderColor: color, color,
            background: "transparent", whiteSpace: "nowrap",
          }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", minWidth: 0 }}>{curie}</span>
          {/*
 Nudged down a hair: a bare ↗ sits optically high against lining digits.
*/}
          <span aria-hidden="true" style={{ flex: "0 0 auto", fontSize: 9, opacity: 0.8,
                                            transform: "translateY(1px)" }}>↗</span>
        </button>
      ) : (
        //  exact-match-or-null: no mirror entry means no identifier, and we say so rather than
        //  fabricating a plausible-looking link.
        <span className="dim" style={{ fontSize: 10 }}>no identifier</span>
      )}
    </div>
  );
}

export function EvidenceDrawer(props: {
  link: RawLink | null;
  onClose: () => void;
  /*
* id → node, for the class colour and the CURIE. `RawLink` carries bare display names only.
*/
  lookup?: (id: string) => FullNode | undefined;
  /*
* How far to hold off the right edge, so a docked panel does not cover this. Owned by App.
*/
  rightInset?: string;
  walkthroughSource?: WalkthroughSource | null;
}) {
  const { link, onClose, lookup, rightInset, walkthroughSource } = props;
  const [data, setData] = useState<EvidencePayload | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!link) { setData(null); setErr(null); return; }
    setBusy(true); setErr(null); setData(null);
    let current = true;
    api.evidence(String(link.source), String(link.target), !!walkthroughSource)
      .then((result) => { if (current) setData(result); })
      .catch((e) => { if (current) setErr(String(e)); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [link?.source, link?.target, walkthroughSource]);

  if (!link) return null;

  const guidedReceipts = walkthroughSource ? walkthroughReceipts(data, walkthroughSource) : null;
  const rows = guidedReceipts ? [...guidedReceipts.keys()] : rowsClickedFirst(data?.edges ?? [], link.edge_type);
  const unavailable = walkthroughSource && !busy && (err || (data && rows.length === 0));
  const noEvidence = !busy && !err && rows.length > 0 && rows.every((edge) => !hasEvidenceReceipt(edge));

  const src = String(link.source);
  const dst = String(link.target);

  return (
    <aside className="fade-in" style={{
      /*
  `rightInset` keeps this out from behind a docked panel. The Ask panel and the Dashboard
         both occupy the right edge; without the offset this drawer opened underneath whichever was
         showing and the edge click read as doing nothing. Supplied by App so the card and the
         drawer cannot disagree about how wide the panel is.
*/
      position: "absolute", right: rightInset ?? "var(--s3)", top: "var(--s3)", bottom: "var(--s3)",
      width: 486, maxWidth: "calc(100% - var(--s5))", overflowY: "auto",
      color: "var(--ink)", zIndex: 25, borderRadius: "var(--r3)",
    }} data-surface="glass" data-testid="evidence-drawer">

      {/*
 ── the relation, read as a sentence: subject → predicate → object ─────────────────
*/}
      <header style={{
        position: "sticky", top: 0, zIndex: 1,
        background: "var(--glass-bg)",
        backdropFilter: "blur(var(--glass-blur)) saturate(1.45)",
        WebkitBackdropFilter: "blur(var(--glass-blur)) saturate(1.45)",
        borderBottom: "1px solid var(--glass-line)",
        borderRadius: "var(--r3) var(--r3) 0 0",
        padding: "var(--s4)",
      }}>
        <div style={{ display: "flex", alignItems: "flex-start", gap: "var(--s3)" }}>
          <div className="ed-kicker" style={{ flex: 1 }}>{walkthroughSource ? "Walkthrough source" : "Evidence · source receipts"}</div>
          <button className="btn" onClick={onClose} aria-label="Close evidence"
                  style={{ padding: "2px 8px", lineHeight: 1.2 }}>×</button>
        </div>

        {/*
  `start`, NOT `center`. Centring aligned the capsule to the midpoint of the TALLEST
            badge, so a two-line entity name pushed the predicate down and the arrow drifted out of
            line with the relationship it labels — the taller the name, the worse the drift. Aligning
            to the top and offsetting the capsule by exactly one kicker-line puts it on the name row
            and keeps it there regardless of how either name wraps.
*/}
        {(!walkthroughSource || rows.length > 0) && <div style={{ display: "grid", gridTemplateColumns: "1fr auto 1fr",
                      alignItems: "start", gap: "var(--s3)", marginTop: "var(--s3)" }}>
          <EntityBadge name={api.displayName(src)} node={lookup?.(src)} grounding={data?.src_grounding} />

          {/*
 the predicate, as an accent capsule with the direction of the claim
*/}
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 7,
                        paddingTop: 17 }}>
            <span style={{
              display: "inline-flex", alignItems: "center", gap: 5,
              padding: "3px 11px", borderRadius: 999,
              background: "var(--accent)", color: "var(--accent-ink)",
              fontSize: 10, fontWeight: 650, letterSpacing: ".06em",
              textTransform: "uppercase", whiteSpace: "nowrap",
            }}>{link.edge_type.replace(/_/g, " ")}</span>
            <span aria-hidden="true" style={{
              display: "block", width: 46, height: 1, background: "var(--glass-line-2)",
              position: "relative",
            }}>
              <span style={{
                position: "absolute", right: -1, top: -3,
                borderTop: "3.5px solid transparent", borderBottom: "3.5px solid transparent",
                borderLeft: "5px solid var(--ink-3)",
              }} />
            </span>
          </div>

          <EntityBadge name={api.displayName(dst)} node={lookup?.(dst)} grounding={data?.dst_grounding} align="end" />
        </div>}
      </header>

      <div style={{ padding: "var(--s4)" }}>
        {busy && (
          <div style={{ display: "grid", gap: "var(--s3)" }}>
            <div className="skel" style={{ height: 13, width: 160 }} />
            <div className="skel" style={{ height: 82 }} />
            <div className="skel" style={{ height: 82, opacity: .6 }} />
          </div>
        )}
        {err && !walkthroughSource && <div style={{ color: "var(--neg)" }}>Evidence request failed: {err}</div>}
        {unavailable && (
          <div role="status">
            <p>The indexed relationship or its receipt could not be opened in this release.</p>
            <a className="btn" href={`https://pubmed.ncbi.nlm.nih.gov/${walkthroughSource.pmid}/`}
               target="_blank" rel="noopener noreferrer">Read PMID {walkthroughSource.pmid}</a>
          </div>
        )}
        {noEvidence && (
          <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--warn)",
                                         color: "var(--warn)" }}>
            No source receipt was returned for this relationship.
          </div>
        )}

        {rows.map((e, i) => {
          const pmids = e.ev_pmids?.length ? e.ev_pmids : e.pmids ?? [];
          const sents = e.ev_sentences?.length ? e.ev_sentences : e.sentences ?? [];
          //  Index-aligned with `sents`, like `pmids`. Entries are frequently null — most sentences
          //  state no condition — so the chip renders only when the span is actually present. No
          //  "no condition" placeholder: an absent condition is the common case, not a defect.
          const conds = e.ev_conditions ?? [];
          const condKinds = e.ev_condition_kinds ?? [];
          const provs = e.ev_prov_verdicts ?? [];
          //  `ev_sentence_sha1s` is deliberately NOT read here any more — the inline digest chip was
          //  removed above. The field is still served and still index-aligned with `sents`; binding
          //  it to an unused local would leave exactly the kind of dead reference this repo gates on.
          const substrates = e.ev_substrates ?? [];
          const tint = strengthColor(e.strength_tier);
          //  Build provenance — WHICH vocabulary / gate stack / run produced this edge. Arrays
          //  because an aggregated edge can span runs; de-duplicated so the common single-run case
          //  renders as one value rather than the same string repeated per supporting sentence.
          const uniq = (xs?: string[]) => Array.from(new Set((xs ?? []).filter(Boolean)));
          const vocabs = uniq(e.vocab_versions ?? e.ev_vocab_versions);
          const gates = uniq(e.gate_stack_versions);
          const runs = uniq(e.run_manifest_ids);

          return (
            <section key={i} style={{ marginBottom: "var(--s5)" }}>
              {!walkthroughSource && <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s2)",
                            alignItems: "center", marginBottom: "var(--s3)" }}>
                <span className="chip mono">{e.edge_type}</span>
                {e.strength_tier && (
                  <span className="chip" style={{ borderColor: tint, color: tint }}
                        title="A distinct-PMID SUPPORT COUNT, not a quality judgement">
                    {e.strength_tier}
                  </span>
                )}
                {(e.model_systems ?? []).map((m) => <span key={m} className="chip">{m}</span>)}
                {/*

                  DIRECT vs SECOND-HAND. `provenance_tier` is PRIMARY / CITED_PROXY: whether the
                  citing paper asserts this itself or relays another paper's finding. Two edges
                  with identical provenance are NOT equally strong if one is a second-hand
                  citation, and the reader could not previously tell them apart.
                   `provenance` and `citation_context` are EXACT duplicates of this field
                  (lib/api.ts documents the measurement). Rendered ONCE, here.

*/}
                {e.provenance_tier && (
                  <span className="chip" style={{
                    fontSize: "var(--fs-xs)",
                    borderColor: e.provenance_tier === "PRIMARY" ? "var(--line-2)" : "var(--warn)",
                    color: e.provenance_tier === "PRIMARY" ? "var(--ink-3)" : "var(--warn)",
                  }} title={e.provenance_tier === "PRIMARY"
                    ? "The citing paper asserts this directly"
                    : "SECOND-HAND: the citing paper relays another paper's finding"}>
                    {e.provenance_tier === "PRIMARY" ? "direct" : "second-hand"}
                  </span>
                )}
                {/*
 CORROBORATION — how many independent papers carry this claim.
*/}
                {e.corroboration_tier && (
                  <span className="chip" style={{ fontSize: "var(--fs-xs)" }}
                        title={`Corroboration tier ${e.corroboration_tier}` +
                               (e.prov_confirmed != null && e.prov_total != null
                                 ? ` · ${e.prov_confirmed}/${e.prov_total} evidence rows confirmed in source`
                                 : "")}>
                    corroboration {e.corroboration_tier}
                  </span>
                )}
                {/*

                   `hedged` is deliberately not a chip. It is Measured to be the same row set as
                  `strength_tier === "hypothesis"`, which is already rendered above — lib/api.ts
                  states it outright: "the two carry one fact between them. Do not present them as
                  independent axes." A second chip would let a reader count one signal twice and
                  read an edge as doubly weak. The first draft of this drawer did exactly that.

*/}
                {/*

                   JOINED FROM `data/lane_precision.json`, not read off the relationship.
                  This used `e.lane_quality`, a property the LOADER stamps — and which only ever
                  covered the enzyme lane (13,573 of 81,424 rels = 16.7%). So a
                  `Microbe-PRODUCES->Metabolite` edge rendered "lane UNMEASURED" while the table has
                  held 96.1% (n=80, held-out expert) for that lane the whole time, and the dashboard
                  — which DID join the file — disagreed with this drawer about the same edge.
                  Operator-reported as "a lot of lane UNMEASURED". `/api/evidence` now performs the
                  same join, so both surfaces read one source.

                   Unmeasured is still shown, and still means something. After the fix 60.6% of
                  served edges carry a rate; the remainder is honest, and 99.0% of it is the three
                  `Microbe->Outcome` predicates — a lane admitted to production five days AFTER the
                  precision table was written and never audited. A null is never a good score, and
                  a sibling lane's number is never borrowed.

*/}
                {(!IS_PUBLIC || e.lane_precision) && (() => {
                  const lp = e.lane_precision;
                  if (!lp) {
                    return (
                      <span className="chip" style={{ fontSize: "var(--fs-xs)",
                                                      borderColor: "var(--warn)", color: "var(--warn)" }}
                            title={"No audit exists for this KIND of edge, so we cannot say how "
                                   + "often it is wrong. This is a gap in measurement, not a "
                                   + "judgement on this edge — and a rate is never borrowed from a "
                                   + "similar lane."}>
                        lane not yet audited
                      </span>
                    );
                  }
                  const ci = lp.ci95 ? ` [${lp.ci95[0]}–${lp.ci95[1]}]` : "";
                  return (
                    <span className="chip" style={{ fontSize: "var(--fs-xs)" }}
                          title={`${lp.display}: ${lp.precision_pct}%${ci} precision, n=${lp.n}.`
                                 + ` ${lp.instrument ?? ""}`.trimEnd()
                                 + (lp.measured ? ` Measured ${lp.measured}.` : "")}>
                      lane {lp.precision_pct}%
                      <span className="dim" style={{ marginLeft: 4 }}>n={lp.n}</span>
                    </span>
                  );
                })()}
                <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>
                  {pmids.length} PMID{pmids.length === 1 ? "" : "s"}
                </span>
              </div>}

              {receiptItems(sents.length, e.public_receipts)
                .filter(({ index }) => !guidedReceipts || guidedReceipts.get(e)?.has(index))
                .map(({ index: j, ...held }) => {
                  const receipt = e.public_receipts?.[j];
                  const receiptLabel = walkthroughSource && receipt ? walkthroughReceiptLabel(receipt) : null;
                  const s = receipt?.permission_status === "citation_only" || receiptLabel === "Indexed article title"
                    ? null : sents[j];
                  return (
                <figure key={j} data-surface="glass"
                        style={{ margin: "0 0 var(--s3)", padding: "var(--s3) var(--s4)",
                                 borderLeft: `3px solid ${tint}` }}>
                  {receiptLabel && <div className="ed-kicker" style={{ marginBottom: "var(--s2)" }}>{receiptLabel}</div>}
                  {s && <><div style={{ display: "flex", gap: "var(--s3)" }}>
                    <span aria-hidden="true" style={{
                      fontSize: 34, lineHeight: .82, color: tint, opacity: .5,
                      fontFamily: "Georgia, 'Times New Roman', serif", flex: "0 0 auto",
                      userSelect: "none",
                    }}>&ldquo;</span>
                    {/*

                       The verbatim span. `{s}` is the API's string, unmodified — no slice, no
                      ellipsis, no CSS truncation. `overflowWrap` only wraps long tokens; it never
                      removes characters. Do not add `text-overflow`, `line-clamp`, or `maxHeight`
                      here: the guarantee this whole project makes is that this text is checkable
                      against the cited paper.

*/}
                    <EvidenceQuote text={s} />
                  </div>

                  <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s2)",
                                alignItems: "center", marginTop: "var(--s3)" }}>
                    {provs[j] && (
                      <span className="chip" style={{
                        fontSize: "var(--fs-xs)",
                        borderColor: provs[j] === "CONFIRMED" ? "var(--pos)"
                                   : provs[j] === "NOT_FOUND" ? "var(--neg)" : "var(--line-2)",
                        color: provs[j] === "CONFIRMED" ? "var(--pos)"
                             : provs[j] === "NOT_FOUND" ? "var(--neg)" : "var(--ink-3)",
                      }} title={
                        provs[j] === "CONFIRMED"
                          ? "Found as a verbatim substring of the cited paper's local full text"
                          : provs[j] === "NOT_FOUND"
                            ? "Full text present, sentence absent"
                            : "No local full text for this PMID — fail-open, never forgery"
                      }>
                        {provs[j] === "CONFIRMED" ? "✓ confirmed in source"
                         : provs[j] === "NOT_FOUND" ? "✗ not found in source"
                         : "no full text — unverifiable"}
                      </span>
                    )}
                    {conds[j]?.trim() && (
                      <span className="chip mono" style={{
                        borderColor: "var(--accent)", color: "var(--accent)",
                        fontSize: "var(--fs-xs)", whiteSpace: "normal",
                      }} title="A verbatim span of the sentence above — never generated prose">
                        🔬 Condition: {conds[j]}
                      </span>
                    )}
                    {condKinds[j]?.trim() && (
                      <span className="chip dim mono" style={{ fontSize: "var(--fs-xs)" }}>
                        {condKinds[j]}
                      </span>
                    )}
                    {/*
 SUBSTRATE — what the reaction acted ON. Sparse (~5%) but it carries the
                        detail CONVERTS/CATALYZES otherwise drop (primary → secondary bile acid).
*/}
                    {substrates[j]?.trim() && (
                      <span className="chip mono" style={{ fontSize: "var(--fs-xs)",
                                                           whiteSpace: "normal" }}
                            title="The substrate this reaction acts on — a verbatim span of the sentence">
                        ⚗️ Substrate: {substrates[j]}
                      </span>
                    )}
{/*
  The sha-1 chip was removed from the sentence row (operator, 2026-08-17).
                      It rendered a truncated digest beside every quoted sentence, which is noise at
                      the exact place a reader is trying to read prose.
                       The receipt itself is untouched — `ev_sentence_sha1s` is still carried on
                      the edge, still returned by `/api/evidence`, and still what the construction-
                      time gate checks. This removes a DISPLAY, not a guarantee; anyone verifying a
                      sentence hash reads it from the API, which is where verification happens
                      anyway. Do not re-add it inline without a reason the reader would recognise.
*/}
                  </div>

                  </>}
                  {e.public_receipts?.[j] && <CitationAttribution citation={e.public_receipts[j]} held={{ index: j, ...held }} />}
                  {pmids[j] && (
                    <figcaption style={{ marginTop: "var(--s3)" }}>
                      <a href={`https://pubmed.ncbi.nlm.nih.gov/${pmids[j]}/`} target="_blank"
                         rel="noreferrer" className="btn mono" data-surface="glass"
                         style={{ textDecoration: "none", color: "var(--ink)",
                                  fontSize: "var(--fs-xs)", padding: "5px 11px",
                                  borderRadius: 999, gap: 6 }}>
                        📄 PubMed: {pmids[j]} ↗
                      </a>
                    </figcaption>
                  )}
                </figure>
              ); })}

              {!walkthroughSource && pmids.length > sents.length && (
                <div className="dim" style={{ fontSize: "var(--fs-xs)" }}>
                  Further cited PMIDs: <span className="mono">{pmids.slice(sents.length).join(", ")}</span>
                </div>
              )}

              {/*

                BUILD PROVENANCE. 100% populated on every served relationship and, until now,
                served to nobody. "Which build produced this claim?" was answerable only by
                reading the repo. Rendered dim and last because it is for a reviewer auditing
                reproducibility, not for a clinician reading the mechanism.

*/}
              {!walkthroughSource && (vocabs.length > 0 || gates.length > 0 || runs.length > 0) && (
                <details style={{ marginTop: "var(--s3)" }}>
                  <summary className="dim" style={{ fontSize: "var(--fs-xs)", cursor: "pointer" }}>
                    Build provenance
                  </summary>
                  <dl className="mono" style={{
                    display: "grid", gridTemplateColumns: "auto 1fr", gap: "2px var(--s3)",
                    margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)", color: "var(--ink-3)",
                  }}>
                    {vocabs.length > 0 && (<><dt className="dim">vocabulary</dt><dd style={{ margin: 0 }}>{vocabs.join(", ")}</dd></>)}
                    {gates.length > 0 && (<><dt className="dim">gate stack</dt><dd style={{ margin: 0 }}>{gates.join(", ")}</dd></>)}
                    {runs.length > 0 && (<><dt className="dim">run</dt><dd style={{ margin: 0 }}>{runs.join(", ")}</dd></>)}
                    {/*
 `citation_context` is NOT listed here: it duplicates `provenance_tier`,
                        already rendered as the direct / second-hand chip above.
*/}
                  </dl>
                </details>
              )}
            </section>
          );
        })}
      </div>
    </aside>
  );
}
