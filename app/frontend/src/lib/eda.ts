import type { FullLink, FullNode } from "./api";

/*
 * PURE AGGREGATION over the graph the browser currently holds.
 * Every function here takes the ALREADY-FILTERED arrays lifted out of `FullGraph`, never the raw
 * payload. That is deliberate: the canvas and the dashboard must read ONE filtered set, because
 * deriving it twice is two code paths that drift, and a dashboard that disagrees with the canvas
 * about what is loaded is worse than no dashboard.
 * No React, no DOM, no fetch — so it is unit-testable without a browser.
 * Output ordering is deterministic everywhere (count descending, ties broken alphabetically) so the
 * tests can assert on it and the UI does not reshuffle between renders.

*/

/*
 *  Resolve a link endpoint defensively. This is not defensive programming for its own sake.
 * `react-force-graph` MUTATES the link objects it is handed: after the first render `link.source`
 * is no longer the string id, it is the NODE OBJECT (`FullGraph.tsx:90-95`; d3-force-3d resolves an
 * endpoint only when it is not already an object). Any aggregation keyed on the raw value therefore
 * produces OBJECT keys on every re-filter and counts nothing — while the chart still renders, just
 * empty. That failure is invisible to a screenshot, which is why it is pinned by a test.

*/
export function endId(v: unknown): string {
  if (v == null) return "";
  return typeof v === "object" ? String((v as { id?: unknown }).id ?? "") : String(v);
}

/*
* count → rows, sorted count-descending then key-ascending.
*/
export function countBy<T>(rows: T[], key: (r: T) => string | null): { key: string; n: number }[] {
  const m = new Map<string, number>();
  for (const r of rows) {
    const k = key(r);
    if (k == null || k === "") continue;
    m.set(k, (m.get(k) ?? 0) + 1);
  }
  return [...m.entries()]
    .map(([key, n]) => ({ key, n }))
    .sort((a, b) => b.n - a.n || a.key.localeCompare(b.key));
}

/*
 * Links per lane, with that lane's tier.
 * Measured 2026-08-07: all 9 lanes are SINGLE-tier — `tier` is a pure function of `lane`. So the
 * dashboard colours lane bars by tier rather than stacking them; a stacked bar would render nine
 * single-colour columns and imply a cross-tabulation that does not exist.
 * `"mixed"` is emitted if that ever stops being true, rather than silently reporting whichever tier
 * happened to be seen first. A structural assumption that changes should become visible, not hide.

*/
export function laneStats(links: FullLink[]): { lane: string; n: number; tier: string }[] {
  const n = new Map<string, number>();
  const tiers = new Map<string, Set<string>>();
  for (const l of links) {
    const lane = l.lane;
    if (!lane) continue;
    n.set(lane, (n.get(lane) ?? 0) + 1);
    if (!tiers.has(lane)) tiers.set(lane, new Set());
    if (l.tier) tiers.get(lane)!.add(l.tier);
  }
  return [...n.entries()]
    .map(([lane, count]) => {
      const t = tiers.get(lane)!;
      return { lane, n: count, tier: t.size === 1 ? [...t][0] : t.size === 0 ? "unknown" : "mixed" };
    })
    .sort((a, b) => b.n - a.n || a.lane.localeCompare(b.lane));
}

export function classStats(nodes: FullNode[]): { cls: string; n: number }[] {
  return countBy(nodes, (n) => n.node_class ?? null).map(({ key, n }) => ({ cls: key, n }));
}

export function edgeTypeStats(links: FullLink[]): { edge_type: string; n: number }[] {
  return countBy(links, (l) => l.edge_type ?? null).map(({ key, n }) => ({ edge_type: key, n }));
}

/*
 * Corroboration, bucketed.
 * Measured on the served graph: support=1 covers 64.1% of links and the maximum is 7,678, so a
 * linear histogram would be one spike and a flat tail. EVERY bucket is emitted even when empty —
 * a missing bucket and a zero bucket are different findings, and this project has a standing rule
 * about reporting zeros with their denominator rather than as absence.

*/
const SUPPORT_BUCKETS = ["1", "2", "3", "4", "5-9", "10-19", "20+"] as const;

