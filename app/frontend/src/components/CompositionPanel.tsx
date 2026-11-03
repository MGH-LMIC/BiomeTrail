import { useMemo } from "react";
import type { FullLink, FullNode } from "../lib/api";
import { CLASS_COLOR } from "../lib/spine";
import type { SpineClass } from "../lib/spine";
import { classStats, edgeTypeStats, laneStats } from "../lib/eda";
import { BarList, Donut, Panel, StatTile, Treemap } from "./charts";
import type { BarRow } from "./charts";
import type { Filters } from "./Sidebar";

/*
 * "what's in here" — the composition of the graph currently loaded.
 * Extracted from `Dashboard.tsx` on 2026-08-18, when that file held five unrelated tab bodies in one
 * 405-line component. Each tab reads a disjoint slice of data; splitting on that seam means this
 * file can be read whole and changed without touching the other four.
 *  Three different chart forms, and the assignment is by data shape, not for variety.
 * ends up with a pie of ranked data. Each form here is the one that reads best for its question:
 *   · lanes      -> RANKED BARS. The ordering IS the question ("where is the evidence dense").
 *   · classes    -> DONUT. A closed set that sums to the whole; part-to-whole at a glance.
 *   · edge types -> TREEMAP. Fifteen categories with a long tail; area shows the tail in one block
 *                   where fifteen bars would be a scroll.

*/

/*
 * Tier hues for lane bars and treemap cells.
 *  The treemap is coloured by tier, not by edge type, and that is deliberate. Fifteen categorical
 * hues is past the point where adjacent classes blur, and shading each cell darker-where-bigger
 * would double-encode area as colour — the chart already shows magnitude by area, so the colour
 * channel is free to carry something the geometry cannot. `mechanistic` vs `association` is the
 * distinction the whole product is organised around, so that is what it carries: two classes, both
 * in the legend.

*/
export const TIER_COLOR: Record<string, string> = {
  mechanistic: "#4cc2f5",
  association: "#8a5cf6",
  mixed: "#f87171",
  unknown: "#64748b",
};

const fmt = (n: number) => n.toLocaleString();

