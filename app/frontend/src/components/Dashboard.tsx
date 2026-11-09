import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { ASK_ENABLED } from "../lib/publicFeatures";
import type { FullLink, FullNode, LiteraturePayload } from "../lib/api";
import { CompositionPanel } from "./CompositionPanel";
import { CoveragePanel } from "./CoveragePanel";
import { EvidencePanel } from "./EvidencePanel";
import { ConflictsPanel } from "./ConflictsPanel";
import { LiteraturePanel } from "./LiteraturePanel";
import type { Filters } from "./Sidebar";

/*
 * The dashboard shell — tabs, the dock, and the one shared fetch. Nothing else.
 *  Reduced to a shell on 2026-08-18. This file held all five tab bodies in 405 lines: three chart
 * layouts, two fetch effects, a removed drill-down and the aggregation wiring for all of them. Each
 * tab reads a DISJOINT slice — `lib/eda` aggregations for composition and coverage,
 * `/api/dashboard/graph_profile` plus `/api/stats` for evidence, `/api/ask/conflicts` for
 * disagreement, `/api/dashboard/literature` for the corpus — so the seam already existed and this
 * split follows it rather than inventing one. Each panel can now be read whole.
 *  It profiles the graph currently in memory, not the whole payload. `nodes`/`links` arrive
 * already filtered, lifted straight out of `FullGraph`'s own render memo — so the canvas and this
 * panel read ONE filtered set and cannot disagree about what is loaded. Change a filter and every
 * number moves with it. Deriving the set twice would be two code paths that drift.
 *  The panels that do **NOT** Follow the filters are labelled at the point of display — the
 * provenance census, the lane precision join and the corpus funnel are all whole-graph. Silently
 * mixing a filtered chart with a global statistic is precisely the frame error this project keeps a
 * protocol about, so those carry a  marker and say "whole graph" in their own copy.
 *  Camera movement is scoped to one surface. The 2026-08-07 rule was "no camera movement from the
 * dashboard"; it was relaxed on 2026-08-17 for the entity lists, where "show me where this sits" is
 * the obvious next question. Lane and class charts still only write `filters`. That split is
 * deliberate — it stops the panel yanking the view out from under someone who is reading it.

*/

type Tab = "composition" | "entities" | "evidence" | "conflicts" | "literature";

/*
 *  Tab names are the reader's question, not the build's noun. "Composition",
 * "Evidence quality" and "Trust & coverage" describe what the panel IS to someone who built it. A
 * person opening this dashboard has a question, and the label should be that question.
 *  "How well supported" AND "How far to trust it" are now one tab (2026-08-18, operator). They
 * were two answers to one question — "should I believe this" — and splitting them meant the
 * strongest verified number and the caveat that qualifies it were never on screen together.

*/
const TABS: { id: Tab; label: string }[] = [
  { id: "composition", label: "What's in here" },
  { id: "entities", label: "Best covered" },
  { id: "evidence", label: "Evidence & trust" },
  { id: "conflicts", label: "Where studies disagree" },
  { id: "literature", label: "Where this comes from" },
];

/*
 *  `EntityDetail` was removed here on 2026-08-17, and it is recorded rather than silently deleted
 * because the removal is a CONSEQUENCE, not a cleanup.
 * It was the in-panel entity drill-down — class, lanes, edge types, and a CURIE link out to
 * identifiers.org — opened by clicking a row in "Best covered". That click now leaves the panel and
 * component became unreachable: correct code that nothing calls, which is the declared-not-wired
 * shape this repository has recorded seven times and gates on in `scripts/wiring_sweep.py`.
 *  What went with it, stated rather than glossed: the dashboard offers no CURIE lookup. The
 * capability is not lost from the PRODUCT — clicking the node in 3D opens `EntityCard`, which
 * carries the same identifier link, and `verify_a.mjs` still asserts that path. It is lost from
 * this panel.

*/

