import { useMemo, useState } from "react";
import { api } from "../lib/api";
import type { FullLink, FullNode } from "../lib/api";
import { CLASS_COLOR, LAYER_ORDER } from "../lib/spine";
import type { SpineClass } from "../lib/spine";
import { entityCoverage } from "../lib/eda";
import type { EntityCoverage } from "../lib/eda";
import { Panel, StatTile } from "./charts";

/*
 * "BEST COVERED" — where this graph actually has evidence, as ONE explorable surface.
 *  This replaces nine stacked top-8 lists, and the old shape had a structural blind spot rather
 * Than a cosmetic one.
 * The previous panel rendered one `BarList` per lane, each showing that lane's top 8 by within-lane
 * degree. Within-lane ranking is correct and is KEPT (`topEntitiesByLane` still exists and still
 * says why) — global degree would show the same handful of metabolite hubs in all nine lanes. But
 * an entity that is moderately connected across SIX lanes appears in the top-8 of none of them, so
 * it was invisible no matter how many rows each list was given. That entity — broad rather than
 * deep — is exactly what "where is this graph strongest" is asking about.
 * So the axes become explicit: DEPTH (degree) against BREADTH (lanes spanned), one mark per entity,
 * with a ranked table underneath for the values. Two questions that were previously unanswerable
 * become the two axes of the same picture.
 *  Clicking still leaves the panel and flies the 3D CAMERA — the contract set on 2026-08-17,
 * scoped to this list. The lane and class bars elsewhere still only write filters.

*/

/*
* Marks drawn in the scatter. Bounded because this renders every entity in the filtered view and
 *  the full graph carries 16,509 — beyond a few hundred marks the plot is ink, not information.
 *   The cap is disclosed on the panel, never applied silently: a truncated view that does not say
 *  so reads as "this is everything".
*/
const SCATTER_CAP = 400;
const PAGE = 25;

const fmt = (n: number) => n.toLocaleString();

/*
* Log scale, because degree spans 1 to ~1,300 in one view. On a linear axis that is one dot at the
 *  top and an unreadable smear along the bottom. Ticks are labelled in real units, so the reader is
 *  never asked to interpret a logarithm.
*/
const ly = (v: number) => Math.log10(Math.max(1, v));

