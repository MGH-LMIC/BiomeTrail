//  The spine layer model — the differentiator of this view.

//  The evidence graph assembles a mechanistic spine  Microbe → Metabolite → Receptor → Pathway; the Outcome is
//  reached by DIRECT association from the Metabolite, the Receptor AND the Pathway — all three are
//  production lanes, never a chain routed through the Pathway.

//   CORRECTED 2026-07-30 (doc-code drift). This comment used to read "the served graph carries 0
//  Receptor→Outcome and 0 Pathway→Outcome edges; the audit confirmed this". That was true of the
//  v3-era 1,026-relationship slice and went stale when the A* graph landed. Measured on the served
//  week8 graph via the `lane` field of /api/graph/full (25,751 edges):
//    Pathway→Outcome 9,072 · Metabolite→Outcome 6,100 · Microbe→Metabolite 5,527 ·
//    Receptor→Outcome 2,617 · Receptor→Pathway 2,130 · Metabolite→Receptor 305
//  Classify by `lane`, not by re-deriving endpoint classes from node labels — the two disagree
//  (node-label derivation reports 8,852/2,655 because some nodes carry more than one class label).

//  A generic force-graph renders the spine as a hairball. Here each node CLASS is pinned to its own
//  HEIGHT plane (fy), so the EVIDENCE STRUCTURE becomes physical stacking a clinician can read as
//  layers instead of untangling. The stack shows how the evidence is organised — it is NOT a proven
//  causal flow: each multi-hop path is an evidence-backed HYPOTHESIS (every edge PMID-cited, no
//  single paper asserts the full chain), verifiable link-by-link, never asserted causation.

//  The backend emits `node_class` on every node; the CURIE-prefix derivation below is a FALLBACK
//  for payloads that predate the field, never the primary path. (This header previously claimed the
//  backend returns "{id, grounding} with NO class field" — true once, stale since, and believed
//  long enough to cost two silently mis-rendered classes. See `classOf`.)

//   This union is an allow-list, and `classOf` fails closed against it (see the note there).
//  A served class that is absent here does not render as itself and does not render as Unknown —
//  it falls through to the CURIE rule and is SILENTLY ABSORBED into whichever class shares its
//  namespace. That has now happened twice: Cytokine and Transporter (2026-08-14, added
//  by the bake, caught 2026-08-15 — 195 nodes counted as Receptor). Whenever a bake introduces a
//  served class, it is added HERE in the same change. `tests/test_frontend_class_coverage.py`
//  hard-fails on the gap.
export type SpineClass =
  | "Microbe" | "Enzyme" | "Metabolite" | "Transporter" | "Receptor" | "Cytokine"
  | "Pathway" | "Outcome" | "Unknown";

/*
* Causal order. The index IS the layer, top to bottom; Enzyme sits between Microbe and Metabolite
 *  because it is the conversion machinery on the way to the metabolite.
*/
export const LAYER_ORDER: SpineClass[] = [
  //  Cytokine sits between Receptor and Pathway: it is host signalling OUTPUT — a receptor engagement
  //  produces it, and it drives the downstream pathway/outcome. Placing it on the Receptor plane
  //  would collapse the distinction the Cytokine class exists to make.

  //  Transporter sits between Metabolite and Receptor, and the position is Measured rather than
  //  assumed: on the served payload every Transporter in-edge comes from Metabolite (305
  //  TRANSPORTED_BY + 2 BINDS) and every out-edge goes to Pathway (22) or Outcome (3). That is
  //  structurally the same role Receptor plays, so it earns its own plane immediately above it —
  //  uptake across the membrane, not signal transduction. Placing it
  //  Metabolite-adjacent also keeps every one of its edges pointing DOWN the stack.
  "Microbe", "Enzyme", "Metabolite", "Transporter", "Receptor", "Cytokine", "Pathway", "Outcome",
];

/*
* Node-class palette (the project's established week2 live-graph hues, kept for continuity
 *  with the deck and the earlier deliverables).
*/
export const CLASS_COLOR: Record<SpineClass, string> = {
  Microbe:    "#2a9d8f",
  Enzyme:     "#38bdf8",
  Metabolite: "#e9c46a",
  Transporter: "#cc6b9c", // rose: a THIRD warm-family hue would collide with the Receptor/Cytokine
                          //  pair (11°/28°); ~325° stays on the warm side of the wheel while
                          //  remaining separable from both, and from Pathway violet (258°).
  Receptor:   "#e76f51",
  Cytokine:   "#f4a261",   // warm sibling of Receptor — same host-protein family, distinct plane
  Pathway:    "#8a5cf6",
  Outcome:    "#577590",
  Unknown:    "#94a3b8",
};

/*
* CURIE namespace → spine class. WikiPathways is included deliberately: the served slice
 *  contains WikiPathways pathway groundings that the older 2D client did not map, so they
 *  would have fallen through to Unknown and floated off-layer.
*/
const _KNOWN = new Set<string>(LAYER_ORDER);

