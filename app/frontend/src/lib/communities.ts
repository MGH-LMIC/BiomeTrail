//  Community structure for the layered layout — "continents", and the evidence gradient inside them.

//   Why this cannot be left to the link force. Within a layer the nodes are almost never joined:
//  there are no Microbe→Microbe edges, so two microbes are never pulled together by an edge between
//  them. What makes them belong side by side is SECOND-ORDER — both produce butyrate, both reach the
//  same receptor — and a spring force over first-order edges cannot see that at all. Left to itself
//  the in-plane arrangement is therefore arbitrary: a correct disc with no meaning in its angles.

//  So the grouping is computed on the graph BEFORE it is handed to the simulation, and the layout is
//  then told where each node belongs.

//   Angle carries community, radius carries evidence. The two are deliberately assigned to
//  different degrees of freedom:
//    · a node's ANGLE around its layer is set by which community it is in, and the same community
//      gets the same angle on EVERY layer — so a mechanism axis (microbe → metabolite → receptor →
//      pathway → outcome) stacks into a vertical wedge that reads as one continent through the whole
//      graph, rather than scattering differently on each plane.
//    · a node's RADIUS is set by how well its evidence is corroborated, as trap STIFFNESS rather
//      than as a target radius. Pulling well-supported nodes TO a small radius would build a ring at
//      that radius — the artifact this layout has already produced once. Making their trap stiffer
//      instead gives a smooth density gradient with no preferred circle: corroborated mechanisms
//      settle toward the middle, single-paper edges thin out at the rim.

//   This is a layout heuristic and must not be read as a finding. A continent is "these nodes'
//  best-attested edge points at the same entity", not a biological claim about them belonging
//  together. Nothing downstream reads the group id and no number in either manuscript comes from it.

//  Measured on the served graph, so the effect is stated rather than assumed. Circular
//  concentration R of each continent's member angles, against a random-group control of R = 0.06–0.17:
//      acetate            n=464  R=0.942  spanning 3 layers
//      lipopolysaccharide n=409  R=0.879  spanning 4 layers
//      butyrate           n=377  R=0.900  spanning 3 layers
//      iaa                n=312  R=0.959  spanning 2 layers
//  The multi-layer spans are the point: a continent is a vertical wedge through the stack, not a
//  blob on one plane.

//   And a weaker second-order effect, reported because it is the one a reader will assume. Node
//  pairs that merely SHARE NEIGHBOURS (without sharing a dominant anchor) end up only slightly
//  closer in angle than unrelated pairs — a ratio around 0.9 against 1.0 for random. Grouping by the
//  single strongest edge places a node by its PRIMARY mechanism, and two microbes can share several
//  metabolites while being anchored to different ones. Continents are tight; general neighbourhood
//  overlap is not what they encode.

export interface CommunityNode { id: string; cls: string }
export interface CommunityLink { source: unknown; target: unknown; support?: number | null }

const endId = (v: unknown): string =>
  v == null ? "" : typeof v === "object" ? String((v as { id?: unknown }).id ?? "") : String(v);

/*
 * Group each node by its DOMINANT NEIGHBOUR — the single entity it is most strongly attached to.
 *  This replaced label propagation, which collapsed. Weighted label propagation was the first
 * implementation and it is the textbook choice; measured on the served graph it put **3,418 of
 * 3,475 Microbe nodes (98%) into ONE community**, and 1,078 of 1,126 Pathway nodes. The cause is
 * structural rather than a tuning failure: this graph is joined through hubs — butyrate alone has
 * 705 producers — so one label reaches everything within a couple of rounds and the twelve sectors
 * end up describing a single blob. The angular clustering that measurement then showed was coming
 * from the link force, not from the communities; the community force was inert and looked like it
 * was working.
 * The replacement asks the question the layout actually needs: *which mechanism does this node
 * belong to?* A microbe's answer is the metabolite it is best attested to produce; a receptor's is
 * the metabolite that most strongly engages it. That is the node's highest-support edge, so the
 * grouping is O(E), needs no rounds, and cannot avalanche.
 *  And it produces vertical continents for free. The group key is the ANCHOR'S ID, so the
 * microbes that produce butyrate and the receptors butyrate binds carry the SAME key and are handed
 * the same angle on their respective layers. A mechanism therefore stacks into a wedge spanning the
 * graph, which is the "continent" this view is for — and it is legible, because the continent is
 * named by a real entity rather than by an opaque community index.
 *  A node's anchor is a layout choice, not a claim about its biology. A microbe that produces
 * twelve metabolites is placed by the best-attested one; the other eleven edges are still drawn and
 * still carry their own citations. Nothing is hidden by the grouping, only positioned by it.

*/
export function detectCommunities(
  nodes: CommunityNode[], links: CommunityLink[],
): Map<string, string> {
  const bestEdge = new Map<string, { anchor: string; w: number }>();
  const consider = (self: string, other: string, w: number) => {
    const cur = bestEdge.get(self);
    //  Ties break on the smaller id so the same graph always yields the same continents; without
    //  it, two equally-supported anchors would swap between reloads and a reader comparing
    //  screenshots would be reading noise.
    if (!cur || w > cur.w || (w === cur.w && other < cur.anchor)) {
      bestEdge.set(self, { anchor: other, w });
    }
  };
  const known = new Set(nodes.map((n) => n.id));
  for (const l of links) {
    const s = endId(l.source), t = endId(l.target);
    if (!known.has(s) || !known.has(t)) continue;
    const w = Math.max(1, l.support ?? 1);
    consider(s, t, w);
    consider(t, s, w);
  }

  const label = new Map<string, string>();
  for (const n of nodes) {
    const b = bestEdge.get(n.id);
    //  An isolated node anchors to itself: it forms its own one-member group and falls into the
    //  shared tail sector rather than being pulled to somebody else's continent.
    label.set(n.id, b ? b.anchor : n.id);
  }
  return label;
}

