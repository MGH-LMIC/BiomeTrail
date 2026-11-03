import type { LiteraturePayload } from "../lib/api";
import { Panel, StatTile } from "./charts";
import { AreaTrend, Funnel, Sparkline } from "./charts.trend";

/*
 * "where this comes from" — the harvested corpus behind the graph.
 *  This panel describes the **INPUT CORPUS**, not the served graph, and every chart on it says so.
 * That is not caution for its own sake — it is the one thing a reader can get wrong here, and the
 * error would be invisible. The harvest curves are count-only esearch measurements over PubMed; the
 * graph is what survived extraction and gating. They are different instruments over different
 * populations, and the funnel is the only place the two legitimately meet.
 *  The per-domain split cannot be carried to the graph-cited papers, and this is a property of
 * The data, not a feature that was skipped. The production harvest ran as a SINGLE UNION esearch —
 * `microbiome AND (axis1 OR ... OR axis8) NOT(...)` — so it returned the union idlist only, and
 * every record stores the whole union string as its `query`.
 * Per-axis attribution was never recorded. Verified on the artifact: one distinct query string
 * across all records. So "which domain did this graph edge come from" has no answer in local data,
 * and no chart here pretends otherwise.
 *  And the domains are drawn as small multiples, never stacked. The eight axes OVERLAP — a paper
 * matching three domains is counted in three curves — so sum-of-axes (297,402) exceeds the union
 * (237,666) by a factor of 1.25. A stacked area would therefore draw a total that does not exist,
 * and it would look exactly like a correct stacked area. Each domain gets its own baseline and
 * nothing is summed. See `charts.trend.tsx`, which records the same constraint at the primitive.

*/

/*
* Display names for the eight harvest axes. Keyed on the artifact's own axis ids so a renamed or
 *  added axis falls back to its raw id rather than disappearing from the grid.
*/
const NICE: Record<string, string> = {
  pharmacomicrobiomics: "Pharmacomicrobiomics",
  immune: "Immune",
  metabolic: "Metabolic",
  gut_brain: "Gut–brain",
  trace_mineral: "Trace mineral",
  vitamin_hormone_repro: "Vitamin / hormone / repro",
  cardiovascular: "Cardiovascular",
  pufa_lipid: "PUFA / lipid",
};

const fmt = (n: number) => n.toLocaleString();