/*
* Spine class for a node.
 *  Prefer the server's `node_class`; the CURIE fallback CANNOT be correct on its own.
 * Cytokine and Receptor are BOTH grounded to UniProtKB, so a prefix rule must collapse them —
 * and it did: all 116 Cytokine nodes rendered as Receptor, and the class was invisible in the UI
 * even though `/api/stats` reported it. `/api/graph/full` emits `node_class` for every node.
 *  AND THE `_KNOWN` guard fails closed, which is the actual hazard. An unrecognised
 * `node_class` does not fall to "Unknown" — it falls to the CURIE rule, and Transporter is
 * UniProt-keyed (`src/curie_identity.py:10`), so it returns "Receptor". That is not a degraded
 * render, it is a WRONG one: the node is absorbed into a sibling class, the legend inflates that
 * sibling's count, and nothing anywhere reports an error. Measured 2026-08-15 on the live payload:
 * 195 Transporter nodes served, 0 rendered as Transporter, Receptor over-counted by 195.
 * The failure is silent BY CONSTRUCTION, so it is guarded by a test, not by care —
 * `tests/test_frontend_class_coverage.py` fails when a served class is missing from LAYER_ORDER.
 * Frame note: the counts below and the ones in the Cytokine paragraph are DIFFERENT FRAMES and
 * must not be diffed. `/api/graph/full` (2026-08-15, post-bake): Microbe 7,584 · Outcome 3,476 ·
 * Pathway 2,157 · Enzyme 1,876 · Receptor 944 · Transporter 195 · Metabolite 162 · Cytokine 115.
 * `/api/stats` counts the DB and reads slightly higher (e.g. Transporter 201) because it includes
 * degree-0 nodes that the layout payload drops.
 * The prefix derivation is kept ONLY as a fallback for payloads that predate the field, and it
 * still cannot distinguish Cytokine or Transporter — which is exactly why it must not be the
 * primary path.

*/
export function classOf(grounding?: string, nodeClass?: string): SpineClass {
  if (nodeClass && _KNOWN.has(nodeClass)) return nodeClass as SpineClass;
  const g = grounding ?? "";
  if (!g) return "Unknown";
  if (g.startsWith("NCBITaxon")) return "Microbe";
  if (g.startsWith("EC")) return "Enzyme";
  if (g.startsWith("CHEBI") || g.startsWith("HMDB") || g.startsWith("LIPIDMAPS")) return "Metabolite";
  if (g.startsWith("UniProt") || g.startsWith("GtoPdb") || g.startsWith("IUPHAR")) return "Receptor";
  if (g.startsWith("GO") || g.startsWith("Reactome") || g.startsWith("WikiPathways")) return "Pathway";
  if (g.startsWith("MONDO") || g.startsWith("DOID") || g.startsWith("HP")) return "Outcome";
  return "Unknown";
}

/*
* A node that legitimately holds TWO classes, as the judges recorded it.
*/
export type DualRole = { primary_class?: string | null; also_valid_classes?: string[] | null };

/*
 * How a node's class READS to a person.
 *  The problem this solves is not a rendering bug. A user asked, of `zip-9`: *"is this a receptor
 * or a transporter or both?"* — and "both" was the correct answer. The 2026-08-13 TIER-3
 * adjudication (4 independent blind Opus judges over all 188 UniProt class conflicts) found
 * **71.3% carry a genuine second class**: SLC39A9/ZIP9 is a ZIP-family zinc importer AND a
 * Gs-coupled membrane androgen receptor; RYR2/RYR3 are Ca2+-release channels that are genuinely
 * ligand-gated. Collapsing those to one label would be the force-resolution the project documentation forbids —
 * the same move that destroys conditional truth elsewhere in this project.
 * So the UI states the primary and DISCLOSES the second, rather than picking one and looking
 * decisive. The 6 nodes that were REAL errors (rankl and il12b are ligands, not receptors; the
 * SLC transporters' "receptor" names are viral-hijack aliases) had their surplus label removed at
 * the graph, so they arrive here single-class and read as a plain label.

*/
export function classLabel(nodeClass?: string | null, node?: DualRole | null): string {
  const primary = node?.primary_class || nodeClass || "Unknown";
  const also = (node?.also_valid_classes ?? []).filter((c) => c && c !== primary);
  return also.length ? `${primary} (also ${also.join(", ")})` : primary;
}

/*
* True when the judges confirmed a second role — for a badge, a tooltip, or a legend note.
*/
export function isDualRole(node?: DualRole | null): boolean {
  return !!(node?.also_valid_classes && node.also_valid_classes.length > 0);
}

/*
 * Distance between adjacent planes, in force-graph world units.
 * recorded here because its algebra still governs what is achievable.
 * For CIRCULAR layers at exact non-overlap, R = GAP/(2*tan0), so:
 *     screen height = 7*GAP*cos0 + 2R*sin0 = 8*GAP*cos0
 *     screen width  = 2R                   = GAP/tan0
 *     aspect        = 8*sin0                       <- Gap cancels out
 * The aspect of eight separated circular layers is therefore fixed by ELEVATION ALONE. Widening the
 * gap cannot improve it, and raising the elevation makes it worse: 1.11:1 at 8 degrees, 1.94:1 at
 * 14, 4.59:1 at 35. That is why the camera sits low — it is the only lever that exists.
 * Measured in a real browser at the settings below (not from the formula, which is orthographic and
 * under-counts what perspective does at low elevation): 0 of 6 adjacent layer pairs overlap, the
 * tightest gap is +0.005 NDC, and the aspect is 1.80:1 against a theoretical floor of 1.11:1.
 *  The gap between 1.80 AND THE 1.11 floor is perspective, and it is not recoverable by tuning.
 * Pushing the radius closer to the orthographic bound reclaims width and reintroduces overlap:
 * measured, radius 2370 -> 2562 -> 2747 took the tightest gap +0.005 -> 0.000 -> -0.078. The
 * settings here sit at the widest point that still separates every pair with margin.

*/
export const LAYER_GAP = 1020;

/*
 * Camera elevation, in degrees.
 * 8 degrees, and it is LOW because that is what circular layers cost. `aspect = 8*sin0` at
 * non-overlap means elevation is the entire budget: every degree of extra pitch is paid for in
 * height. A 35-degree view of eight separated circular layers is a 4.59:1 needle, which is the
 * shape this layout has twice been rebuilt to escape.

*/
export const ELEVATION_DEG = 8;

/*
 * Layer radius.
 *  Bounded by the non-overlap condition, and this is the constant that keeps the layers apart:
 * R < GAP/(2*tan0) = 1020/(2*tan8) = 3630. Taking 2700 leaves an 8% margin, so one layer's projected
 * extent is 0.90 of the distance to the next and a band of empty screen sits between planes.
 *  CHANGING `LAYER_GAP` OR `ELEVATION_DEG` without re-deriving this breaks the separation
 * SILENTLY — the layers simply blend back into one cloud and nothing reports it. That has happened
 * twice. `spine.geometry.test.ts` asserts the bound so the three cannot drift apart unnoticed.
 *  The forces scale with it. `distanceMax` is expressed as a fraction of this constant, and the
 * charge strength is measured against the disc it has to fill, so both are re-checked when it moves.

*/
export const PLANE_RADIUS = 2700;

