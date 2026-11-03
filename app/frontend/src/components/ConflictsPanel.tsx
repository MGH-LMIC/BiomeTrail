import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { ConflictOutcomesPayload, ConflictsPayload } from "../lib/api";
import { POLARITY_COLOR } from "../lib/spine";
import { DivergingBars, Panel, StatTile } from "./charts";
import { CitationAttribution } from "./EvidenceDrawer";

/*
 * "where studies disagree" — the conditional-truth surface.
 *  It is descriptive. Nothing is resolved, voted on, ranked away or dropped.
 * In biology opposing reports are frequently CONTEXT-DEPENDENT TRUTHS rather than errors — "A
 * activates B in normoxia but inhibits B in hypoxia". A surface that resolved them by majority
 * would permanently destroy real conditional mechanism, and measured on this project's own data one
 * of three `butyrate POSITIVELY_ASSOCIATED_WITH CRC` edges was a genuine conditional truth being
 * counted as a polarity error. Both sides are drawn at full weight, always.
 *  What changed from the ranked bar list, and why it is more than cosmetic.
 * The previous panel drew one bar per outcome, length = number of entities in conflict. That is
 * VOLUME only, and volume cannot distinguish an outcome the literature is evenly torn over from one
 * where the evidence leans heavily one way and a minority dissents. Those are different findings
 * and they were rendered identically. Measured on the served graph the day this was built:
 * `diarrhea` runs 79% positive while `depression` runs 43% — a real, legible difference that the
 * old chart erased.
 *  The balance is not a verdict. A wing being longer means more SUPPORT was recorded on that
 * side, which is a count of papers, not a finding about which side is right. The lede says so, and
 * that sentence is load-bearing rather than decorative.

*/

const fmt = (n: number) => n.toLocaleString();

export function ConflictsPanel() {
  const [conf, setConf] = useState<ConflictOutcomesPayload | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  /*
* Drill-downs are cached per outcome — reopening a row must not re-charge a query the panel
   *  already ran, and collapsing is not a reason to forget.
*/
  const [detail, setDetail] = useState<Record<string, ConflictsPayload | "loading" | "error">>({});

  useEffect(() => {
    let live = true;
    api.askConflictOutcomes(20)
      .then((d) => live && setConf(d))
      .catch((e) => live && setErr(String(e)));
    return () => { live = false; };
  }, []);

  function toggle(outcome: string) {
    if (open === outcome) { setOpen(null); return; }
    setOpen(outcome);
    if (detail[outcome]) return;
    setDetail((d) => ({ ...d, [outcome]: "loading" }));
    api.askConflicts(outcome, 12)
      .then((r) => setDetail((d) => ({ ...d, [outcome]: r })))
      .catch(() => setDetail((d) => ({ ...d, [outcome]: "error" })));
  }

  if (err) {
    return <Panel kicker="conditional truth" title="Where studies disagree">
      <div style={{ color: "var(--neg)" }}>{err}</div>
    </Panel>;
  }
  if (!conf) {
    return <Panel kicker="conditional truth" title="Where studies disagree">
      <div className="skel" style={{ height: 200 }} />
    </Panel>;
  }

  const items = conf.items;
  //   Fall back when the split is absent. A rebuilt bundle can meet a backend that predates
  //  `positive_support` — the server reads `dist/` from disk, so the frontend goes live on build
  //  while the Python only updates on restart. Without this the wings would both render at zero and
  //  the panel would look empty rather than degraded.
  const hasSplit = items.some((i) => i.positive_support != null || i.negative_support != null);
  const totalEntities = items.reduce((a, i) => a + i.conflicting, 0);
  const totalSupport = items.reduce((a, i) => a + (i.total_support || 0), 0);
  const evenest = hasSplit
    ? [...items].filter((i) => (i.positive_support ?? 0) + (i.negative_support ?? 0) > 0)
        .sort((a, b) =>
          Math.abs(0.5 - (a.positive_support ?? 0) / ((a.positive_support ?? 0) + (a.negative_support ?? 0)))
          - Math.abs(0.5 - (b.positive_support ?? 0) / ((b.positive_support ?? 0) + (b.negative_support ?? 0))))[0]
    : null;

  return (
    <div style={{ display: "grid", gap: "var(--s4)" }}>
      <div style={{ display: "grid", gap: "var(--s3)",
                    gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))" }}>
        <StatTile label="outcomes shown" value={items.length} sub="ranked by entities in conflict" />
        <StatTile label="entities in conflict" value={totalEntities}
                  sub="carrying evidence both ways" />
        <StatTile label="supporting papers" value={totalSupport} sub="across both sides" />
        {evenest && (
          <StatTile label="most evenly split" value={evenest.outcome}
                    sub={`${evenest.positive_support ?? 0} positive vs `
                       + `${evenest.negative_support ?? 0} negative`} />
        )}
      </div>

      <Panel
        kicker="conditional truth"
        title="Where the literature pulls both ways"
        lede={"Ranked by how many entities carry opposing evidence — never by which side is right. "
              + "Each row splits that outcome's support into the two directions, so an evenly torn "
              + "literature looks different from a lopsided one. A longer wing means more papers "
              + "were recorded on that side; it is not a ruling. Click a row for the entities and "
              + "the sentences behind both sides."}
      >
        {hasSplit ? (
          <DivergingBars
            group="conflict"
            rows={items.map((i) => ({
              key: i.outcome,
              left: i.negative_support ?? 0,
              right: i.positive_support ?? 0,
              note: `${i.conflicting} entities in conflict`,
            }))}
            leftLabel="negatively associated"
            rightLabel="positively associated"
            leftColor={POLARITY_COLOR.negative}
            rightColor={POLARITY_COLOR.positive}
            expandedKey={open}
            onToggle={toggle}
            renderExpanded={(outcome) => <Detail state={detail[outcome]} />}
            emptyNote="No contradicted outcomes returned."
          />
        ) : (
          //  Degraded, and it says so rather than drawing empty wings.
          <div>
            <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--warn)",
                                           marginBottom: "var(--s3)" }}>
              <span className="muted" style={{ fontSize: "var(--fs-sm)" }}>
                This backend predates the positive/negative split, so the balance cannot be drawn.
                Restart the API to enable it. Volume is shown instead.
              </span>
            </div>
            <div style={{ display: "grid", gap: 4 }}>
              {items.map((i) => (
                <div key={i.outcome} style={{ display: "flex", gap: "var(--s2)",
                                              alignItems: "baseline" }}>
                  <span style={{ flex: 1 }}>{i.outcome}</span>
                  <span className="mono dim">{i.conflicting} entities</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {/*
 The classification caveat travels with the chart, not in a footnote.
*/}
        {!conf.condition_available && (
          <p className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s4)",
                                      marginBottom: 0, lineHeight: 1.6 }}>
            This build carries no verbatim <code>condition</code> spans, so the
            CONDITIONAL-vs-UNRESOLVED classification is deliberately <b>not claimed</b> — on this
            graph it would return UNRESOLVED for every pair by construction, which is a confident
            meaningless zero.
          </p>
        )}
      </Panel>
    </div>
  );
}