export function CoveragePanel(props: {
  nodes: FullNode[];
  links: FullLink[];
  onFocusEntity?: (id: string) => void;
}) {
  const { nodes, links, onFocusEntity } = props;
  const [q, setQ] = useState("");
  const [cls, setCls] = useState<string>("all");
  const [sort, setSort] = useState<"degree" | "lanes">("degree");
  const [shown, setShown] = useState(PAGE);

  const all = useMemo(() => entityCoverage(links, nodes), [links, nodes]);

  const classesPresent = useMemo(() => {
    const s = new Set(all.map((e) => e.cls));
    return LAYER_ORDER.filter((c) => s.has(c)).concat(s.has("Unknown") ? [] : []);
  }, [all]);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const rows = all.filter((e) =>
      (cls === "all" || e.cls === cls) && (!needle || api.displayName(e.id).toLowerCase().includes(needle)));
    return sort === "lanes"
      ? [...rows].sort((a, b) => b.lanes - a.lanes || b.degree - a.degree || a.id.localeCompare(b.id))
      : rows;                                   //  `entityCoverage` already sorts by degree desc
  }, [all, q, cls, sort]);

  const maxLanes = Math.max(1, ...all.map((e) => e.lanes));
  const maxDeg = Math.max(1, ...all.map((e) => e.degree));
  const marks = filtered.slice(0, SCATTER_CAP);
  const broadest = useMemo(
    () => [...all].sort((a, b) => b.lanes - a.lanes || b.degree - a.degree)[0], [all]);

  //  Log ticks in real units — 1, 10, 100, ... up to the observed maximum.
  const yTicks: number[] = [];
  for (let p = 0; Math.pow(10, p) <= maxDeg * 1.05; p++) yTicks.push(Math.pow(10, p));

  return (
    <>
      <div style={{ display: "grid", gap: "var(--s3)",
                    gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))" }}>
        <StatTile label="entities in view" value={all.length} sub="every node carrying an edge" />
        <StatTile label="deepest" value={all[0] ? api.displayName(all[0].id) : "—"}
                  sub={all[0] ? `${fmt(all[0].degree)} edges touch it` : undefined} />
        <StatTile label="broadest" value={broadest ? api.displayName(broadest.id) : "—"}
                  sub={broadest ? `spans ${broadest.lanes} of ${maxLanes} lanes` : undefined} />
        <StatTile label="span ≥ 3 lanes"
                  value={all.filter((e) => e.lanes >= 3).length}
                  sub="the cross-layer entities" />
      </div>

      <Panel
        kicker="depth against breadth"
        title="Where this graph is strongest"
        lede={"Each mark is one entity. Right means it appears in more lanes; up means more edges "
              + "touch it — a log scale, because degree runs from 1 to over a thousand. The "
              + "interesting entities are top-right: well evidenced AND spanning layers. Click one "
              + "to find it on the 3D canvas."}
      >
        {/*
  The marks are positioned divs, not svg circles, and that is a bug fix.
          * This was an SVG with `preserveAspectRatio="none"` so the plot could fill any panel
          * width. That works for rectangles and lines; it does NOT work for circles. A 100x62
          * viewBox stretched into a ~1000x300 box scales x and y by different factors, so every
          * `<circle>` rendered as a visibly squashed ELLIPSE — caught by screenshotting the panel,
          * not by any assertion, because the marks were present, positioned correctly and the
          * wrong shape.
          * Percentage-positioned divs are the house primitive here anyway (`BarList` and `DotPlot`
          * both use them, for the reason recorded in `charts.tsx`), and they buy two more things: a
          * mark stays perfectly round at any width, and the hit target can be padded well beyond
          * the 7px dot instead of demanding a dead-centre landing.
*/}
        <div style={{ position: "relative", height: 300, marginLeft: 34 }}>
          {/*
 Recessive solid hairlines. Never dashed — a dashed grid reads as a threshold.
*/}
          {yTicks.map((t) => {
            const pctY = 100 - (ly(t) / ly(maxDeg)) * 100;
            return (
              <div key={t} aria-hidden="true" style={{
                position: "absolute", left: 0, right: 0, top: `${pctY}%`, height: 1,
                background: "var(--line)",
              }}>
                <span className="mono dim" style={{ position: "absolute", left: -34, top: -7,
                                                    fontSize: 9,
                                                    fontVariantNumeric: "tabular-nums" }}>
                  {fmt(t)}
                </span>
              </div>
            );
          })}
          {marks.map((e, i) => {
            const x = ((e.lanes - 1) / Math.max(1, maxLanes - 1)) * 100;
            const y = 100 - (ly(e.degree) / ly(maxDeg)) * 100;
            //  Deterministic jitter: `lanes` is a small integer, so without it every mark in a
            //  column would sit on one x and the cloud would read as a set of vertical bars.
            //  Derived from the id so it is STABLE across re-renders — a random offset would make
            //  the same entity jump on every filter change.
            const j = ((e.id.charCodeAt(0) + e.id.length * 7 + i) % 11 - 5) * 0.9;
            return (
              <button
                key={e.id}
                onClick={() => onFocusEntity?.(e.id)}
                disabled={!onFocusEntity}
                title={`${api.displayName(e.id)} — ${e.cls} · ${fmt(e.degree)} edges · ${e.lanes} lane`
                     + `${e.lanes === 1 ? "" : "s"}`}
                data-testid="coverage-mark" data-bar-key={e.id} data-bar-n={e.degree}
                data-x={x.toFixed(2)} data-y={y.toFixed(2)}
                style={{
                  position: "absolute",
                  left: `${Math.max(0, Math.min(100, x + j))}%`, top: `${y}%`,
                  //  The BUTTON is the hit target and is far bigger than the dot it draws; the dot
                  //  itself is the ::before-style inner span below.
                  width: 18, height: 18, margin: "-9px 0 0 -9px",
                  padding: 0, border: 0, background: "transparent", borderRadius: 18,
                  display: "grid", placeItems: "center",
                  cursor: onFocusEntity ? "pointer" : "default",
                }}
              >
                <span aria-hidden="true" style={{
                  width: 7, height: 7, borderRadius: 7, opacity: 0.8,
                  background: CLASS_COLOR[e.cls as SpineClass] ?? CLASS_COLOR.Unknown,
                }} />
              </button>
            );
          })}
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 2 }}>
          <span className="mono dim" style={{ fontSize: 10 }}>1 lane</span>
          <span className="dim" style={{ fontSize: 10 }}>lanes spanned →</span>
          <span className="mono dim" style={{ fontSize: 10 }}>{maxLanes} lanes</span>
        </div>
        <div className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: "var(--s2)" }}>
          Vertical axis is <b>edges touching the entity</b>, log-scaled and labelled in real counts.
          {filtered.length > SCATTER_CAP && (
            <> Showing the <b>{SCATTER_CAP}</b> highest-degree of {fmt(filtered.length)} entities —
              the rest are in the table below, which is searchable.</>
          )}
        </div>
        {/*
 Identity is never colour-alone: the legend names every class, and the table repeats the
            class on each row. Required here — the class palette's Receptor/Transporter pair sits
            below the normal-vision separation floor and those two classes are adjacent.
*/}
        <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s3)", marginTop: "var(--s3)" }}>
          {classesPresent.map((c) => (
            <span key={c} style={{ display: "inline-flex", alignItems: "center", gap: 5,
                                   fontSize: "var(--fs-xs)" }}>
              <span style={{ width: 8, height: 8, borderRadius: 8, flex: "0 0 8px",
                             background: CLASS_COLOR[c as SpineClass] }} />
              <span className="muted">{c}</span>
            </span>
          ))}
        </div>
      </Panel>

      <Panel
        kicker={`${fmt(filtered.length)} entities match`}
        title="Every entity, searchable"
        lede={"The same data as a list. `edges` counts every edge touching the entity across all "
              + "lanes; the strip shows how those edges split between them."}
        right={
          <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center",
                        flexWrap: "wrap", justifyContent: "flex-end" }}>
            <input className="field" placeholder="Search entities…" value={q}
                   aria-label="Search entities"
                   onChange={(e) => { setQ(e.target.value); setShown(PAGE); }}
                   style={{ width: 170 }} />
            <select className="field" value={cls} aria-label="Filter by class"
                    onChange={(e) => { setCls(e.target.value); setShown(PAGE); }}>
              <option value="all">all classes</option>
              {classesPresent.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
            <select className="field" value={sort} aria-label="Sort by"
                    onChange={(e) => setSort(e.target.value as "degree" | "lanes")}>
              <option value="degree">most edges</option>
              <option value="lanes">most lanes</option>
            </select>
          </div>
        }
      >
        {filtered.length === 0 ? (
          <div className="dim" style={{ fontSize: "var(--fs-sm)" }}>
            No entity matches that search in the current view.
          </div>
        ) : (
          <>
            <div style={{ display: "grid", gap: 2 }}>
              {filtered.slice(0, shown).map((e) => (
                <Row key={e.id} e={e} maxDeg={maxDeg} onPick={onFocusEntity} />
              ))}
            </div>
            {shown < filtered.length && (
              <button className="btn" style={{ marginTop: "var(--s3)" }}
                      onClick={() => setShown((s) => s + PAGE * 2)}>
                Show {Math.min(PAGE * 2, filtered.length - shown)} more
                <span className="dim"> · {fmt(filtered.length - shown)} remaining</span>
              </button>
            )}
          </>
        )}
      </Panel>
    </>
  );
}