/*
 * Height for a class — the layer axis is **Y (screen-vertical)**, not Z.
 * Measured, not assumed: the first build pinned Z and captured it. Under perspective the depth
 * axis projected almost horizontally, so the five classes read as a left-to-right hourglass
 * chain rather than as stacked planes — the differentiator was lost. Pinning Y instead stacks
 * the classes vertically on screen and lets each layer spread across the X/Z ground plane, which
 * is what makes a plane look like a plane.
 * Microbe is highest and Outcome lowest, so causality reads top-to-bottom like a flow diagram.
 * Unknown is parked far below the stack rather than at 0, where it would masquerade as a
 * legitimate middle layer and quietly corrupt the visual claim.

*/
export function layerY(c: SpineClass): number {
  if (c === "Unknown") return -(LAYER_ORDER.length + 2) * LAYER_GAP * 0.5;
  const i = LAYER_ORDER.indexOf(c);
  return ((LAYER_ORDER.length - 1) / 2 - i) * LAYER_GAP;   //  index 0 (Microbe) on top
}

/*
 * Layer heights for the classes ACTUALLY PRESENT, in canonical causal order.
 * Reserving a plane for an absent class (Enzyme is empty in most traversals) stretched the stack
 * into a tall, thin column with dead space where that layer should be — the capture showed the
 * graph occupying a narrow vertical strip. Compacting to populated layers keeps the causal order
 * intact while making the stack proportionate to the data actually on screen.

*/
export function buildLayerMap(present: Iterable<SpineClass>): Map<SpineClass, number> {
  const set = new Set(present);
  const used = LAYER_ORDER.filter((c) => set.has(c));
  const m = new Map<SpineClass, number>();
  used.forEach((c, i) => m.set(c, ((used.length - 1) / 2 - i) * LAYER_GAP));
  if (set.has("Unknown")) m.set("Unknown", -(used.length + 1) * LAYER_GAP * 0.5);
  return m;
}

/*
* Edge colour by EVIDENCE STRENGTH (the credibility axis), not by the descriptive
 *  model-system tag — the two must not be conflated in the UI.
 *  No longer the link colour, and the reason is governance, not taste.
 * `app/README.md` opens with a standing ruling that `strength_tier` must NOT be presented as a
 * confidence, credibility or evidence-quality measure: it is a PMID support COUNT, 91.3% of served
 * edges read `single`, and its intended quality axis (`assay_tier`) is null on 100% of them. The
 * renderer nevertheless spent its one per-link colour channel on it, so the most prominent visual
 * encoding in the product was a field the product's own README forbids reading that way — AND it
 * was degenerate, since nine edges in ten resolved to the same slate.
 * Kept because `EvidenceDrawer` still labels the tier in TEXT, where a word can carry its own
 * caveat and a hue cannot. The colour channel now carries EDGE ROUTE (see `routeOf`), which is a
 * structural fact about the graph rather than a judgement about a study.

*/
export function strengthColor(tier?: string | null): string {
  switch (tier) {
    case "high":       return "#22c55e";
    case "moderate":   return "#eab308";
    case "low":        return "#f97316";
    case "single":     return "#64748b";
    case "hypothesis": return "#94a3b8";
    default:           return "#64748b";
  }
}

//  ── the two-channel edge model ────────────────────────────────────────────────────────────────

//   Measured on the served payload 2026-08-16 (`/api/graph/full`, 16,509 nodes / 162,159 edges),
//  and the measurement REFUTED the hypothesis it was run to confirm. The intuition was "mechanistic
//  edges join adjacent planes, association edges skip planes"; the histogram says the opposite is
//  nearly true — 92.5% of MECHANISTIC edges span >= 2 planes (Microbe->Metabolite skips Enzyme,
//  Metabolite->Receptor skips Transporter, Receptor->Pathway skips Cytokine), against 77.1% of
//  association edges. Layer span ALONE therefore separates nothing, and routing on it would have
//  drawn the mechanistic ladder as the longest, most sweeping arcs — exactly backwards.

//  What DOES separate them, on the same payload, is where the edge LANDS:

//      mechanistic   26,708 edges — 99.7% stay in the interior, 0.3% reach Outcome
//      association  135,451 edges — 89.9% terminate ON Outcome, 10.1% stay in the interior

//  So the graph is a LADDER plus a FAN: a mechanistic interior of 26,708 edges that never reaches
//  the clinical endpoint, and 121,776 association edges that arrive at Outcome directly from five
//  different depths (Microbe 63,402 · Metabolite 19,474 · Pathway 17,290 · Receptor 13,817 ·
//  Cytokine 7,794). That is the whole reason the view reads as a hairball: three quarters of the
//  drawn geometry is long-haul traffic to one plane, cutting straight through the mechanism.

//   The misfiling this routed around was fixed upstream on 2026-08-17, and the routing rule is
//  unchanged because it never depended on the fix. ENCODES 11,074 · INDUCES 967 · CATALYZES 818 ·
//  INHIBITS 501 · TRANSPORTED_BY 314 = 13,674 edges were typed `association` while behaving as
//  interior rungs; they are now in the backend's `MECHANISTIC` set where they belong.

//   Zero of them land on outcome, which is why the picture did not move: `routeOf` keys on the
//  DESTINATION PLANE, not on the tier label, so all 13,674 were already drawn as interior rungs and
//  still are. That is the point of routing on the destination — it stayed correct across a
//  data-layer correction that would have flung 11,074 Microbe->Enzyme edges outside the stack had
//  the rule keyed on `tier` alone. Do not "simplify" this predicate to a tier check.

/*
* Where an edge is drawn, and therefore what it means in the picture.
 *  `interior` — a rung of the mechanism.  `bypass` — a direct claim on the clinical endpoint.
*/
export type EdgeRoute = "interior" | "bypass";

/*
 *  The predicate is "lands on outcome as an association", NOT "is an association" AND NOT
 * "skips a plane". Both of the simpler rules were measured and rejected above.

*/
export function routeOf(tier: string | null | undefined, dstClass: string | null | undefined)
  : EdgeRoute {
  return tier === "association" && dstClass === "Outcome" ? "bypass" : "interior";
}

/*
* Position of a class on the causal axis; -1 for anything off-stack (Unknown).
*/
export const LAYER_INDEX: Record<string, number> = Object.fromEntries(
  LAYER_ORDER.map((c, i) => [c, i]),
);

/*
 * How many planes an edge crosses. This is what scales a bypass arc's outward reach, so a
 * Microbe->Outcome edge (span 7 — the entire stack) sweeps far outside the mechanism while a
 * Pathway->Outcome edge (span 1) hugs it. The arc's SIZE is then a direct readout of how much
 * mechanism the claim skipped, which is the one thing a reader most wants to know about it.
 * Returns 0 when either endpoint is off-stack, so an Unknown node contributes no bow rather than
 * an arbitrary one.

*/
export function layerSpan(a?: string | null, b?: string | null): number {
  const i = LAYER_INDEX[a ?? ""], j = LAYER_INDEX[b ?? ""];
  if (i === undefined || j === undefined) return 0;
  return Math.abs(i - j);
}