export function CompositionPanel(props: {
  nodes: FullNode[];
  links: FullLink[];
  totalNodes: number;
  totalLinks: number;
  filters: Filters;
  setFilters: (f: Filters) => void;
  /*
* Live corpus counts, when the literature endpoint has resolved. Null until then, and null
   *  FOREVER on a host without the harvest artifact — the tiles degrade rather than block.
*/
  corpus: { harvested: number | null; papers: number | null; domains: number | null } | null;
}) {
  const { nodes, links, totalNodes, totalLinks, filters, setFilters, corpus } = props;

  const lanes = useMemo(() => laneStats(links), [links]);
  const classes = useMemo(() => classStats(nodes), [nodes]);
  const types = useMemo(() => edgeTypeStats(links), [links]);

  const laneRows: BarRow[] = lanes.map((l) => ({
    key: l.lane, n: l.n, color: TIER_COLOR[l.tier] ?? TIER_COLOR.unknown,
  }));
  const classRows: BarRow[] = classes.map((c) => ({
    key: c.cls, n: c.n, color: CLASS_COLOR[c.cls as SpineClass] ?? CLASS_COLOR.Unknown,
  }));

  //  Tier for an edge type, so the treemap can colour by it. An edge type appearing under BOTH tiers
  //  is reported as `mixed` rather than silently taking whichever was seen first — a structural
  //  assumption that stops holding should become visible, which is the same rule `laneStats` applies.
  const typeTier = useMemo(() => {
    const seen = new Map<string, Set<string>>();
    for (const l of links) {
      const t = l.edge_type;
      if (!t) continue;
      if (!seen.has(t)) seen.set(t, new Set());
      if (l.tier) seen.get(t)!.add(l.tier);
    }
    return seen;
  }, [links]);

  const typeRows: BarRow[] = types.map((t) => {
    const s = typeTier.get(t.edge_type);
    const tier = !s || s.size === 0 ? "unknown" : s.size === 1 ? [...s][0] : "mixed";
    return { key: t.edge_type, n: t.n, color: TIER_COLOR[tier] ?? TIER_COLOR.unknown };
  });
  const tiersPresent = [...new Set(typeRows.map((r) => r.color))];

  return (
    <>
      <div style={{ display: "grid", gap: "var(--s3)",
                    gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))" }}>
        <StatTile label="nodes in view" value={nodes.length} sub={`of ${fmt(totalNodes)} loaded`} />
        <StatTile label="edges in view" value={links.length} sub={`of ${fmt(totalLinks)} loaded`} />
        <StatTile label="lanes present" value={lanes.length} sub="microbe→host interface" />
        <StatTile label="kinds of entity" value={classes.length} sub="layers in use" />
        {/*
  The corpus tiles are whole-graph and say so. Everything above follows the sidebar
            filters; these two do not, and mixing a filtered chart with a global statistic without
            labelling it is the frame error this project keeps a protocol about.
*/}
        {corpus?.papers != null && (
          <StatTile label="🌐 papers cited" value={corpus.papers}
                    sub="whole graph — not the filter" />
        )}
        {corpus?.harvested != null && corpus.domains != null && (
          <StatTile label="🌐 papers harvested" value={corpus.harvested}
                    sub={`across ${corpus.domains} query domains — see "Where this comes from"`} />
        )}
      </div>

      {/*
        * The removal's reasoning is recorded rather than deleted, because it was not wrong: "lane"
        * IS extraction-pipeline vocabulary and names a build partition. What it missed is that the
        * partition happens to answer a question readers do have — which layer connects to which,
        * and how much evidence sits on each pairing.
        *  `laneRows` was computed and never rendered between those two dates — a dead variable
        * `tsc` cannot see, which made five `verify_a.mjs` assertions fail against a product defect
        * nobody had noticed. That is the declared-not-wired shape this repo tracks.
*/}
      <Panel
        kicker="layer to layer"
        title="Which connections carry the evidence"
        lede={"Each row is one pair of layers and how many edges join them. This is where the graph "
              + "is dense and where it is thin — the microbe→outcome row is the direct-association "
              + "traffic the 3D view sweeps around the outside."}
      >
        <BarList group="lane" rows={laneRows} total={links.length} maxRows={14}
                 activeKey={filters.lane === "all" ? null : filters.lane}
                 /*
  Writes the lane and nothing else. A first pass also forced `tier: "all"`,
                    reasoning that an association lane would be empty under `tier=mechanistic`. That
                    case cannot occur: `laneStats` is computed from the FILTERED links, so every row
                    shown is already inside the current tier and clicking it can only narrow. The
                    extra write silently widened the canvas past what the bar represented — and
                    `verify_a.mjs` caught it by running its remaining checks on the wrong graph.
*/
                 onPick={(lane) => setFilters({
                   ...filters, lane: filters.lane === lane ? "all" : lane,
                 })} />
      </Panel>

      <Panel
        kicker="spine layers"
        title="What's on the map"
        lede={"Height in the 3D view is causal layer, and this is how many nodes sit on each plane. "
              + "There is no class filter on the graph, so this profiles rather than narrows the "
              + "canvas. Colours are the same ones the 3D view uses."}
      >
        <Donut group="class" rows={classRows} total={nodes.length} centerLabel="nodes in view" />
      </Panel>

      <Panel kicker="relations" title="Edge types"
             lede={"The typed predicate on each edge. Area is share of the filtered view; colour is "
                   + "the tier, so the mechanistic interior separates from the association traffic "
                   + "at a glance."}>
        <Treemap group="edgeType" rows={typeRows} total={links.length} />
        <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s3)", marginTop: "var(--s3)" }}>
          {Object.entries(TIER_COLOR)
            .filter(([, c]) => tiersPresent.includes(c))
            .map(([tier, c]) => (
              <span key={tier} style={{ display: "inline-flex", alignItems: "center", gap: 5,
                                        fontSize: "var(--fs-xs)" }}>
                <span style={{ width: 8, height: 8, borderRadius: 2, background: c,
                               flex: "0 0 8px" }} />
                <span className="muted">{tier}</span>
              </span>
            ))}
        </div>
      </Panel>
    </>
  );
}
