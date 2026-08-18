// The spine layer model — the differentiator of this view.
//
// SanoMap assembles a mechanistic spine  Microbe → Metabolite → Receptor → Pathway; the Outcome is
// reached by DIRECT association from the Metabolite, the Receptor AND the Pathway — all three are
// production lanes, never a chain routed through the Pathway.
//
// CORRECTED 2026-07-30 (doc-code drift). This comment used to read "the served graph carries 0
// Receptor→Outcome and 0 Pathway→Outcome edges; the audit confirmed this". That was true of the
// v3-era 1,026-relationship slice and went stale when the A* graph landed. Measured on the served
// week8 graph via the `lane` field of /api/graph/full (25,751 edges):
//   Pathway→Outcome 9,072 · Metabolite→Outcome 6,100 · Microbe→Metabolite 5,527 ·
//   Receptor→Outcome 2,617 · Receptor→Pathway 2,130 · Metabolite→Receptor 305
// Classify by `lane`, not by re-deriving endpoint classes from node labels — the two disagree
// (node-label derivation reports 8,852/2,655 because some nodes carry more than one class label).
//
// A generic force-graph renders the spine as a hairball. Here each node CLASS is pinned to its own
// HEIGHT plane (fy), so the EVIDENCE STRUCTURE becomes physical stacking a clinician can read as
// layers instead of untangling. The stack shows how the evidence is organised — it is NOT a proven
// causal flow: each multi-hop path is an evidence-backed HYPOTHESIS (every edge PMID-cited, no
// single paper asserts the full chain), verifiable link-by-link, never asserted causation.
//
// The backend emits `node_class` on every node; the CURIE-prefix derivation below is a FALLBACK
// for payloads that predate the field, never the primary path. (This header previously claimed the
// backend returns "{id, grounding} with NO class field" — true once, stale since, and believed
// long enough to cost two silently mis-rendered classes. See `classOf`.)

// This union is an allow-list, and `classOf` fails closed against it (see the note there).
// A served class that is absent here does not render as itself and does not render as Unknown —
// it falls through to the CURIE rule and is SILENTLY ABSORBED into whichever class shares its
// namespace. That has now happened twice: Cytokine and Transporter (2026-08-14, added
// by the bake, caught 2026-08-15 — 195 nodes counted as Receptor). Whenever a bake introduces a
// served class, it is added HERE in the same change. `tests/test_frontend_class_coverage.py`
// hard-fails on the gap.
export type SpineClass =
  | "Microbe" | "Enzyme" | "Metabolite" | "Transporter" | "Receptor" | "Cytokine"
  | "Pathway" | "Outcome" | "Unknown";

/** Causal order. The index IS the layer, top to bottom; Enzyme sits between Microbe and Metabolite
 *  because it is the conversion machinery on the way to the metabolite. */
export const LAYER_ORDER: SpineClass[] = [
  // Cytokine sits between Receptor and Pathway: it is host signalling OUTPUT — a receptor engagement
  // produces it, and it drives the downstream pathway/outcome. Placing it on the Receptor plane
  // would collapse the distinction the Cytokine class exists to make.
  //
  // Transporter sits between Metabolite and Receptor, and the position is Measured rather than
  // assumed: on the served payload every Transporter in-edge comes from Metabolite (305
  // TRANSPORTED_BY + 2 BINDS) and every out-edge goes to Pathway (22) or Outcome (3). That is
  // structurally the same role Receptor plays, so it earns its own plane immediately above it —
  // uptake across the membrane, not signal transduction. Placing it
  // Metabolite-adjacent also keeps every one of its edges pointing DOWN the stack.
  "Microbe", "Enzyme", "Metabolite", "Transporter", "Receptor", "Cytokine", "Pathway", "Outcome",
];

/** Node-class palette (the project's established week2 live-graph hues, kept for continuity
 *  with the deck and the earlier deliverables). */
export const CLASS_COLOR: Record<SpineClass, string> = {
  Microbe:    "#2a9d8f",
  Enzyme:     "#38bdf8",
  Metabolite: "#e9c46a",
  Transporter: "#cc6b9c", // rose: a THIRD warm-family hue would collide with the Receptor/Cytokine
                          // pair (11°/28°); ~325° stays on the warm side of the wheel while
                          // remaining separable from both, and from Pathway violet (258°).
  Receptor:   "#e76f51",
  Cytokine:   "#f4a261",   // warm sibling of Receptor — same host-protein family, distinct plane
  Pathway:    "#8a5cf6",
  Outcome:    "#577590",
  Unknown:    "#94a3b8",
};