function supportBucket(s: number): string {
  if (s <= 1) return "1";
  if (s === 2) return "2";
  if (s === 3) return "3";
  if (s === 4) return "4";
  if (s <= 9) return "5-9";
  if (s <= 19) return "10-19";
  return "20+";
}

export function supportHistogram(links: FullLink[]): { bucket: string; n: number }[] {
  const m = new Map<string, number>(SUPPORT_BUCKETS.map((b) => [b, 0]));
  for (const l of links) {
    const b = supportBucket(Number(l.support ?? 1) || 1);
    m.set(b, (m.get(b) ?? 0) + 1);
  }
  return SUPPORT_BUCKETS.map((bucket) => ({ bucket, n: m.get(bucket) ?? 0 }));
}

/*
* `primary` = the paper asserts it · `cited_proxy` = the paper cites another for it.
*/
export function provenanceSplit(
  links: FullLink[],
): { primary: number; cited_proxy: number; other: number } {
  const out = { primary: 0, cited_proxy: 0, other: 0 };
  for (const l of links) {
    const p = l.provenance;
    if (p === "primary") out.primary++;
    else if (p === "cited_proxy") out.cited_proxy++;
    else out.other++;
  }
  return out;
}

/*
* `hedged` marks a claim the source sentence itself stated tentatively.
*/
export function hedgedCount(links: FullLink[]): number {
  let n = 0;
  for (const l of links) if ((l as { hedged?: boolean }).hedged === true) n++;
  return n;
}

/*
 * Model-system tags.
 * `taggedLinks` is returned alongside the tag counts because it is the DENOMINATOR: the field is
 * populated on only 66.9% of links, and `"N/A"` is an explicit placeholder rather than a tag.
 * Reporting a tag percentage against all links would overstate every one of them.

*/
export function modelSystemStats(
  links: FullLink[],
): { tags: { tag: string; n: number }[]; taggedLinks: number } {
  const m = new Map<string, number>();
  let taggedLinks = 0;
  for (const l of links) {
    const tags = (l.model_systems ?? []).filter((t) => t && t !== "N/A");
    if (tags.length) taggedLinks++;
    for (const t of tags) m.set(t, (m.get(t) ?? 0) + 1);
  }
  return {
    tags: [...m.entries()]
      .map(([tag, n]) => ({ tag, n }))
      .sort((a, b) => b.n - a.n || a.tag.localeCompare(b.tag)),
    taggedLinks,
  };
}

/*
 * Study model of the papers behind each edge, as ONE exclusive class per edge so the parts sum to
 * the total: human (any Human or Clinical Trial tag) > in vivo animal only > in vitro only > not
 * indexed.  Tags are the union over every paper supporting the edge, so "human" means at least
 * one supporting paper is a human study, not that the edge was observed in people.

*/
export type StudyModelClass = "human" | "animal" | "in_vitro" | "not_indexed";
export function studyModelSplit(links: FullLink[]): Record<StudyModelClass, number> {
  const out: Record<StudyModelClass, number> = { human: 0, animal: 0, in_vitro: 0, not_indexed: 0 };
  for (const l of links) {
    const tags = new Set((l.model_systems ?? []).filter((t) => t && t !== "N/A"));
    if (tags.has("Human") || tags.has("Clinical Trial")) out.human++;
    else if (tags.has("Animal") || tags.has("Mouse") || tags.has("Rat")) out.animal++;
    else if (tags.has("In vitro")) out.in_vitro++;
    else out.not_indexed++;
  }
  return out;
}

export interface LaneEntity { id: string; cls: string; grounding?: string; n: number }

/*
 * The busiest entities in each lane.
 *  Degree is counted WITHIN the lane, not globally. A hub of the whole graph is not necessarily a
 * hub of a lane — the same reasoning `FullGraph.tsx:87-89` already applies when it recomputes degree
 * on the filtered set to size nodes. Ranking by global degree would show the same handful of
 * metabolite hubs in all nine lanes and say nothing about any of them.

*/
export interface EntityCoverage {
  id: string;
  cls: string;
  grounding?: string;
  /*
* Endpoint incidences across every lane in the filtered set.
*/
  degree: number;
  /*
* How many DISTINCT lanes this entity appears in.
*/
  lanes: number;
  /*
* Per-lane breakdown, count-descending then lane-ascending.
*/
  perLane: { lane: string; n: number }[];
}