/*
 *  PURE PRESENTATION — the fetch lives in `Dashboard`, not here.
 * Two tabs read this endpoint: the corpus tiles in "What's in here" and every chart on this panel.
 * Fetching in both would issue the same request twice and let the two surfaces disagree while one
 * of them was still in flight. One owner, one payload, passed down.

*/
export function LiteraturePanel({ data: d, err }: {
  data: LiteraturePayload | null;
  err: string | null;
}) {
  if (err) {
    return <Panel kicker="provenance of the corpus" title="Where this comes from">
      <div style={{ color: "var(--neg)" }}>{err}</div>
    </Panel>;
  }
  if (!d) {
    return <Panel kicker="provenance of the corpus" title="Where this comes from">
      <div className="skel" style={{ height: 200 }} />
    </Panel>;
  }

  const papers = d.graph?.papers ?? 0;

  //   `available: false` is a normal state, not an error — the harvest artifact lives under
  //  `artifacts/`, which the deployment sync excludes by default. The graph-side count still works,
  //  so the panel degrades to what it can honestly show rather than rendering broken charts.
  if (!d.available || !d.harvest) {
    return (
      <Panel kicker="where the papers come from" title="Where this comes from"
             lede="The harvest measurement is not present on this host, so only the graph-side count
                   is available.">
        <StatTile label="papers cited in the graph" value={papers}
                  sub="live count of Paper nodes" />
        <p className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s3)",
                                    marginBottom: 0 }}>
          {d.error ?? "artifacts/axis_yield_by_year.json is not present."} Regenerate it with{" "}
          <code>scripts/eda_axis_by_year.py</code>, or ship it with the deployment.
        </p>
      </Panel>
    );
  }

  const h = d.harvest;
  const harvested = d.harvested_total ?? 0;
  const axes = h.meta.axis_order_by_total.filter((a) => h.per_axis[a]);
  const sumAxes = Object.values(h.axis_totals).reduce((a, b) => a + b, 0);
  const unionTotal = h.union.reduce((a, b) => a + b, 0);
  const overlap = unionTotal > 0 ? sumAxes / unionTotal : 0;

  //  The full realized corpus by year — a genuine non-overlapping total, so it earns the one area
  //  chart. `ondisk_all_years` reaches back to 1935; the per-axis window starts at 1990.
  const allYears = h.ondisk_all_years ?? {};
  const yearKeys = Object.keys(allYears).map(Number).sort((a, b) => a - b);
  const areaLabels = yearKeys.length ? yearKeys : h.years;
  const areaValues = yearKeys.length ? yearKeys.map((y) => allYears[String(y)] ?? 0) : h.ondisk_total;

  //  Shared peak across the eight tiles, so the small multiples are comparable in MAGNITUDE — the
  //  question the grid is asking is "which domain is biggest", not "which grew fastest".
  const sharedPeak = Math.max(1, ...axes.flatMap((a) => h.per_axis[a] ?? []));

  return (
    <div style={{ display: "grid", gap: "var(--s4)" }}>
      <div style={{ display: "grid", gap: "var(--s3)",
                    gridTemplateColumns: "repeat(auto-fit, minmax(165px, 1fr))" }}>
        <StatTile label="papers harvested" value={harvested}
                  sub={`${areaLabels[0]}–${areaLabels[areaLabels.length - 1]}, realized on disk`} />
        <StatTile label="papers cited in the graph" value={papers} accent="var(--pos)"
                  sub={harvested ? `${((100 * papers) / harvested).toFixed(1)}% of the harvest`
                                 : undefined} />
        <StatTile label="query domains" value={d.domains ?? axes.length}
                  sub="overlapping, not a partition" />
        <StatTile label="with MeSH terms" value={d.graph?.with_mesh ?? 0}
                  sub="of the cited papers" />
      </div>

      <Panel
        kicker="harvest → graph"
        title="How much of the corpus produced evidence"
        lede={"Two counts from two different instruments: a harvest count, and a live count of "
              + "Paper nodes. The drop between them is NOT waste — most harvested papers contain "
              + "no extractable typed relation, which is the expected outcome of a precision-gated "
              + "pipeline. Neither number is meaningful on its own."}
      >
        <Funnel stages={[
          { key: "papers harvested from PubMed", n: harvested,
            sub: "the realized on-disk corpus Stage-A ran on" },
          { key: "papers carrying at least one served edge", n: papers,
            sub: "live count of (:Paper) nodes in the graph" },
        ]} />
      </Panel>

      <Panel
        kicker={`${areaLabels[0]}–${areaLabels[areaLabels.length - 1]}`}
        title="The corpus over time"
        lede={"Papers per publication year in the harvested corpus. This is the realized on-disk "
              + "total — one non-overlapping quantity, which is why it can be drawn as a single "
              + "curve at all."}
      >
        <AreaTrend labels={areaLabels} values={areaValues}
                   incompleteFrom={Math.max(0, areaValues.length - 2)} valueLabel="papers" />
        <p className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s3)",
                                    marginBottom: 0, lineHeight: 1.6 }}>
          ⚠️ The final year is <b>incomplete</b> — {h.meta.recent_year_note}
        </p>
      </Panel>

      <Panel
        kicker={`${axes.length} query domains · ${h.years[0]}–${h.years[h.years.length - 1]}`}
        title="What the harvest was looking for"
        lede={"One curve per domain query, each on its own baseline and sharing a vertical scale so "
              + "their sizes are comparable. These are per-domain literature VOLUME in PubMed — "
              + "they describe the SEARCH, not the graph."}
      >
        <div style={{ display: "grid", gap: "var(--s3)",
                      gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))" }}>
          {axes.map((a) => (
            <Sparkline key={a} label={NICE[a] ?? a} values={h.per_axis[a] ?? []}
                       total={h.axis_totals[a] ?? 0} sharedPeak={sharedPeak}
                       labels={h.years} />
          ))}
        </div>

        {/*
 ── the three caveats, on the panel ─────────────────────────────────────────────────
          * Not a footnote and not a tooltip. Each one can make a reader wrong on its own, and the
          * first is the reason these are eight separate tiles instead of one stacked area.
*/}
        <div className="card" style={{ marginTop: "var(--s4)", padding: "var(--s3)",
                                       borderColor: "var(--warn)" }}>
          <div className="lbl" style={{ color: "var(--warn)" }}>How to read these curves</div>
          <ul className="muted" style={{ margin: "var(--s2) 0 0", paddingLeft: "var(--s4)",
                                         fontSize: "var(--fs-sm)", lineHeight: 1.65 }}>
            <li>
              <b>The domains overlap — never add them up.</b> A paper matching three domains is
              counted in three curves, so the eight totals sum to {fmt(sumAxes)} against a union of
              only {fmt(unionTotal)} — a factor of {overlap.toFixed(2)}×. That is why these are
              eight separate charts and not one stack: a stacked height would be a total that does
              not exist.
            </li>
            <li>
              <b>Recent years are incomplete.</b> PubMed indexing lags, and the current year is
              partial — the fall at the right-hand end is an artefact of when this was measured,
              not a decline in the literature.
            </li>
            <li>
              <b>These describe the search, not the graph.</b> The harvest ran as one union query,
              so which domain any individual paper came from was never recorded and cannot be
              recovered. There is deliberately no per-domain breakdown of the {fmt(papers)} papers
              that reached the graph — that number does not exist.
            </li>
          </ul>
          <p className="dim" style={{ margin: "var(--s3) 0 0", fontSize: "var(--fs-xs)",
                                      lineHeight: 1.55 }}>
            Basis: {h.meta.basis}. {h.meta.ondisk_note} Source: <code>{d.source}</code>.
          </p>
        </div>
      </Panel>
    </div>
  );
}