/*
* The widest span the stack admits — Microbe (0) to Outcome (7). Normalises the bow.
*/
export const MAX_SPAN = LAYER_ORDER.length - 1;

/*
 * Bypass arcs are coloured by the DIRECTION of the association, which is a property of the claim
 * that a clinician acts on, and is 100% populated because it is carried in `edge_type` itself.
 * Unsigned `ASSOCIATED_WITH` (54,374 of 121,776) stays deliberately neutral rather than being
 * blended toward either pole — the source sentence did not state a direction, and inventing one in
 * the palette would be the same error class as inventing it in the graph.

*/
/*
 *  Chosen against the class palette, not in isolation. The first pass used amber #f2b705 for
 * positive and cyan #4cc2e0 for negative, and on a tier=all capture the amber was indistinguishable
 * from Metabolite yellow #e9c46a while the cyan collided with Enzyme #38bdf8 — so a bypass arc read
 * as an interior rung of whichever layer it happened to pass. The two channels have to be separable
 * as MATERIALS before they are separable as hues.
 * These are deliberately desaturated: the bypass is 75.1% of the graph and must recede, so it earns
 * its legibility from ARC SHAPE (reach = planes skipped) rather than from colour intensity, and
 * saturation is reserved for the mechanistic interior the product is actually about.

*/
export const POLARITY_COLOR = {
  positive: "#c98f6b",   // muted terracotta — warm, but well off Metabolite yellow
  negative: "#7d94c8",   // muted periwinkle — cool, well off Enzyme cyan
  neutral:  "#6e7d92",   // dim slate: the sentence stated no direction, so neither pole is implied
} as const;

export function polarityOf(edgeType?: string | null): keyof typeof POLARITY_COLOR {
  if (!edgeType) return "neutral";
  if (edgeType.startsWith("POSITIVELY")) return "positive";
  if (edgeType.startsWith("NEGATIVELY")) return "negative";
  return "neutral";
}


//  Ontology-driven radial sectors

//   This replaces the target of an angular force that already existed, it does not add clustering
//  to an unstructured cloud. `FullGraph.tsx` has run a `communityAngle` corral since the continents
//  work; its wedge directions came from `detectCommunities()` + `assignSectors()`, i.e. from LABEL
//  PROPAGATION over the observed graph. Those wedges are real but they are EMERGENT: they move when
//  the data moves, they carry no name a biologist would recognise, and two builds can disagree.

//  These wedges are DECLARED instead. A sector is a property of the ontology, so `Bacteroidetes` is
//  at 0° in every build, on every layer, forever — which is what makes the picture citable in a
//  paper and comparable across versions. The cost is honest and stated below: a declared partition
//  can only classify what it has a rule for.

//   An unmatched node gets no sector — it is never defaulted into sector 0.
//  This is the same contract as grounding: exact-match-or-null. Sweeping every unrecognised node
//  into the first wedge would draw a large, confident, false cluster — the visual equivalent of
//  minting a CURIE. Unmatched nodes are left to the radial trap alone, which is what they did
//  before this existed, and `sectorCoverage()` reports how many that is so the gap is measurable
//  rather than invisible.

//   Wedges tile the disc and are enforced as a corral, not as a spoke.
//  Half-width is π/n, so the n sectors of a class exactly partition 2π. `FullGraph` pushes a node
//  only when it has left its own wedge, and only by the amount it is out by. The alternative — a
//  restoring force toward the wedge's centre line, F = −k(θ−θ_target) — is what the force block
//  already rejected in writing: it compresses every group onto a spoke and rebuilds, in angle, the
//  packing artifact the radial trap was rewritten to remove.


export interface SectorDef {
  /*
* Display name — appears as the on-canvas caption for the wedge.
*/
  name: string;
  /*
* Wedge centre, radians clockwise from +x. Declared, never derived from data.
*/
  angleRad: number;
  /*
   * Lowercased substrings matched against the node's display name. ORDER MATTERS across sectors:
   * the first sector whose rule matches wins, so a more specific rule must be declared in a
   * sector that is tested earlier. Within a class the sectors are tested in array order.

*/
  match: string[];
  /*
* Optional CURIE prefixes (lowercased, matched against the start of `grounding`).
*/
  curiePrefix?: string[];
  /*
   * Names this sector must REFUSE even when a `match` rule fires.
   *  Substring rules cannot express "EXCEPT WHEN", and that is how `indole-3-propionic acid`
   * Landed in the SCFA wedge. It contains the literal `propionic acid`, so the first-tested
   * sector claimed it — but IPA is a tryptophan metabolite, and putting it with the SCFAs is a
   * false biological statement drawn at full confidence. Reordering the sectors would have fixed
   * this one case and broken the next; an explicit exclusion says which exception is intended.

*/
  exclude?: string[];
}

const D = (deg: number) => (deg * Math.PI) / 180;