/*
 * Cross-lane entity coverage — every entity once, with the lanes it spans.
 *  This is a different question from `topEntitiesByLane`, and both are kept.
 * `topEntitiesByLane` answers *"who leads THIS lane"* and deliberately ranks within the lane,
 * because global degree would show the same handful of metabolite hubs in all nine lanes. That is
 * still correct and still used. What it structurally cannot show is the entity that is moderately
 * connected in SIX lanes — it appears in the top-8 of none of them and is therefore invisible,
 * while being exactly the kind of entity a reader looking for "where is this graph strongest"
 * wants. Nine separate top-8 lists cannot surface it, no matter how many rows each one is given.
 * So this aggregates the other way: one row per entity, degree summed across lanes, with the lane
 * spread retained rather than collapsed. Breadth and depth then become two axes a reader can
 * compare, instead of one being unrepresentable.
 *  `degree` here is an incidence count, not a distinct-neighbour count. An entity joined to the
 * same neighbour by three differently-typed edges contributes three. That matches how
 * `topEntitiesByLane` and `FullGraph`'s node sizing already count, so the three cannot disagree —
 * but it means the number is "edges touching this entity", and the UI must say that rather than
 * "connections".
 * A self-edge (`source === target`) contributes 2 to that entity, consistent with the incidence
 * reading. Served self-pairs should be zero — `/api/dashboard/graph_profile` reports them as an
 * integrity check — so this is defining the behaviour rather than accommodating expected data.

*/
export function entityCoverage(links: FullLink[], nodes: FullNode[]): EntityCoverage[] {
  const meta = new Map<string, FullNode>();
  for (const n of nodes) meta.set(n.id, n);

  const perEntity = new Map<string, Map<string, number>>();
  for (const l of links) {
    const lane = l.lane;
    if (!lane) continue;
    for (const end of [endId(l.source), endId(l.target)]) {
      if (!end) continue;
      let m = perEntity.get(end);
      if (!m) { m = new Map(); perEntity.set(end, m); }
      m.set(lane, (m.get(lane) ?? 0) + 1);
    }
  }

  return [...perEntity.entries()]
    .map(([id, laneMap]) => {
      const perLane = [...laneMap.entries()]
        .map(([lane, n]) => ({ lane, n }))
        .sort((a, b) => b.n - a.n || a.lane.localeCompare(b.lane));
      const m = meta.get(id);
      return {
        id,
        cls: m?.node_class ?? "Unknown",
        grounding: m?.grounding,
        degree: perLane.reduce((a, r) => a + r.n, 0),
        lanes: perLane.length,
        perLane,
      };
    })
    .sort((a, b) => b.degree - a.degree || a.id.localeCompare(b.id));
}

export function topEntitiesByLane(
  links: FullLink[],
  nodes: FullNode[],
  topN: number,
): { lane: string; total: number; entities: LaneEntity[] }[] {
  const meta = new Map<string, FullNode>();
  for (const n of nodes) meta.set(n.id, n);

  const perLane = new Map<string, Map<string, number>>();
  const laneTotal = new Map<string, number>();
  for (const l of links) {
    const lane = l.lane;
    if (!lane) continue;
    laneTotal.set(lane, (laneTotal.get(lane) ?? 0) + 1);
    if (!perLane.has(lane)) perLane.set(lane, new Map());
    const deg = perLane.get(lane)!;
    for (const end of [endId(l.source), endId(l.target)]) {
      if (!end) continue;
      deg.set(end, (deg.get(end) ?? 0) + 1);
    }
  }

  return [...perLane.entries()]
    .map(([lane, deg]) => ({
      lane,
      total: laneTotal.get(lane) ?? 0,
      entities: [...deg.entries()]
        .map(([id, n]) => {
          const m = meta.get(id);
          return { id, cls: m?.node_class ?? "Unknown", grounding: m?.grounding, n };
        })
        .sort((a, b) => b.n - a.n || a.id.localeCompare(b.id))
        .slice(0, topN),
    }))
    .sort((a, b) => b.total - a.total || a.lane.localeCompare(b.lane));
}