/*
 * Community → angle, largest first, spread evenly around the circle.
 * Only the biggest `maxSectors` communities earn their own direction. The tail is real — label
 * propagation always leaves a long list of two- and three-node groups — and giving each of them a
 * sector would slice the circle so finely that no group would be visually distinct. The tail is
 * assigned to a shared "misc" angle rather than dropped, so those nodes still land somewhere
 * predictable instead of being left to the trap alone.

*/
export function assignSectors(
  label: Map<string, string>, maxSectors = 48,
): { angleOf: Map<string, number>; widthOf: Map<string, number>; sizes: [string, number][] } {
  const count = new Map<string, number>();
  for (const lb of label.values()) count.set(lb, (count.get(lb) ?? 0) + 1);
  //  Sort by size, then by id — size alone is not a total order and ties would reshuffle the
  //  continents between reloads, which is the same reproducibility problem as a random visit order.
  const sizes = [...count.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  const top = sizes.slice(0, maxSectors);

  //   WEDGE WIDTH ∝ community size, and equal wedges were a geometric mistake, not a weak setting.
  //  With every community handed the same slice, the angular force could not do its job no matter
  //  how it was tuned — measured across sector counts 12/28/48/80 AND force strengths 9/30/70/140,
  //  the clustering ratio stayed pinned at 0.9–0.98 in every combination. The reason is packing, not
  //  tuning: 413 microbes repelling each other at range 110 need more area than a 1/48 slice of a
  //  radius-275 disc contains, so the charge necessarily wins and smears them back around the
  //  circle. A big continent needs a big wedge; a twenty-node one needs a sliver.

  //  Allocated on √size rather than size: a wedge's usable area grows with its angular width, and
  //  proportioning on raw counts gives the largest community so much of the circle that everything
  //  else becomes a sliver — which trades one unreadable extreme for another.
  const weight = top.map(([, n]) => Math.sqrt(n));
  const total = weight.reduce((a, b) => a + b, 0) || 1;
  const angleOf = new Map<string, number>();
  const widthOf = new Map<string, number>();
  let acc = 0;
  top.forEach(([lb], i) => {
    const w = (weight[i] / total) * Math.PI * 2;
    angleOf.set(lb, acc + w / 2);      //  the wedge's CENTRE is the angle nodes are pulled toward
    widthOf.set(lb, w);
    acc += w;
  });
  return { angleOf, widthOf, sizes };
}

/*
 * Display name for a continent, from the entity its members are anchored to.
 *  Curated, and therefore a caption rather than a result. "lipopolysaccharide" is what the graph
 * says; "Gut-Immune Axis" is what a reader recognises. This mapping is a reading aid written by
 * hand, so it is kept small, kept here where it is obvious a human wrote it, and never fed back
 * into anything measured. An anchor with no entry falls back to its own entity name, which is
 * always correct if less evocative — the fallback is the honest default, not a gap to fill in.
 *  These names must not appear in a figure caption or attach to a paper number. A continent is
 * "these nodes share a dominant edge"; calling that grouping the gut-brain axis is an
 * interpretation laid over a layout heuristic, and the two must not be conflated.

*/
const CONTINENT_NAMES: Record<string, string> = {
  "lipopolysaccharide": "Gut-Immune Axis / LPS",
  "toll-like receptor 4": "Gut-Immune Axis / TLR4",
  "butyrate": "SCFA Province / Butyrate",
  "acetate": "SCFA Province / Acetate",
  "propionate": "SCFA Province / Propionate",
  "scfas": "SCFA Province",
  "acetic acid": "SCFA Province / Acetate",
  "lactic acid": "Lactate Province",
  "fxr": "Lipid Metabolism / FXR",
  "bile acid": "Lipid Metabolism / Bile Acids",
  "indole": "Gut-Brain Axis / Indole",
  "iaa": "Gut-Brain Axis / IAA",
  "aryl hydrocarbon receptor": "Gut-Brain Axis / AhR",
};

export function continentLabel(anchorName: string): string {
  return CONTINENT_NAMES[anchorName.toLowerCase()] ?? anchorName;
}

/*
 * Where each continent's caption goes: the centroid of its members on each layer it occupies.
 *  Per layer, not one label per continent. A continent is a vertical wedge crossing several
 * planes, so a single caption at its 3-D centre would float in the empty space between two layers,
 * pointing at nothing. The reference image captions the same region separately on each plane it
 * appears on, which is also what keeps it readable while the camera orbits.
 * Only groups with at least `minMembers` on a given layer are captioned: a two-node appearance is
 * not a region, and labelling it would bury the real ones in noise.

*/
export function continentLabelPlacements(
  nodes: { id: string; cls: string; x?: number; y?: number; z?: number; name?: string }[],
  label: Map<string, string>,
  angleOf: Map<string, number>,
  opts: { maxLabels?: number; minMembers?: number } = {},
): { text: string; x: number; y: number; z: number }[] {
  const { maxLabels = 10, minMembers = 25 } = opts;
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const cells = new Map<string, { n: number; x: number; y: number; z: number; lb: string }>();
  for (const n of nodes) {
    const lb = label.get(n.id);
    if (!lb || !angleOf.has(lb)) continue;      //  tail groups have no direction and no caption
    const key = `${lb} ${n.cls}`;
    const c = cells.get(key) ?? { n: 0, x: 0, y: 0, z: 0, lb };
    c.n++; c.x += n.x ?? 0; c.y += n.y ?? 0; c.z += n.z ?? 0;
    cells.set(key, c);
  }
  return [...cells.values()]
    .filter((c) => c.n >= minMembers)
    .sort((a, b) => b.n - a.n)
    .slice(0, maxLabels)
    //  An anchor on the public map without a published landmark name is an opaque token; a caption
    //  reading "#4821" says nothing, so that group is left uncaptioned rather than mislabelled.
    .filter((c) => !!(byId.get(c.lb) as { name?: string } | undefined)?.name || !/^#\d+$/.test(c.lb))
    .map((c) => ({
      text: continentLabel((byId.get(c.lb) as { name?: string } | undefined)?.name ?? c.lb),
      x: c.x / c.n, y: c.y / c.n, z: c.z / c.n,
    }));
}

/*
 * Per-node evidence weight in [0,1] — how well corroborated this node's edges are.
 * MAX rather than mean: a node carrying one 287-paper edge and forty single-paper edges is a
 * well-established entity with a long tail, and averaging would bury it in the periphery next to
 * nodes that have no corroborated evidence at all. The question this answers is "does anything here
 * rest on more than one paper", which is a max.

*/
export function evidenceWeight(
  nodes: CommunityNode[], links: CommunityLink[],
): Map<string, number> {
  const best = new Map<string, number>();
  for (const n of nodes) best.set(n.id, 1);
  for (const l of links) {
    const s = endId(l.source), t = endId(l.target);
    const v = Math.max(1, l.support ?? 1);
    if (best.has(s)) best.set(s, Math.max(best.get(s)!, v));
    if (best.has(t)) best.set(t, Math.max(best.get(t)!, v));
  }
  const out = new Map<string, number>();
  //  Log-scaled against support 40, past which extra papers stop changing where a node belongs.

  //   The support-1 baseline is subtracted, and it is not cosmetic. Without it `log1p(1)/log1p(40)`
  //  is 0.187, so a node whose every edge rests on a single paper still received 19% of the inward
  //  pull reserved for corroborated evidence — the gradient the caller documents as "0 = single-paper
  //  only" did not start at zero. Caught by a test asserting the documented value rather than the
  //  implemented one.
  const FLOOR = Math.log1p(1), CAP = Math.log1p(40);
  for (const [id, v] of best) {
    out.set(id, Math.min(1, Math.max(0, (Math.log1p(v) - FLOOR) / (CAP - FLOOR))));
  }
  return out;
}