export function Dashboard(props: {
  nodes: FullNode[];
  links: FullLink[];
  totalNodes: number;
  totalLinks: number;
  filters: Filters;
  setFilters: (f: Filters) => void;
  /*
* Leave the dashboard and light this entity on the 3D canvas.
*/
  onFocusEntity?: (id: string) => void;
  onClose: () => void;
}) {
  const { nodes, links, totalNodes, totalLinks, filters, setFilters, onFocusEntity,
          onClose } = props;
  const [tab, setTab] = useState<Tab>("composition");

  /*
   * One fetch, two readers — the corpus tiles on "What's in here" and every chart on "Where this
   * comes from". Owned here so the two cannot show different numbers while one is still in flight,
   * and so the endpoint is hit once per dashboard open rather than once per tab.
   * Fired on MOUNT rather than on first visit to either tab: it is a small JSON plus one `count(p)`
   * Cypher, and the composition tab — which is the tab the dashboard opens on — needs it
   * immediately. A lazy fetch would make the default view pop two tiles in after the fact.

*/
  const [lit, setLit] = useState<LiteraturePayload | null>(null);
  const [litErr, setLitErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api.literature()
      .then((r) => live && setLit(r))
      .catch((e) => live && setLitErr(String(e)));
    return () => { live = false; };
  }, []);

  return (
    /*
  The overlay is translucent so the glass has something to blur.
     * This was `background: var(--bg)` — fully opaque — which meant every `data-surface="glass"`
     * panel inside was blurring a flat colour. The tokens applied, the borders and translucency
     * rendered, but the effect read as plain cards because there was nothing behind them. The 3D
     * canvas showing through at low contrast is what makes it legible AS glass, and it also keeps
     * the graph present rather than replaced while you read its profile.
     *  Docked and resizable, not full-screen (operator, 2026-08-17). This was `inset: 0` — it
     * covered the entire canvas, so clicking a node or an edge opened the entity card and the
     * evidence drawer UNDERNEATH it and they were simply invisible. It now docks right on
     * `--dash-w`, exactly as the Ask panel docks on `--ask-w`, and App offsets the card and the
     * drawer by whichever is open. Width lives in a CSS variable rather than React state for the
     * reason the Ask panel already records: three readers (this panel, the card, the drawer) must
     * move together, and a state copy in one of them drifts from the other two.
*/
    <aside className="fade-in" style={{
      position: "absolute", top: 0, right: 0, bottom: 0, width: "var(--dash-w)", maxWidth: "100%", zIndex: 20,
      background: "color-mix(in srgb, var(--bg) 92%, transparent)",
      borderLeft: "1px solid var(--line)",
      backdropFilter: "blur(6px)", WebkitBackdropFilter: "blur(6px)",
      display: "flex", flexDirection: "column",
    }} data-testid="dashboard">
      {/*
 Drag handle. Mirrors the Ask panel's, including the sign of the drag: the panel is docked
          right, so its LEFT edge moving left widens it.
*/}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the Dashboard"
        title="Drag to resize · double-click to reset"
        onPointerDown={(e) => {
          e.preventDefault();
          (e.target as HTMLElement).setPointerCapture(e.pointerId);
          const startX = e.clientX;
          const vw = document.documentElement.getBoundingClientRect().width;
          const cur = parseFloat(getComputedStyle(document.documentElement)
            .getPropertyValue("--dash-w")) || vw * 0.68;
          const onMove = (ev: PointerEvent) => {
            const next = Math.min(Math.max(cur + (startX - ev.clientX), 380), vw * 0.95);
            document.documentElement.style.setProperty("--dash-w", `${Math.round(next)}px`);
          };
          const onUp = () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
          };
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        }}
        onDoubleClick={() => document.documentElement.style.removeProperty("--dash-w")}
        style={{
          position: "absolute", left: -3, top: 0, bottom: 0, width: 7,
          cursor: "col-resize", zIndex: 21, touchAction: "none",
        }}
      />
      <header style={{
        display: "flex", alignItems: "center", gap: "var(--s3)", flexWrap: "wrap",
        padding: "var(--s3) var(--s4)", borderBottom: "1px solid var(--line)",
      }}>
        <strong style={{ fontSize: "var(--fs-lg)" }}>Dashboard</strong>
        <div style={{ display: "flex", gap: "var(--s1)", flexWrap: "wrap" }} role="tablist">
          {TABS.map((t) => (
            <button key={t.id} className="btn" role="tab" aria-selected={tab === t.id}
                    aria-pressed={tab === t.id} disabled={!ASK_ENABLED && t.id === "conflicts"}
                    title={!ASK_ENABLED && t.id === "conflicts" ? "Unavailable in this browsing-only instance" : undefined}
                    onClick={() => setTab(t.id)}>{t.label}</button>
          ))}
        </div>
        {/*
 The x/y counts chip was removed 2026-08-07 (operator). The same numbers are already in
            the header's own node/edge chips and in the Composition stat tiles, so it was a third
            copy competing with both.
*/}
        <button className="btn" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
      </header>

      <div style={{ flex: 1, overflow: "auto", padding: "var(--s4)" }}>
        <div style={{ maxWidth: 1100, margin: "0 auto", display: "grid", gap: "var(--s4)" }}>

          {tab === "composition" && (
            <CompositionPanel
              nodes={nodes} links={links}
              totalNodes={totalNodes} totalLinks={totalLinks}
              filters={filters} setFilters={setFilters}
              corpus={lit ? { harvested: lit.harvested_total ?? null,
                              papers: lit.graph?.papers ?? null,
                              domains: lit.domains ?? null } : null}
            />
          )}

          {tab === "entities" && (
            <CoveragePanel nodes={nodes} links={links} onFocusEntity={onFocusEntity} />
          )}

          {tab === "evidence" && <EvidencePanel links={links} />}

          {ASK_ENABLED && tab === "conflicts" && <ConflictsPanel />}

          {tab === "literature" && <LiteraturePanel data={lit} err={litErr} />}
        </div>
      </div>
    </aside>
  );
}