/*
* One entity: identity, depth, and how its edges split across lanes.
*/
function Row({ e, maxDeg, onPick }: {
  e: EntityCoverage; maxDeg: number; onPick?: (id: string) => void;
}) {
  const color = CLASS_COLOR[e.cls as SpineClass] ?? CLASS_COLOR.Unknown;
  return (
    <button
      onClick={onPick ? () => onPick(e.id) : undefined}
      disabled={!onPick}
      className={onPick ? "row-hover" : undefined}
      data-testid="coverage-row" data-bar-key={e.id} data-bar-n={e.degree}
      title={onPick ? `Find ${api.displayName(e.id)} on the 3D canvas` : api.displayName(e.id)}
      style={{
        display: "block", width: "100%", textAlign: "left", border: 0, background: "transparent",
        padding: "4px 6px", borderRadius: "var(--r1)", color: "inherit", font: "inherit",
        cursor: onPick ? "pointer" : "default",
      }}
    >
      <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)" }}>
        <span aria-hidden="true" style={{ width: 8, height: 8, borderRadius: 8, flex: "0 0 8px",
                                          background: color, transform: "translateY(-1px)" }} />
        <span style={{ flex: 1, minWidth: 0, fontSize: "var(--fs-sm)", overflow: "hidden",
                       textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{api.displayName(e.id)}</span>
        <span className="chip" style={{ flex: "0 0 auto" }}>{e.cls}</span>
        <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)",
                                        fontVariantNumeric: "tabular-nums" }}>
          {fmt(e.degree)}
        </span>
        <span className="mono dim" style={{ fontSize: "var(--fs-xs)", width: 54,
                                            textAlign: "right",
                                            fontVariantNumeric: "tabular-nums" }}>
          {e.lanes} lane{e.lanes === 1 ? "" : "s"}
        </span>
      </div>
      {/*
 The participation strip — one segment per lane, width proportional to that lane's share of
          this entity's edges. It answers "is this entity broad or deep" without a second chart, and
          a 2px surface gap keeps adjacent segments from reading as one.
*/}
      <div style={{ display: "flex", height: 4, marginTop: 3, gap: 2,
                    width: `${Math.max(6, (100 * e.degree) / maxDeg)}%` }}>
        {e.perLane.map((p) => (
          <span key={p.lane} title={`${p.lane}: ${fmt(p.n)}`}
                style={{ flex: p.n, background: color, opacity: 0.34 + 0.66 * (p.n / e.degree),
                         borderRadius: 2, minWidth: 2 }} />
        ))}
      </div>
    </button>
  );
}