/*
 *  `match` lists are substring rules over a display name, so they are inherently approximate and
 * they are the part of this file most likely to be wrong. They are deliberately conservative: a
 * rule that would catch a genus by a 3-letter fragment is not worth the false positives, and an
 * unmatched node costs nothing (it keeps its old behaviour) while a MIS-matched one draws a
 * confident lie. When adding rules, prefer a longer, rarer string.

*/
export const SECTORS: Partial<Record<SpineClass, SectorDef[]>> = {
  //  1 · NCBI taxonomy lineage + mycobiome. 7 sectors.
  Microbe: [
    { name: "Bacteroidetes", angleRad: D(0), match: [
      "bacteroid", "prevotella", "porphyromonas", "alistipes", "parabacteroides", "tannerella",
      "phocaeicola", "barnesiella", "odoribacter", "butyricimonas", "muribaculum", "rikenella", "b. fragilis", "b. theta", "b. vulgatus"] },
    { name: "Firmicutes", angleRad: D(51), match: [
      "faecalibacterium", "clostridi", "ruminococc", "roseburia", "eubacterium", "lactobacill",
      "enterococc", "blautia", "streptococc", "staphylococc", "veillonella", "lachnospira",
      "dorea", "coprococcus", "anaerostipes", "bacillus", "firmicut", "erysipelato",
      "bacilli", "selenomonas", "leuconostoc", "lactococc", "peptoniphilus", "anaerococcus", "megasphaera", "subdoligranulum", "holdemanella", "turicibacter", "catenibacterium", "weissella", "pediococcus", "listeria", "c. difficile", "c. perfringens", "f. prausnitzii", "l. rhamnosus", "l. plantarum", "l. reuteri", "s. aureus", "e. faecalis", "negativicutes", "clostridia", "mollicutes", "oscillibacter", "oscillospira", "butyrivibrio", "intestinimonas", "flavonifractor", "agathobacter", "mediterraneibacter"] },
    { name: "Actinobacteria", angleRad: D(103), match: [
      "bifidobacter", "eggerthella", "collinsella", "actinomyc", "actinobacter", "corynebacter",
      "rothia", "atopobium", "propionibacter",
      "nocardia", "streptomyces", "mycobacter", "gardnerella", "olsenella", "slackia", "adlercreutzia", "cutibacterium", "b. longum", "b. breve", "b. infantis", "micrococc", "brevibacterium", "arthrobacter"] },
    { name: "Proteobacteria", angleRad: D(154), match: [
      "escherichia", "klebsiella", "pseudomonas", "helicobacter", "vibrio", "salmonella",
      "desulfovibrio", "proteobacter", "enterobacter", "shigella", "campylobacter", "neisseria",
      "haemophilus", "acinetobacter", "citrobacter", "proteus", "serratia", "sutterella",
      "brucella", "agrobacterium", "providencia", "bordetella", "yersinia", "pasteurella", "moraxella", "pantoea", "alcaligenes", "stenotrophomonas", "rhodobacter", "rhizobium", "sinorhizobium", "wolinella", "burkholderia", "legionella", "bartonella", "rickettsia", "xanthomonas", "erwinia", "morganella", "hafnia", "edwardsiella", "aeromonas", "plesiomonas", "bilophila", "e. coli", "k. pneumoniae", "p. aeruginosa", "h. pylori", "sulfurimonas", "parasutterella", "oxalobacter", "ralstonia", "azospirillum", "caulobacter", "sphingomonas", "novosphingobium"] },
    { name: "Verrucomicrobia", angleRad: D(205), match: ["akkermansia", "verrucomicrob",
      "a. muciniphila", "verrucomicrobiota"] },
    { name: "Mycobiome & Fungi", angleRad: D(257), match: [
      "candida", "aspergill", "saccharomyc", "malassezia", "fungi", "fungal", "cryptococc",
      "penicilli", "fusarium", "trichosporon", "rhodotorula",
      "phycomyces", "yeast", "mucor", "rhizopus", "pichia", "debaryomyces", "cladosporium", "alternaria", "trichoderma", "neurospora", "schizosaccharomyc", "c. albicans", "s. cerevisiae"] },
    { name: "Archaea & Others", angleRad: D(308), match: [
      "methanobrevibacter", "methanosphaera", "methano", "archae", "haloferax", "sulfolobus",
      "fusobacter", "f. nucleatum", "spirochaet", "treponema", "borrelia", "leptospira", "chlamydia", "mycoplasma", "ureaplasma", "deinococc", "thermus", "synergistetes", "elusimicrob", "lentisphaer", "planctomyc", "cyanobacter", "chloroflexi", "acidobacter", "halobacter", "thermoplasma", "virus", "phage", "bacteriophage"] },
  ],

  //  2 · EC hierarchy. 6 sectors. CURIE prefixes do the real work here; names are the fallback.
  Enzyme: [
    { name: "EC 1 · Oxidoreductases", angleRad: D(0),
      curiePrefix: ["ec:1."],
      match: ["dehydrogenase", "oxidase", "reductase", "oxygenase", "peroxidase", "catalase",
              "hydroxylase", "azoreductase", "nitroreductase"] },
    { name: "EC 2 · Transferases", angleRad: D(60),
      curiePrefix: ["ec:2."],
      match: ["transferase", "kinase", "methyltransferase", "acetyltransferase", "synthase",
              "sulfotransferase", "glucuronosyltransferase", "transaminase"] },
    { name: "EC 3 · Hydrolases", angleRad: D(120),
      curiePrefix: ["ec:3."],
      match: ["hydrolase", "bile salt hydrolase", "bsh", "glucuronidase", "lactase", "protease",
              "peptidase", "lipase", "amylase", "esterase", "nuclease", "glucosidase",
              "galactosidase", "urease", "lactamase"] },
    { name: "EC 4 · Lyases", angleRad: D(180),
      curiePrefix: ["ec:4."],
      match: ["lyase", "decarboxylase", "cutc", "cutd", "aldolase", "dehydratase", "synthase-lyase",
              "carbonic anhydrase", "tryptophanase"] },
    { name: "EC 5 · Isomerases", angleRad: D(240),
      curiePrefix: ["ec:5."],
      match: ["isomerase", "racemase", "epimerase", "mutase", "topoisomerase"] },
    { name: "EC 6 · Ligases", angleRad: D(300),
      curiePrefix: ["ec:6."],
      match: ["ligase", "synthetase", "carboxylase"] },
  ],

  //  3 · ChEBI/HMDB chemical super-classes. 7 sectors.
  Metabolite: [
    { name: "SCFAs & Organic Acids", angleRad: D(0),
      //  Aromatic and amino acids that merely CONTAIN an SCFA name belong to their own wedges.
      exclude: ["indole", "indol", "phenyl", "benzo", "kynuren"],
      match: [
      "acetate", "acetic acid", "propionate", "propionic acid", "butyrate", "butyric acid",
      "lactate", "lactic acid", "succinate", "succinic acid", "pyruvate", "pyruvic acid",
      "valerate", "valeric", "formate", "short-chain fatty acid", "scfa", "citrate", "malate",
      "fumarate", "isobutyrate", "isovalerate"] },
    { name: "Bile Acids", angleRad: D(51), match: [
      "cholate", "cholic acid", "chenodeoxycholic", "chenodeoxycholate", "deoxycholic",
      "deoxycholate", "lithocholic", "lithocholate", "ursodeoxycholic", "ursodeoxycholate",
      "bile acid", "bile salt", "taurocholic", "glycocholic", "muricholic", "dca", "lca", "udca"] },
    { name: "Tryptophan & Indoles", angleRad: D(103), match: [
      "indole", "indoxyl", "tryptophan", "serotonin", "5-hydroxytryptamine", "kynuren",
      "melatonin", "indole-3-", "ipa", "tryptamine", "quinolinic", "picolinic", "xanthurenic"] },
    { name: "Choline & Methyl Donors", angleRad: D(154), match: [
      "choline", "betaine", "trimethylamine", "tmao", "tma", "carnitine", "homocysteine",
      "folate", "folic acid", "5-mthf", "methionine", "s-adenosyl", "same", "cobalamin",
      "phosphatidylcholine", "phenylacetylglutamine"] },
    { name: "Lipids & Fatty Acids", angleRad: D(205), match: [
      "lipopolysaccharide", "lps", "ceramide", "sphingo", "phospholipid", "prostaglandin",
      "cholesterol", "triglyceride", "arachidonic", "docosahexaenoic", "eicosapentaenoic",
      "linoleic", "oleic", "palmitic", "stearic", "leukotriene", "lipoprotein", "coprostanol",
      "fatty acid"] },
    { name: "Polyphenols & Vitamins", angleRad: D(257), match: [
      "urolithin", "resveratrol", "quercetin", "curcumin", "vitamin", "polyphenol", "flavonoid",
      "catechin", "anthocyan", "isoflavone", "equol", "riboflavin", "biotin", "thiamine",
      "niacin", "ascorb", "tocopherol", "genistein", "daidzein", "ellagic"] },
    { name: "Ions & Minerals", angleRad: D(308), match: [
      "zinc", "calcium", "iron", "magnesium", "selenium", "potassium", "sodium", "copper",
      "manganese", "molybdenum", "iodine", "phosphate", "sulfate", "nitrate", "chloride",
      "cadmium", "arsenic", "lead", "mercury", "nickel", "cobalt", "lithium"] },
  ],

  //  4 · TCDB / SLC families. 5 sectors.
  Transporter: [
    { name: "SLC16 · Monocarboxylate", angleRad: D(0), match: [
      "slc16", "mct1", "mct4", "monocarboxylate", "smct", "slc5a8",
      "slc16a", "slc5a12"] },
    { name: "SLC10 · Bile Acid", angleRad: D(72), match: [
      "slc10", "asbt", "ntcp", "bile acid transport", "ostalpha", "ost-alpha",
      "bile salt export pump", "bsep", "abcb11", "oatp", "slco"] },
    { name: "Zinc · ZIP / ZnT", angleRad: D(144), match: [
      "slc39", "slc30", "zip9", "zip4", "zip", "znt", "zinc transport", "metallothionein",
      "slc39a", "slc30a", "zrt"] },
    { name: "Metal & Sugar Uptake", angleRad: D(216), match: [
      "slc11", "dmt1", "sglt", "glut", "slc2a", "slc5a1", "ferroportin", "transferrin receptor",
      "divalent metal",
      "slc2a", "slc5a", "slc7a", "slc6a", "slc38", "slc36", "slc1a", "amino acid transporter", "folate transporter", "slc19", "slc46", "ferroportin", "slc40"] },
    { name: "ABC & Efflux Pumps", angleRad: D(288), match: [
      "abcb", "abcg", "abcc", "p-glycoprotein", "mdr1", "bcrp", "efflux", "atp-binding cassette",
      "multidrug",
      "slc22", "slc47", "oct1", "oct2", "octn", "organic cation", "organic anion", "abcb", "abca", "slc29"] },
  ],

  //  5 · GtoPdb / UniProt receptor families. 5 sectors.
  Receptor: [
    { name: "GPCRs", angleRad: D(0), match: [
      "ffar", "gpr43", "gpr41", "gpr109", "hcar", "tgr5", "gpbar", "free fatty acid receptor",
      "g protein-coupled", "g-protein coupled", "gpcr", "hrh1", "hrh2", "hrh3", "hrh4",
      "histamine receptor", "adrenergic receptor", "muscarinic", "cannabinoid receptor",
      "sucnr1", "gpr91", "olfactory receptor", "chemerin", "s1pr",
      "gpr", "ccr", "cxcr", "htr", "casr", "glp-1r", "glp1r", "d2r", "d1r", "ltb4r", "leukotriene b4", "or51", "ptger", "ptgdr", "adora", "agtr", "avpr", "bdkrb", "cckar", "cckbr", "edn", "ffar4", "gpbar1", "lpar", "mrgpr", "npy1r", "oprm", "oxtr", "p2ry", "tas1r", "tas2r", "tshr", "gper", "smo", "frizzled", "fzd"] },
    { name: "Nuclear Receptors", angleRad: D(72), match: [
      "ppar", "fxr", "nr1h4", "aryl hydrocarbon receptor", "ahr", "pxr", "nr1i2", "vdr",
      "vitamin d receptor", "car ", "nuclear receptor", "estrogen receptor", "glucocorticoid receptor",
      "retinoic acid receptor", "rxr", "lxr", "thyroid hormone receptor",
      "ror", "nr4a", "nr1", "nr3c", "nr5a", "constitutive androstane", "arnt", "shp ", "nr0b", "hnf4", "esrrg", "ppargc"] },
    { name: "Ligand-Gated Channels", angleRad: D(144), match: [
      "5-ht3", "htr3", "gaba-a", "gabaa", "gamma-aminobutyric acid type a", "nicotinic",
      "nmda", "grin", "ampa", "glycine receptor", "ionotropic", "p2x", "trpv", "ryanodine",
      "ion channel", "kainate",
      "trpa1", "trpm", "trpc", "piezo", "cftr", "kcnj", "scn", "cacna", "asic", "chrn", "gabr", "glra", "gria", "grik"] },
    { name: "PRRs & Immune Sensors", angleRad: D(216), match: [
      "tlr", "toll-like", "nod1", "nod2", "nlrp", "inflammasome", "pattern recognition",
      "aim2", "rig-i", "sting", "mincle", "dectin", "mannose receptor", "cgas", "caspase-1",
      "cd14", "md2", "md-2", "lbp", "mbl", "cd18", "cd11", "ddx58", "mr1", "cd4", "cd8", "cd69", "cd80", "cd86", "cd40", "cd28", "cd196", "ctla", "pd-1", "pd-l1", "pdcd1", "lag3", "tim-3", "trem", "clec", "siglec", "fcgr", "myd88", "nlrc", "nlrb", "absent in melanoma"] },
    { name: "Catalytic & Cytokine Receptors", angleRad: D(288), match: [
      "egfr", "tgfbr", "tgf-beta receptor", "il-10r", "il10r", "il-6r", "il6r", "interleukin receptor",
      "tyrosine kinase receptor", "receptor tyrosine kinase", "insulin receptor", "igf1r",
      "tnfr", "tnf receptor", "gp130", "jak", "cytokine receptor", "erbb", "vegfr", "fgfr",
      "kdr", "ifnar", "ifngr", "il-4r", "il-13r", "il-17r", "il-23r", "il-1r", "il1r", "csf1r", "met ", "alk", "ntrk", "pdgfr", "kit ", "ret ", "epor", "ghr", "lepr", "insr", "stat", "sphk", "hpgd", "ace2", "lamp1", "rho "] },
  ],

  //  6 · HGNC immune-mediator families. 4 sectors.
  Cytokine: [
    { name: "Interleukins", angleRad: D(0), match: [
      "interleukin", "il-1", "il1", "il-2", "il-4", "il-5", "il-6", "il6", "il-10", "il10",
      "il-12", "il-13", "il-17", "il17", "il-18", "il-21", "il-22", "il22", "il-23", "il-33"] },
    { name: "Chemokines", angleRad: D(90), match: [
      "cxcl", "ccl", "chemokine", "il-8", "il8", "mcp-1", "mip-1", "rantes", "eotaxin",
      "fractalkine", "cx3cl"] },
    { name: "Interferons", angleRad: D(180), match: [
      "interferon", "ifn-", "ifng", "ifna", "ifnb", "ifn gamma", "ifn alpha", "ifn beta"] },
    { name: "TNF & Growth Factors", angleRad: D(270), match: [
      "tnf", "tumor necrosis factor", "tumour necrosis factor", "tgf", "transforming growth factor",
      "csf", "colony stimulating", "rankl", "tnfsf", "lymphotoxin", "bmp", "gdf", "vegf", "egf",
      "growth factor"] },
  ],

  //  7 · Reactome / GO categories. 4 sectors.
  Pathway: [
    { name: "Metabolism & Biosynthesis", angleRad: D(0), match: [
      "metabolic process", "metabolism", "biosynthe", "glycolysis", "lipid metab", "energy",
      "oxidative phosphorylation", "catabolic", "fatty acid metab", "amino acid metab",
      "bile acid metab", "tca cycle", "citric acid cycle", "gluconeogenesis", "digestion",
      "protein synthesis", "translation", "lipid synthesis", "glucose homeostasis", "ribosome", "rrna", "prenylation", "nucleotide", "urea cycle", "beta-oxidation", "fermentation", "glycosylation", "detoxification", "biotransformation", "creatinine degradation", "amino acid biosynth"] },
    { name: "Immunity & Inflammation", angleRad: D(90), match: [
      "nf-kappab", "nf-kb", "nfkb", "immune", "inflammat", "cytokine", "jak-stat", "jak/stat",
      "interleukin", "toll-like receptor", "t cell", "b cell", "innate", "adaptive", "chemotaxis",
      "antigen", "complement", "defense response", "phagocyt", "il-17", "th17", "treg",
      "nf-κb", "antibody production", "antimicrobial peptide", "il-6 production", "il-1", "il-10 production", "interferon", "macrophage", "neutrophil", "dendritic cell", "mast cell", "histamine release", "allerg", "tolerance", "th1", "th2", "immunoglobulin", "nlrp3", "inflammasome"] },
    { name: "Apoptosis & Cell Cycle", angleRad: D(180), match: [
      "apopto", "autophag", "cell cycle", "programmed cell death", "wnt", "p53", "proliferation",
      "senescence", "necropto", "pyropto", "dna repair", "cell death", "mitosis",
      "differentiation",
      "cell growth", "cell maturation", "cell activation", "regeneration", "dna methylation", "dna damage", "oxidative stress", "ferroptosis", "stem cell", "epithelial-mesenchymal"] },
    { name: "Barrier & Transport", angleRad: D(270), match: [
      "tight junction", "barrier", "permeability", "transport", "epithelial", "mucin", "mucus",
      "adherens", "cell adhesion", "absorption", "secretion", "efflux", "membrane",
      "vasoconstriction", "vasodilat", "acidification", "signal transduction", "gene expression", "phosphorylation", "paracrine", "insulin signaling", "estrogen signaling", "prolactin signaling", "circadian", "homeostasis", "coagulation", "fibrinolysis", "motility", "peristalsis", "secretion of", "uptake"] },
  ],

  //  8 · MONDO / DOID / MeSH disease axis. 5 sectors.
  Outcome: [
    { name: "GI & IBD", angleRad: D(0), match: [
      "inflammatory bowel", "crohn", "ulcerative colitis", "colitis", "ibs", "irritable bowel",
      "celiac", "coeliac", "enteritis", "gastritis", "diarrhea", "diarrhoea", "constipation",
      "pouchitis", "diverticul", "gastroenteritis", "dysbiosis", "intestinal", "bowel",
      "ibd", "cdi", "c. difficile infection", "necrotizing enterocolitis", "nec ", "esophag", "oesophag", "reflux", "gerd", "sibo", "malabsorption", "short bowel", "proctitis", "ileitis", "colorectal adenoma", "mucositis", "primary sclerosing cholangitis", "psc "] },
    { name: "Oncology", angleRad: D(72), match: [
      "cancer", "carcinoma", "neoplasm", "tumor", "tumour", "adenoma", "sarcoma", "lymphoma",
      "leukemia", "leukaemia", "melanoma", "malignan", "metasta", "polyp", "crc", "glioma",
      "gbm", "myeloma", "blastoma", "oncolog", "tumorigenesis", "carcinogenesis"] },
    { name: "Metabolic & Hepatic", angleRad: D(144), match: [
      "diabetes", "obesity", "obese", "nafld", "nash", "masld", "fatty liver", "metabolic syndrome",
      "insulin resistance", "cirrhosis", "hepatic", "liver disease", "hepatitis", "steatosis",
      "dyslipidemia", "hyperlipid", "atherosclerosis",
      "t2dm", "t1dm", "mash", "sld ", "overweight", "hyperglyc", "hypoglyc", "gestational diabetes", "pcos", "polycystic ovary", "metabolic dysfunction", "cholestasis", "gallstone", "hyperuricemia", "gout", "malnutrition", "kwashiorkor", "steatohepatitis"] },
    { name: "Cardiovascular & Renal", angleRad: D(216), match: [
      "hypertension", "chronic kidney", "kidney disease", "heart failure", "cardiovascular",
      "myocardial", "stroke", "thrombosis", "renal", "nephropathy", "uremia", "uraemia",
      "coronary", "arrhythmia", "cardiac", "atrial",
      "esrd", "albuminuria", "proteinuria", "atrial fibrillation", "ischemia", "ischaemia", "aneurysm", "vasculitis", "preeclampsia", "pre-eclampsia", "glomerulo", "pyelonephritis", "kidney injury", "dialysis"] },
    { name: "Neuro & Gut-Brain", angleRad: D(288), match: [
      "parkinson", "alzheimer", "depression", "autism", "anxiety", "dementia", "multiple sclerosis",
      "epilepsy", "cognitive", "neurodegener", "schizophren", "bipolar", "migraine", "neuro",
      "encephal", "stress",
      "adhd", "insomnia", "rett syndrome", "cerebral palsy", "tremor", "seizure", "neuropath", "myelin", "amyotrophic", "huntington", "gliosis", "brain injury", "concussion", "delirium"] },
  ],
};