/*
* The entities behind one outcome, with the cited sentence on BOTH sides.
*/
function Detail({ state }: { state: ConflictsPayload | "loading" | "error" | undefined }) {
  if (!state || state === "loading") return <div className="skel" style={{ height: 90 }} />;
  if (state === "error") {
    return <div style={{ color: "var(--neg)", fontSize: "var(--fs-sm)" }}>
      Could not load the conflicting entities for this outcome.
    </div>;
  }
  if (!state.items.length) {
    return <div className="dim" style={{ fontSize: "var(--fs-sm)" }}>
      No opposing evidence recorded for this outcome.
    </div>;
  }

  return (
    <div style={{ display: "grid", gap: "var(--s3)" }}>
      <div className="dim" style={{ fontSize: "var(--fs-xs)" }}>
        {state.n} entit{state.n === 1 ? "y" : "ies"} carry opposing evidence
        {state.items.length < state.n && <> · showing the first {state.items.length}</>}
      </div>
      {state.items.map((it) => (
        <div key={it.entity} data-testid="conflict-entity"
             style={{ padding: "var(--s2) var(--s3)", borderRadius: "var(--r2)",
                      background: "var(--panel-2)", border: "1px solid var(--glass-line)" }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)",
                        flexWrap: "wrap" }}>
            <strong style={{ fontSize: "var(--fs-md)" }}>{it.entity}</strong>
            <span className="mono dim" style={{ fontSize: "var(--fs-xs)" }}>{it.entity_id}</span>
            <span className="chip">{it.entity_class}</span>
            <span className="chip" style={{ marginLeft: "auto", color: POLARITY_COLOR.negative,
                                            borderColor: POLARITY_COLOR.negative }}>
              ◀ negative {it.negative.support}
            </span>
            <span className="chip" style={{ color: POLARITY_COLOR.positive,
                                            borderColor: POLARITY_COLOR.positive }}>
              positive {it.positive.support} ▶
            </span>
          </div>
          {/*
 Both sides side by side, each with its own cited sentence — the whole point of the
              drill-down is that the reader can check the claim rather than take the count.
*/}
          <div style={{ display: "grid", gap: "var(--s3)",
                        gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
                        marginTop: "var(--s2)" }}>
            {([["negative", it.negative, POLARITY_COLOR.negative],
               ["positive", it.positive, POLARITY_COLOR.positive]] as const).map(([side, hop, c]) => (
              <div key={side} style={{ borderLeft: `3px solid ${c}`, paddingLeft: "var(--s3)" }}>
                <div style={{ display: "flex", gap: "var(--s2)", alignItems: "baseline",
                              flexWrap: "wrap" }}>
                  <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)" }}>
                    {hop.edge_type}
                  </span>
                  {hop.pmid ? (
                    <a href={`https://pubmed.ncbi.nlm.nih.gov/${hop.pmid}/`} target="_blank"
                       rel="noreferrer" className="mono"
                       style={{ color: "var(--accent)", textDecoration: "none",
                                fontSize: "var(--fs-xs)" }}>PMID {hop.pmid}</a>
                  ) : (
                    <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>no citation stored</span>
                  )}
                  {hop.n_pmids > 1 && <span className="chip">{hop.n_pmids} {hop.n_pmids_scope === "retained" ? "retained citations" : "papers"}</span>}
                </div>
                {hop.sentence && (
                  <blockquote style={{ margin: "var(--s1) 0 0", color: "var(--ink-2)",
                                       fontSize: "var(--fs-sm)", lineHeight: 1.5 }}>
                    {hop.sentence}
                  </blockquote>
                )}
                {hop.public_receipt && <CitationAttribution citation={hop.public_receipt} />}
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
