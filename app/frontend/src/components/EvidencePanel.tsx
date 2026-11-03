import { useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";
import type { FullLink, GraphPrecision, GraphProfilePayload } from "../lib/api";
import { provenanceSplit, studyModelSplit, supportHistogram } from "../lib/eda";
import { IS_PUBLIC } from "../lib/audience";
import { DotPlot, Histogram, Panel, SplitBar, StatTile } from "./charts";
import type { DotRow } from "./charts";

/*
 * "EVIDENCE & TRUST" — how much to believe what is on screen.
 *  This is the merge of two tabs ("How well supported" + "How far to trust it"), AT OPERATOR
 * Request, and the ruling that shaped it was specific: *lead with the strengths, keep the caveats.*
 * So the ORDER changed and the CONTENT did not shrink.
 *  What was not done, and why it would have been the wrong reading of "show only the greatest
 * sides". Deleting the weak panels — the single-paper histogram, the unmeasured-lane disclosure —
 * was considered and rejected, because those are the two numbers that make the strong ones
 * credible. `TrustPanel`'s own header recorded the precedent: the first draft of
 * `data/lane_precision.json` assigned a pooled "mechanistic" figure to lanes that were never in any
 * expert sitting, and the resulting coverage number was a flattering, wrong 92.9%. Corrected, it
 * was 57.1%, and the largest lane in the graph turned out to have no measurement at all. Showing
 * that IS the product. A dashboard that hides its own gaps is not a trust surface, it is marketing
 * — and this project's governance treats a denominator that excludes the alternative as a frame
 * error, not a presentation choice.
 *  Every number is server-computed over the live graph, none authored here. Operator constraint,
 * verbatim: *"make sure it can be changed as we update the served graphs — it should be linked or
 * centralized to the graph being served."* Re-load the graph and this tab describes the new graph.
 *  Precision is the one field cypher cannot produce. It comes from a BLIND audit and is JOINED
 * onto the live lane counts server-side from `data/lane_precision.json`. A lane with no entry reads
 * UNMEASURED rather than inheriting a sibling's number.

*/

type Precision = GraphPrecision;
type Profile = GraphProfilePayload;
type Census = {
  rels?: number; rels_any_confirmed_pct?: number; confirmed_pct_of_evidence_rows?: number;
  unverifiable?: number; not_found?: number; total?: number;
};

const fmt = (n: number) => n.toLocaleString();

/*
* Green ≥90, amber ≥75, red below. Grey = NO MEASUREMENT, which is not the same as bad — a status
 *  hue must never imply a verdict the audit did not make. Every row prints its number beside the
 *  mark, so the colour is never the only carrier.
*/
function tint(p: number | null): string {
  if (p == null) return "#64748b";
  if (p >= 90) return "#22c55e";
  if (p >= 75) return "#eab308";
  return "#f87171";
}

function Buckets({ rows, order }: { rows: { bucket: string; n: number }[]; order: string[] }) {
  const total = rows.reduce((s, r) => s + r.n, 0) || 1;
  const by = new Map(rows.map((r) => [r.bucket, r.n]));
  return (
    <div style={{ display: "grid", gap: 8 }}>
      {order.filter((b) => by.has(b)).map((b) => {
        const n = by.get(b) || 0;
        return (
          <div key={b} data-testid="evidence-bucket" data-bar-key={b} data-bar-n={n}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12,
                          color: "var(--ink-2)", marginBottom: 3 }}>
              <span>{b} sentence{b === "1" ? "" : "s"}</span>
              <span className="mono" style={{ fontVariantNumeric: "tabular-nums" }}>
                {fmt(n)} · {((100 * n) / total).toFixed(1)}%
              </span>
            </div>
            <div style={{ height: 6, background: "var(--panel-2)", borderRadius: 3,
                          overflow: "hidden" }}>
              <div style={{ width: `${(100 * n) / total}%`, height: "100%",
                            background: "var(--accent)" }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function EvidencePanel({ links }: { links: FullLink[] }) {
  const [d, setD] = useState<Profile | null>(null);
  const [census, setCensus] = useState<Census | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const support = useMemo(() => supportHistogram(links), [links]);
  const prov = useMemo(() => provenanceSplit(links), [links]);
  const study = useMemo(() => studyModelSplit(links), [links]);
  const permissions = IS_PUBLIC ? api.publicMetadata()?.permissions ?? null : null;

  useEffect(() => {
    let live = true;
    api.graphProfile()
      .then((j) => live && setD(j))
      .catch((e) => live && setErr(String(e)));
    api.stats()
      .then((s: any) => live && setCensus(s.provenance ?? null))
      .catch(() => live && setCensus(null));
    return () => { live = false; };
  }, []);

  /*
   *  The client-side panels do not wait on the server fetch, and that is a fix, not an
   * optimisation.
   * This component first read `if (!d) return <>Profiling the served graph…</>` — one early return
   * gating EVERYTHING on `/api/dashboard/graph_profile`, which runs a dozen Cypher aggregates over
   * 162,159 edges and is the slowest request the dashboard makes. But the corroboration histogram
   * and the provenance split are computed from `links` already in memory: they need no network at
   * all, and before the merge they painted instantly on their own tab.
   * Blocking them behind the profile made a tab that used to be immediate feel broken for seconds,
   * and it was caught by `verify_a.mjs` failing on zero histogram bars — the panel was still
   * showing a loading line where the chart should have been. A merge must not make a surface slower
   * than the two it replaced.
   * So each section now owns its own readiness: server sections render a skeleton, local sections
   * render immediately.

*/
  if (err) return <div style={{ fontSize: 13, color: "var(--ink-2)" }}>Could not load — {err}</div>;

  const measured = (d?.lanes ?? []).filter((l) => l.precision);
  const unmeasured = (d?.lanes ?? []).filter((l) => !l.precision).sort((a, b) => b.edges - a.edges);
  const best = [...measured].sort(
    (a, b) => b.precision!.precision_pct - a.precision!.precision_pct)[0];

  /*
   *  One row per audit, not one row per lane — and this is a correctness fix, not tidying.
   * `graph_profile` returns one row per LANE, and several lanes legitimately share a SINGLE
   * measurement: `Microbe-POSITIVELY_ASSOCIATED_WITH->Outcome`,
   * `Microbe-NEGATIVELY_ASSOCIATED_WITH->Outcome` and `Microbe-ASSOCIATED_WITH->Outcome` all join to
   * the same audit, displayed as "Microbe -> Outcome". Keying the plot on `display` therefore drew
   * 90.7% three times, 87.1% three times and 89.7% three times.
   * That is not a cosmetic duplicate. Three identical dots read as three INDEPENDENT measurements
   * agreeing — the visual signature of corroboration — when it is one sample of n=200 shown thrice.
   * Manufacturing apparent replication out of a rendering detail is exactly the frame error this
   * project keeps a protocol about, and it also collided React keys.
   * Grouped on the audit's own identity (display + n + source), the row states what is true: one
   * measurement, the lanes it covers, and their combined edge count.

*/
  const byAudit = new Map<string, { p: Precision; lanes: string[]; edges: number }>();
  for (const l of measured) {
    const p = l.precision!;
    const id = `${p.display || l.lane}|${p.n}|${p.source ?? ""}`;
    const cur = byAudit.get(id);
    if (cur) { cur.lanes.push(l.lane); cur.edges += l.edges; }
    else byAudit.set(id, { p, lanes: [l.lane], edges: l.edges });
  }

  const dotRows: DotRow[] = [...byAudit.values()]
    .sort((a, b) => b.p.precision_pct - a.p.precision_pct)
    .map((g) => ({
      key: g.p.display || g.lanes[0],
      value: g.p.precision_pct,
      ci: g.p.ci95,
      n: g.p.n,
      color: tint(g.p.precision_pct),
      meta: `${fmt(g.edges)} edges`
          + (g.lanes.length > 1 ? ` across ${g.lanes.length} lanes` : ""),
      //  The defect narrative is audit working detail (pattern codes, item ids); the public site
      //  shows the measured precision, interval and n only.
      note: !IS_PUBLIC && g.p.dominant_defect ? `dominant defect — ${g.p.dominant_defect}` : undefined,
    }));

  return (
    <div style={{ display: "grid", gap: "var(--s4)" }}>
      {/*
 ── 1 · what is actually verified ────────────────────────────────────────────────────
        * The strongest true claims, first, because they are the ones a reader needs in order to
        * weigh everything below. Each carries its denominator inline — a bare percentage with no
        * denominator is a reporting failure this project has recorded more than once.
*/}
      <Panel
        kicker="verified against the source papers"
        title="What we can actually stand behind"
        lede={"CONFIRMED means the stored sentence was found as a VERBATIM SUBSTRING of the cited "
              + "paper's local full text — a machine check against the paper itself, not a "
              + "judgement. Computed server-side over the whole served graph, so these do not "
              + "follow the sidebar filters."}
      >
        <div style={{ display: "grid", gap: "var(--s3)",
                      gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))" }}>
          {census?.rels_any_confirmed_pct != null && (
            <StatTile label="relationships with a confirmed sentence"
                      value={`${census.rels_any_confirmed_pct}%`} accent="var(--pos)"
                      sub={`of ${fmt(census.rels ?? 0)} carrying checkable evidence`} />
          )}
          {census?.confirmed_pct_of_evidence_rows != null && (
            <StatTile label="evidence rows confirmed"
                      value={`${census.confirmed_pct_of_evidence_rows}%`} accent="var(--pos)"
                      sub={`per-sentence, over ${fmt(census.total ?? 0)} rows`} />
          )}
          {d && (
            <StatTile label="edges in an audited lane" value={`${d.coverage.pct}%`}
                      accent={d.coverage.pct >= 90 ? "var(--pos)" : undefined}
                      sub={`${fmt(d.coverage.edges_with_precision)} of `
                         + `${fmt(d.coverage.edges_total)} served`} />
          )}
          {best && (
            <StatTile label="best-measured lane" value={`${best.precision!.precision_pct}%`}
                      accent="var(--pos)"
                      sub={`${best.precision!.display || best.lane} · n=${best.precision!.n}`} />
          )}
        </div>
        {/*
  The fail-open rule is stated where the number is, not in a footnote — it is the
            difference between "we checked and it was wrong" and "we could not check".
*/}
        <p className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s3)",
                                    marginBottom: 0, lineHeight: 1.6 }}>
          UNVERIFIABLE means no local full text exists for that PMID
          {census?.unverifiable != null && <> — {fmt(census.unverifiable)} rows</>}. Those
          <strong> fail open</strong>: they are never counted as confirmed and never treated as
          forgery.
          {census?.not_found === 0 && <> Zero rows were checked and <em>not found</em> in their
            cited paper.</>}
        </p>
      </Panel>

      {/*
 ── 1b · study model and source text ──────────────────────────────────────────────────
        * Study model follows the filters (it is computed from `links`); the quotation split is a
        * whole-release count from the catalog and says so.
*/}
      <Panel kicker={`study model · ${fmt(links.length)} edges in view`}
             title="What kind of study stands behind an edge"
             lede={"Each edge is counted once, by the most human-proximal study type among its "
                   + "supporting papers (MeSH). Tags are a union over all of an edge's papers: "
                   + "\u201chuman\u201d means at least one supporting paper is a human study, not that "
                   + "every cited sentence describes people."}>
        <SplitBar total={links.length} parts={[
          { label: "includes human or clinical-trial papers", n: study.human, color: "var(--pos)" },
          { label: "in vivo animal only", n: study.animal, color: "var(--accent)" },
          { label: "in vitro only", n: study.in_vitro, color: "var(--warn)" },
          { label: "not indexed by MeSH", n: study.not_indexed, color: "var(--line-2)" },
        ]} />
      </Panel>
      {permissions && (
        <Panel kicker="source text · cited sentences in this release" title="How much of the evidence can be quoted"
               lede={"Every relationship cites its PMID. A cited sentence is quoted verbatim where "
                     + "the source licence permits; otherwise it is cited and its text withheld. "
                     + "Counts cover the citations this release keeps (up to 25 per relationship)."}>
          <SplitBar total={permissions.permitted_quotes + permissions.citation_only} parts={[
            { label: "quoted verbatim", n: permissions.permitted_quotes, color: "var(--pos)" },
            { label: "cited, text withheld", n: permissions.citation_only, color: "var(--line-2)" },
          ]} />
        </Panel>
      )}

      {/*
 ── 2 · precision by lane ──────────────────────────────────────────────────────────────
*/}
      <Panel
        kicker={d ? `${d.coverage.pct}% of edges sit in a measured lane` : "profiling the graph…"}
        title="How much to trust each kind of claim"
        lede={"Precision is measured by BLIND audit on a sample, never computed from the graph. The "
              + "bar behind each dot is the Wilson 95% interval — a rate without one is not a "
              + "measurement, and a 90% on n=200 is a different finding from a 90% on n=10."}
      >
        {!d ? <div className="skel" style={{ height: 180 }} /> : (
        <DotPlot group="precision" rows={dotRows}
                 emptyNote="No lane in this graph carries a precision audit yet." />)}

        {unmeasured.length > 0 && (
          <div style={{ marginTop: "var(--s4)", paddingTop: "var(--s4)",
                        borderTop: "1px solid var(--line)" }}>
            <div className="ed-kicker">
              unmeasured — {fmt(unmeasured.reduce((s, l) => s + l.edges, 0))} edges
            </div>
            <p className="dim" style={{ fontSize: "var(--fs-xs)", margin: "var(--s1) 0 var(--s2)",
                                        lineHeight: 1.6 }}>
              These lanes serve answers today with no precision estimate. That is a gap in the
              MEASUREMENT, not evidence that they are wrong — and the largest one is the best next
              audit target. It is shown rather than hidden because a lane silently inheriting a
              sibling's rate is exactly the error this panel was corrected for.
            </p>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {unmeasured.map((l) => (
                <span key={l.lane} className="chip" data-testid="unmeasured-lane"
                      title={`${fmt(l.edges)} edges, no audit`}>
                  {l.lane} <span style={{ opacity: 0.6 }}>{fmt(l.edges)}</span>
                </span>
              ))}
            </div>
          </div>
        )}
      </Panel>

      {/*
 ── 3 · CORROBORATION — the honest weak spot, kept ────────────────────────────────────
*/}
      <Panel
        kicker="corroboration"
        title="How many papers stand behind an edge"
        lede={"Distinct-PMID support per edge, over the current filter. Most edges rest on a single "
              + "paper — that is a support COUNT, not a judgement on the evidence, and it is the "
              + "single most important caveat on this graph."}
      >
        <Histogram rows={support} total={links.length} />
        <p className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s3)",
                                    marginBottom: 0 }}>
          Use <b>minimum corroboration</b> in the sidebar to keep only multi-paper edges.
        </p>
      </Panel>

      <Panel kicker="evidence depth · whole graph" title="How many sentences stand behind an edge"
             lede={"An edge supported by one sentence and one supported by eleven are different "
                   + "claims. Support depth is not precision, but it is the cheapest signal of how "
                   + "much independent text agrees."}>
        {d ? <Buckets rows={d.evidence_depth} order={["1", "2-3", "4-10", "11+"]} />
           : <div className="skel" style={{ height: 110 }} />}
      </Panel>

      {/*
 ── 4 · CITATION PROVENANCE ───────────────────────────────────────────────────────────
*/}
      <Panel
        kicker="citation provenance"
        title="Does the citing paper assert it, or cite someone else?"
        lede={"primary = the cited paper states the claim itself. cited_proxy = it attributes the "
              + "claim to another work, so the sentence is a restatement rather than a finding."}
      >
        <SplitBar total={links.length} parts={[
          { label: "primary", n: prov.primary, color: "var(--pos)" },
          { label: "cited_proxy", n: prov.cited_proxy, color: "var(--warn)" },
          { label: "other", n: prov.other, color: "var(--ink-3)" },
        ]} />
      </Panel>

      {/*
 ── 5 · SCOPE DISCLOSURE ──────────────────────────────────────────────────────────────
*/}
      <Panel kicker={d ? `${fmt(d.corpus.papers)} papers · ${fmt(d.corpus.with_mesh)} with MeSH`
                       : "corpus scope"}
             title="What the underlying literature is about"
             lede={"Scope disclosure, not a result. If the corpus is mostly mouse and E. coli, an "
                   + "answer about human physiology is an extrapolation the graph cannot flag for "
                   + "you."}>
        {d ? (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {d.corpus.top_mesh.map((m) => (
              <span key={m.term} className="chip">
                {m.term} <span style={{ opacity: 0.6 }}>{fmt(m.n)}</span>
              </span>
            ))}
          </div>
        ) : <div className="skel" style={{ height: 60 }} />}
      </Panel>
    </div>
  );
}