/** CURIE namespace → spine class. WikiPathways is included deliberately: the served slice
 *  contains WikiPathways pathway groundings that the older 2D client did not map, so they
 *  would have fallen through to Unknown and floated off-layer. */
const _KNOWN = new Set<string>(LAYER_ORDER);

/** Spine class for a node.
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

/**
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

/**
 * Camera elevation, in degrees.
 * 8 degrees, and it is LOW because that is what circular layers cost. `aspect = 8*sin0` at
 * non-overlap means elevation is the entire budget: every degree of extra pitch is paid for in
 * height. A 35-degree view of eight separated circular layers is a 4.59:1 needle, which is the
 * shape this layout has twice been rebuilt to escape.
 */
export const ELEVATION_DEG = 8;

/**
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

/**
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
  return ((LAYER_ORDER.length - 1) / 2 - i) * LAYER_GAP;   // index 0 (Microbe) on top
}

/**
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

/** Edge colour by EVIDENCE STRENGTH (the credibility axis), not by the descriptive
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

// ── the two-channel edge model ────────────────────────────────────────────────────────────────
//
// Measured on the served payload 2026-08-16 (`/api/graph/full`, 16,509 nodes / 162,159 edges),
// and the measurement REFUTED the hypothesis it was run to confirm. The intuition was "mechanistic
// edges join adjacent planes, association edges skip planes"; the histogram says the opposite is
// nearly true — 92.5% of MECHANISTIC edges span >= 2 planes (Microbe->Metabolite skips Enzyme,
// Metabolite->Receptor skips Transporter, Receptor->Pathway skips Cytokine), against 77.1% of
// association edges. Layer span ALONE therefore separates nothing, and routing on it would have
// drawn the mechanistic ladder as the longest, most sweeping arcs — exactly backwards.
//
// What DOES separate them, on the same payload, is where the edge LANDS:
//
//     mechanistic   26,708 edges — 99.7% stay in the interior, 0.3% reach Outcome
//     association  135,451 edges — 89.9% terminate ON Outcome, 10.1% stay in the interior
//
// So the graph is a LADDER plus a FAN: a mechanistic interior of 26,708 edges that never reaches
// the clinical endpoint, and 121,776 association edges that arrive at Outcome directly from five
// different depths (Microbe 63,402 · Metabolite 19,474 · Pathway 17,290 · Receptor 13,817 ·
// Cytokine 7,794). That is the whole reason the view reads as a hairball: three quarters of the
// drawn geometry is long-haul traffic to one plane, cutting straight through the mechanism.
//
// The misfiling this routed around was fixed upstream on 2026-08-17, and the routing rule is
// unchanged because it never depended on the fix. ENCODES 11,074 · INDUCES 967 · CATALYZES 818 ·
// INHIBITS 501 · TRANSPORTED_BY 314 = 13,674 edges were typed `association` while behaving as
// interior rungs; they are now in the backend's `MECHANISTIC` set where they belong.
//
// Zero of them land on outcome, which is why the picture did not move: `routeOf` keys on the
// DESTINATION PLANE, not on the tier label, so all 13,674 were already drawn as interior rungs and
// still are. That is the point of routing on the destination — it stayed correct across a
// data-layer correction that would have flung 11,074 Microbe->Enzyme edges outside the stack had
// the rule keyed on `tier` alone. Do not "simplify" this predicate to a tier check.

/** Where an edge is drawn, and therefore what it means in the picture.
 *  `interior` — a rung of the mechanism.  `bypass` — a direct claim on the clinical endpoint. */
export type EdgeRoute = "interior" | "bypass";

/**
 *  The predicate is "lands on outcome as an association", NOT "is an association" AND NOT
 * "skips a plane". Both of the simpler rules were measured and rejected above.
 */
export function routeOf(tier: string | null | undefined, dstClass: string | null | undefined)
  : EdgeRoute {
  return tier === "association" && dstClass === "Outcome" ? "bypass" : "interior";
}

/** Position of a class on the causal axis; -1 for anything off-stack (Unknown). */
export const LAYER_INDEX: Record<string, number> = Object.fromEntries(
  LAYER_ORDER.map((c, i) => [c, i]),
);

/**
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

/** The widest span the stack admits — Microbe (0) to Outcome (7). Normalises the bow. */
export const MAX_SPAN = LAYER_ORDER.length - 1;

/**
 * Bypass arcs are coloured by the DIRECTION of the association, which is a property of the claim
 * that a clinician acts on, and is 100% populated because it is carried in `edge_type` itself.
 * Unsigned `ASSOCIATED_WITH` (54,374 of 121,776) stays deliberately neutral rather than being
 * blended toward either pole — the source sentence did not state a direction, and inventing one in
 * the palette would be the same error class as inventing it in the graph.
 */
/**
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