export interface SectorHit {
  /*
* Display name of the wedge.
*/
  sector: string;
  /*
* Wedge centre in radians.
*/
  angleRad: number;
  /*
* Index within the class's sector list.
*/
  index: number;
  /*
* Half the wedge's angular width; the n wedges of a class tile 2π exactly.
*/
  halfWidthRad: number;
}

//  These complete genus names also occur inside unrelated taxon names. Other sector entries
//  deliberately remain stems; this is a bounded display-rule repair, not a taxonomy classifier.
const MICROBE_GENUS_TOKEN: Record<string, RegExp> = {
  candida: /\bcandida\b/,
  bacillus: /\bbacillus\b/,
  proteus: /\bproteus\b/,
  vibrio: /\bvibrio\b/,
};

/*
 * Classify one node into its declared ontology sector, or `null` when no rule matches.
 *  RETURNING `null` is a result, not a failure. See the header: an unmatched node keeps the
 * behaviour it had before sectors existed. Do not add a catch-all.

*/
export function getSectorForNode(
  node: { name?: string | null; id?: string | null; node_class?: string | null;
          cls?: string | null; grounding?: string | null; sector?: string | null },
): SectorHit | null {
  const cls = (node.node_class ?? node.cls ?? "") as SpineClass;
  const defs = SECTORS[cls];
  if (!defs || !defs.length) return null;
  const SECTOR_FILL = 0.72;
  //  The public map carries no names, so its builder evaluated THIS function offline
  //  (`app/frontend/tools/sector_codes.ts`) and ships the result. A sector name this build no longer
  //  declares degrades to "no sector", the same as an unmatched node.
  if (node.sector !== undefined) {
    const index = node.sector === null ? -1 : defs.findIndex((d) => d.name === node.sector);
    return index < 0 ? null : { sector: defs[index].name, angleRad: defs[index].angleRad, index,
                                halfWidthRad: (Math.PI / defs.length) * SECTOR_FILL };
  }

  const name = String(node.name ?? node.id ?? "").toLowerCase();
  const curie = String(node.grounding ?? "").toLowerCase();
  const namedVirus = cls === "Microbe" && /\b(?:phage|virus|bacteriophage)\b/.test(name);
  //   Wedges are narrower than their tile, and that is what makes them visible.
  //  The n wedges of a class tile 2π exactly, so a corral set to the full tile width leaves NO gap
  //  between neighbours: every angle belongs to some wedge, the corral almost never fires, and the
  //  disc reads as the uniform cloud it was before. Measured by eye in the Top view — the sectors
  //  were being applied and were invisible.

  //  Occupying 72% of the tile leaves a ~28% unoccupied margin between adjacent wedges, which is
  //  what renders as a pie. It is still a CORRAL — a node anywhere inside its wedge is left alone —
  //  so it does not become the spoke attractor `FullGraph` rejected in writing: that one names a
  //  single target angle and compresses every group onto a line.
  const halfWidthRad = (Math.PI / defs.length) * SECTOR_FILL;

  //  CURIE rules first: an EC number is an authority, a name substring is a guess.
  for (let i = 0; i < defs.length; i++) {
    const d = defs[i];
    if (d.curiePrefix?.some((p) => curie.startsWith(p))) {
      return { sector: d.name, angleRad: d.angleRad, index: i, halfWidthRad };
    }
  }
  for (let i = 0; i < defs.length; i++) {
    const d = defs[i];
    //  A host named in a viral taxon must not determine its bacterial/fungal sector.
    if (namedVirus && d.name !== "Archaea & Others") continue;
    if (d.exclude?.some((x) => name.includes(x))) continue;
    if (d.match.some((m) => cls === "Microbe" && MICROBE_GENUS_TOKEN[m]
      ? MICROBE_GENUS_TOKEN[m].test(name) : name.includes(m))) {
      return { sector: d.name, angleRad: d.angleRad, index: i, halfWidthRad };
    }
  }
  return null;
}

/*
 * How much of a node set the declared partition actually classifies, per class.
 * Exists because "we cluster by ontology" is a claim with a denominator, and without this the
 * unmatched remainder is invisible: those nodes simply sit where the trap leaves them and the
 * picture looks fully sectored. Reported in the sidebar and asserted in the tests.

*/
export function sectorCoverage(
  nodes: Iterable<{ name?: string | null; id?: string | null; node_class?: string | null;
                    cls?: string | null; grounding?: string | null }>,
): Map<string, { matched: number; total: number }> {
  const out = new Map<string, { matched: number; total: number }>();
  for (const n of nodes) {
    const cls = String(n.node_class ?? n.cls ?? "Unknown");
    const rec = out.get(cls) ?? { matched: 0, total: 0 };
    rec.total += 1;
    if (getSectorForNode(n)) rec.matched += 1;
    out.set(cls, rec);
  }
  return out;
}
