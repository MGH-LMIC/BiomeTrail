import * as THREE from "three";
import {
  CLASS_COLOR, MAX_SPAN, PLANE_RADIUS, POLARITY_COLOR, layerSpan, polarityOf, routeOf,
} from "./spine";
import type { EdgeRoute, SpineClass } from "./spine";

/*
 * BATCHED SCENE — the whole graph in single-digit draw calls.
 * Measured BASELINE 2026-08-07, on the graph as it stands today:
 *   tier=mechanistic   23,236 draw calls · 111,648 triangles ·  4,652 nodes · 18,584 links
 *   tier=all           76,356 draw calls · 206,256 triangles ·  8,594 nodes · 67,762 links
 *  `8,594 + 67,762 = 76,356` EXACTLY. The renderer issues literally one draw call per node and
 * one per link, and only 206,256 triangles total — so the GPU is idle while the CPU walks a
 * 76,000-entry command list. It is draw-call bound, not geometry bound, and that is why a
 * lower-poly sphere or a smaller graph would not have fixed it.
 * that no longer exists — the numbers above replace it rather than confirm it.)
 * What this does
 *   nodes → one InstancedMesh per CLASS (6 present today). Colour lives on the material, so an
 *           instance carries only a matrix.
 *   links → one LineSegments over a single Float32Array, per-link colour as a vertex attribute.
 *   ⇒ 6 + 1 = 7 draw calls for the graph, plus lights and an optional focus ring.
 * The library still owns the SIMULATION and the camera; it is told not to build render objects
 * (`nodeVisibility={false}` / `linkVisibility={false}`) and we add ours to its scene.

*/

/*
* Low-poly on purpose: a node covers 2–6 px on screen at this camera distance.
*/
const SPHERE_SEG = 6;

/*
 * The shared node sphere, carrying an all-ones `color` attribute.
 *  The unit attribute is load-bearing, not defensive. Node materials set `vertexColors: true` so
 * that per-instance colour can dim a single node during a highlight. With that flag set and no
 * `color` attribute present, WebGL feeds the shader the default (0,0,0) for the missing attribute
 * and every node renders black — a total blackout that looks like a lighting bug and is really a
 * missing buffer. Filling it with 1.0 makes "no tint" the identity, so instance colour is the only
 * thing that changes brightness.

*/
function nodeGeometry(): THREE.SphereGeometry {
  const g = new THREE.SphereGeometry(1, SPHERE_SEG, SPHERE_SEG);
  const n = g.getAttribute("position").count;
  g.setAttribute("color", new THREE.BufferAttribute(new Float32Array(n * 3).fill(1), 3));
  return g;
}
/*
* Matches the library's `nodeRelSize={2.5}` so batching does not silently resize the graph.
*/
const NODE_REL_SIZE = 2.5;

export interface BatchNode {
  id: string;
  cls: string;
  degree: number;
  x?: number; y?: number; z?: number;
}
export interface BatchLink {
  source: unknown;
  target: unknown;
  strength_tier?: string | null;
  /*
* Papers backing the edge. Drives which of the two link batches it lands in — see LINK_BATCHES.
*/
  support?: number | null;
  /*
* `mechanistic` | `association`, emitted by the backend on every link and 100% populated.
   *  With the destination class it decides the edge's ROUTE — see `routeOf` in spine.ts.
*/
  tier?: string | null;
  /*
* Carries the association's DIRECTION, which is what colours a bypass arc.
*/
  edge_type?: string | null;
}

/*
 * Everything the renderer derives ONCE per filtered set and then reads on every tick.
 *  Derived at build time, not per frame. `update` runs on every engine tick over 162,159 links;
 * a map lookup and a string compare per link per frame is ~2M operations a frame for values that
 * cannot change until the filter does. Hoisting them here is the difference between the arc
 * routing being free and it being the frame budget.

*/
interface LinkGeom {
  route: EdgeRoute;
  /*
* Planes crossed, 0..MAX_SPAN. Scales the bypass arc's outward reach.
*/
  span: number;
}

/*
 * Segments per link. 1 = the old straight chord.
 *  Why curve at all, and why this is affordable. Thousands of straight chords between two planes
 * all run near-parallel and stack into an opaque column, so the mechanism is hidden by its own
 * evidence. Bowing each link separates them: two links between the same pair of layers now differ
 * in the middle even when their endpoints nearly coincide.
 * The cost is per-VERTEX, not per-DRAW-CALL, which is the budget that actually binds here (the file
 * header records 76,356 draw calls as the defect this class exists to fix). One `LineSegments` still
 * issues ONE call no matter how many segments it holds, so this trades 6× the buffer for zero extra
 * calls: at 67,762 links the position buffer goes 3.3 MB → 19.5 MB, which is a rounding error
 * against the 206,256-triangle scene and is allocated once per filter change rather than per frame.

*/
const CURVE_SEG = 6;

/*
* Peak lateral bow, as a fraction of the chord length. Small on purpose: enough to fan the bundle
 *  apart, not enough to make a two-layer hop look like it visits a third layer.
*/
const CURVE_BOW = 0.18;
const INTERIOR_OPENNESS_BOOST = 2.2;

/*
 * Two batches, split by literature support, because a single global opacity cannot separate them.
 * `LineBasicMaterial.opacity` is per-MATERIAL, so per-link alpha needs either a custom shader or
 * more than one material. Two materials is the cheaper honest answer: it costs one extra draw call
 * (2 instead of 1, against the 76,356 this class replaced) and it makes the skeleton readable —
 * corroborated edges sit forward, single-paper edges recede.
 *  Width is not available and is not attempted. `LineBasicMaterial.linewidth` is ignored by the
 * WebGL renderer on essentially every platform (OpenGL Core Profile clamps line width to 1), so a
 * "thicker for well-supported edges" encoding would silently render identically to a thin one —
 * a visual claim the renderer cannot keep. Emphasis is therefore carried by OPACITY and by draw
 * order, both of which are real. Real width would need `Line2`/`LineMaterial`, which rebuilds each
 * link as screen-space quads and gives back the draw-call problem this class exists to solve.

*/

/*
 * FOUR BATCHES: route × support.
 *  Route is the outer split because opacity is the only emphasis channel that exists (width is
 * unavailable — see the note above). The mechanistic interior is 26,708 edges against 121,776
 * bypass arcs, so at equal alpha the interior is simply painted over: a 4.6:1 quantity ratio needs
 * an opposing alpha ratio or the minority channel is invisible no matter what colour it is. The
 * interior therefore draws ~3.5x more opaque than the bypass, and LAST.
 *  The bypass alpha is low enough to look "TOO FAINT" on a small slice and it is correct on the
 * WHOLE GRAPH. 121,776 overlapping strands accumulate: alpha 0.055 over ~20 depth-overlapping
 * strands reads as a solid mass, which is what the baseline capture showed at 0.10. Tune this only
 * against a tier=all capture, never against a filtered one.

*/
const LINK_BATCHES = [
  //   Light is not "dark, a bit more opaque" for the bypass, which is why it is tuned separately
  //  And measured separately. Every other batch needs MORE alpha on a pale ground to stay visible;
  //  the bypass needs LESS, because 121,776 dark strands accumulating against a light background
  //  read as a muddy wash long before the same count reads as anything against a dark one. Measured
  //  on tier=all captures in both themes.
  { key: "bypass-faint",   route: "bypass",   min: 0, max: 1,
    opacityDark: 0.013, opacityLight: 0.011, order: 1 },
  { key: "bypass-strong",  route: "bypass",   min: 2, max: Infinity,
    opacityDark: 0.055, opacityLight: 0.042, order: 2 },
  { key: "interior-faint", route: "interior", min: 0, max: 1,
    opacityDark: 0.085, opacityLight: 0.115, order: 3 },
  { key: "interior-strong", route: "interior", min: 2, max: Infinity,
    opacityDark: 0.42,  opacityLight: 0.50,  order: 4 },
] as const;

/*
 * Where a bypass arc's control point sits, as a multiple of `PLANE_RADIUS`.
 * The floor is > 1 ON PURPOSE: the arc must clear the widest disc, or it re-enters the interior it
 * exists to vacate. The span term then spreads the arcs into a nested family — span 1 at 1.10,
 * span 7 at 1.85 — so the five Outcome-bound lanes separate into visibly different sweeps instead
 * of one shell. That nesting IS the encoding: arc reach = planes skipped.

*/
/*
 * DENSITY COMPENSATION for bounded views (Entity Focus, traversals).
 * The batch alphas above are tuned on the whole graph, where ~148k strands overlap and accumulate;
 * a 1,500-edge neighbourhood drawn with the same alphas reads as near-invisible (operator-reported
 * 2026-10-13). Accumulation scales roughly with the square root of the overlapping count, so a
 * sparse view gets `sqrt(FULL_GRAPH_LINKS / n)` more opacity, clamped to [1, 8] and to 0.9. The full
 * map keeps its measured alphas exactly (factor 1); highlight batches are not scaled.

*/
const FULL_GRAPH_LINKS = 148_000;
export function densityBoost(linkCount: number): number {
  return Math.min(8, Math.max(1, Math.sqrt(FULL_GRAPH_LINKS / Math.max(1, linkCount))));
}
/*
* Node size in a bounded view: the scene keeps its full-map scale (discs of radius 2,700), so a few
 *  dozen degree-sized spheres (3-5 units) vanish. Grow them by sqrt(FULL_VIEW_NODES / n), clamped to
 *  [1, MAX_SPARSE_NODE_SCALE]. The cap was 10 and lowered to 3.2 (operator, 2026-10-13): at 9-10x an
 *  Entity Focus neighbourhood read as oversized against the Causal Path view's subtler weight.
*/
const FULL_VIEW_NODES = 5600;
const MAX_SPARSE_NODE_SCALE = 3.2;
export function sparseNodeScale(nodeCount: number): number {
  return Math.min(MAX_SPARSE_NODE_SCALE, Math.max(1, Math.sqrt(FULL_VIEW_NODES / Math.max(1, nodeCount))));
}
export function boostedOpacity(base: number, linkCount: number): number {
  return Math.min(0.9, base * densityBoost(linkCount));
}

const BYPASS_R0 = 1.10;
const BYPASS_R1 = 0.75;

/** Conservative radial curve envelope, derived from the renderer's control-point rules. */
export function maximumDrawnRadius(nodeRadius: number, hasBypass: boolean, interiorVerticalSpan: number | null): number {
  let radius = nodeRadius;
  // Quadratic control has weight at most one half; bypass reach never scales with a sparse disc.
  if (hasBypass) radius = Math.max(radius, (nodeRadius + PLANE_RADIUS * (BYPASS_R0 + BYPASS_R1)) / 2);
  if (interiorVerticalSpan !== null) {
    // |midpoint|² + |half-chord in xz|² <= R². Bound midpoint + maximum interior bow by Cauchy-Schwarz.
    const bow = CURVE_BOW * (1 + INTERIOR_OPENNESS_BOOST);
    const controlRadius = Math.hypot(1, 2 * bow) * Math.hypot(nodeRadius, interiorVerticalSpan / 2);
    radius = Math.max(radius, (nodeRadius + controlRadius) / 2);
  }
  return radius;
}

/*
 * HIGHLIGHT — how a selected subgraph is made to read as lit against a dimmed map.
 *  This capability was deleted once, on 2026-08-16, and restoring it needs a reason rather than a
 * REVERT. `setHighlight` went out with the region quick-nav chips because nothing called it — the
 * declared-not-wired shape this repository has recorded seven times, and `scripts/wiring_sweep.py`
 * exists because that count reached seven. It comes back now with THREE live callers, all of them
 * user-visible surfaces: Causal Path's start→end search, the Ask panel's "Focus in 3D", and the
 * dashboard's entity drill-down. If those callers ever go, this goes with them.
 *  Dimming cannot be done by colour alone, and that is why there is a fifth batch.
 * `LineBasicMaterial.opacity` is per-MATERIAL, and the base batches run as low as 0.013 so that
 * 121,776 overlapping bypass strands do not accumulate into a wall. Re-colouring a link inside a
 * 0.013 batch cannot make it bright — the alpha is the ceiling. So highlighted links are MOVED into
 * their own batch at full opacity, drawn last, while the base batches are multiplied down. One
 * extra draw call, and only while a highlight is active.

*/
//  0.13, measured against a real focus rather than chosen. At 0.22 the 41 lit edges of a typical
//  Ask answer were legible but competed with 162,118 dimmed ones, because dimming is MULTIPLICATIVE
//  on already-low alphas and the surviving mass is what the eye integrates. The context still reads
//  as a silhouette at 0.13 — which is all it needs to do, since its job is to say "here is where
//  this sits", not to remain readable in its own right.
const HIGHLIGHT_DIM = 0.13;
/*
* Non-highlighted node spheres multiply their class colour by this. Slightly BLUER than a neutral
 *  grey so the dimmed mass recedes as background rather than reading as a desaturated copy of the
 *  foreground — the same reason the bypass palette was pulled off the class hues.
*/
const NODE_DIM = new THREE.Color(0.17, 0.19, 0.24);
const NODE_FULL = new THREE.Color(1, 1, 1);
const HIGHLIGHT_OPACITY_DARK = 0.95;
const HIGHLIGHT_OPACITY_LIGHT = 0.92;

/*
 * RADIAL SATURATION — the containment bound, applied to the PICTURE rather than to the layout.
 *  Why this is not a force, measured 2026-08-16. At tier=all the simulation settles far outside
 * `PLANE_RADIUS` — the layers were swept at 6,072 nodes and the full graph is 16,509, so every
 * layer carries 2-4x the charge the trap was balanced against. Per-class in-plane radius against a
 * 2,700 bound: Microbe p50 1,839 / p95 17,811, Transporter p95 27,437, worst max 41,650. No camera
 * pose frames that, and every layer bleeds through every other — the hairball.
 * Stiffening the trap to fix it was tried and DIVERGED: worst-class max went 41,650 -> 624,007,
 * because d3 integrates with explicit Euler and a displacement-proportional force overshoots into
 * a runaway. `FullGraph.tsx` carries the full record at the trap's call site, and this repository
 * had already learned the same lesson once on the elliptical-trap attempt.
 *  A monotonic saturating map has no such failure mode, because there is nothing to integrate.
 *     r' = R · tanh(r / R)       r=0 -> 0 ·  r=R -> 0.76R  ·  r->inf -> R
 * `tanh` rather than the simpler `r/(R+r)`, and the difference is where it matters: `r/(R+r)` maps
 * a node sitting exactly ON its disc boundary to HALF the radius, so it would compress the layers
 * that settled correctly just as hard as the ones that escaped. `tanh` is identity to first order
 * (r' = r - r³/3R² ...), so a node at 0.5R moves 8% and a node at 6R is pinned to the rim.
 * Properties that make it the right instrument rather than merely a convenient one:
 *   · bounded by construction. r' < R for every finite r, so a node 600,000 units out is inside the
 *     disc this frame — no settling, no ticks, no tuning.
 *   · STRICTLY MONOTONIC, so it cannot reorder anything. Two nodes that settled at different radii
 *     keep their order and their side; the community wedges and the evidence gradient survive.
 *   · smooth and asymptotic, so there is no boundary to pile on. The hard clamp this layout shipped
 *     once put 46% of the Microbe layer in a single radial bin; a saturating curve has no such
 *     surface, it just compresses the far tail hardest — which is exactly the tail that is noise.
 *   · identity-preserving near the centre at first order (r' ~ r for r << R), so the well-settled
 *     core of every layer — the part the original sweep got right — is barely touched.
 *  It must be applied in exactly one place. Node spheres, link curves and the CLICK TEST all have
 * to read the same coordinates, or the graph renders in one geometry and is picked in another. That
 * is why `update()` writes a display-position cache that every consumer reads, rather than each
 * call site squashing for itself.

*/
export function radialSquash(
  x: number, z: number, R: number, ref: number = R,
): { x: number; z: number } {
  const r = Math.hypot(x, z);
  if (r < 1e-6 || R <= 0) return { x, z };
  //  `ref` sets where the knee sits, `R` sets the ceiling. Separating them is what keeps the map
  //  structure-preserving on a layout whose absolute scale is not known in advance — see the call
  //  site in `update()` for the measurement that forced the split.
  const s = (R * Math.tanh(r / Math.max(1e-6, ref))) / r;
  return { x: x * s, z: z * s };
}

const endId = (v: unknown): string =>
  v == null ? "" : typeof v === "object" ? String((v as { id?: unknown }).id ?? "") : String(v);

/*
 * Per-link angular offset in [-1, 1].
 *  A pure function of the link index, and that is load-bearing for picking, not just for stable
 * screenshots. `update()` draws the curve and `pick()` has to reproduce the SAME curve to hit-test
 * it; if the jitter came from `Math.random()` or from a per-batch counter, the two would compute
 * different control points and the click target would sit somewhere the line was never drawn.
 * Deriving it from the link index means both call sites get the same answer with no shared state.

*/
export function linkJitter(i: number): number {
  const h = Math.sin(i * 12.9898 + 78.233) * 43758.5453;
  return (h - Math.floor(h)) * 2 - 1;
}

/*
* The library's own radius law, replicated: r = cbrt(val) * nodeRelSize, val = 1 + sqrt(degree).
*/
const radiusOf = (degree: number) => Math.cbrt(1 + Math.sqrt(degree || 0)) * NODE_REL_SIZE;


export class BatchedGraph {
  private scene: THREE.Scene | null = null;
  private group = new THREE.Group();
  /*
   *  Node meshes live in their own sub-group, and that is a bug fix, not tidiness.
   * The first version removed meshes by iterating a tracking `Map`. `dispose()` cleared that Map
   * but removed only the OUTER group from the scene — so the meshes stayed children of the group.
   * React StrictMode runs effects mount → unmount → mount in dev, so `dispose()` emptied the Map,
   * the next `setData()` found nothing to remove, and added a SECOND full set of meshes into a
   * group that still held the first. Measured: every class mesh present twice, triangles 279,120 →
   * 558,240, while the draw-call count looked fine at 13 — the defect hid behind the metric being
   * optimised. Owning a sub-group means removal is `clear()` and cannot drift from tracking.

*/
  private nodeGroup = new THREE.Group();
  private meshes = new Map<string, THREE.InstancedMesh>();
  private geom = nodeGeometry();
  /*
* One entry per LINK_BATCHES row: the object, its position buffer, and the link indices it
   *  draws. Kept parallel so `update()` can rewrite a batch without re-deriving membership.
*/
  private lineBatches: {
    obj: THREE.LineSegments; pos: Float32Array; idx: number[];
    opacityDark: number; opacityLight: number;
  }[] = [];
  private focusRing: THREE.Mesh | null = null;

  /*
* Render order per class, so an instance index maps back to a node.
*/
  private byClass = new Map<string, BatchNode[]>();
  private nodes: BatchNode[] = [];
  private links: BatchLink[] = [];
  /*
* Parallel to `links`: route + span, resolved in `setData` and read on every tick.
*/
  private geomOf: LinkGeom[] = [];
  private nodeById = new Map<string, BatchNode>();
  /*
   * DISPLAY POSITIONS — the squashed coordinates everything downstream reads.
   *  One cache, three consumers (node meshes, link curves, the click test). Squashing at each
   * call site independently would be three derivations of one geometry, and the first time they
   * disagreed the graph would render where it cannot be clicked — silently, because both halves
   * would look individually correct. Written once per tick at the top of `update()`.

*/
  private disp = new Map<string, { x: number; y: number; z: number }>();
  /*
* Per-class disc radius, supplied by the layout owner. Falls back to the global ceiling.
*/
  private layerR = new Map<string, number>();
  private focusId: string | null = null;
  /*
* Null = nothing selected, everything at full brightness. Non-null = these ids are lit and the
   *  rest of the graph is dimmed. Never an EMPTY set from a caller — see `setHighlight`.
*/
  private highlightIds: Set<string> | null = null;
  /*
* Cached so `buildLinkBatches` can pick the right opacity without it being threaded through.
*/
  private dark = true;
  private displayOverride: ReadonlyMap<string, {x: number; y: number; z: number}> | null = null;
  private nodeScale = 1;
  private connectionSelection: ReadonlySet<string> | null = null;

  setDisplayPositions(positions: ReadonlyMap<string, {x: number; y: number; z: number}> | null) {
    this.displayOverride = positions;
    this.update();
  }

  /*
* null shows all edges; an empty selection intentionally shows none.
*/
  setConnectionSelection(ids: ReadonlySet<string> | null) {
    this.connectionSelection = ids;
    this.buildLinkBatches();
  }

  private connectionShown(i: number) {
    const selected = this.connectionSelection, l = this.links[i];
    return selected === null || selected.has(endId(l.source)) || selected.has(endId(l.target));
  }

  /*
* Atlas adds a readable base radius; degree still orders sizes. Shared by mesh, ring and picker.
*/
  private nodeRadius(degree: number) {
    const radius = radiusOf(degree) * this.nodeScale;
    return this.displayOverride ? Math.max(14, radius + 11) : radius;
  }

  drawnConnectionCount() {
    return this.lineBatches.reduce((sum, b) => sum + b.idx.length, 0);
  }

  private mat = new THREE.Matrix4();
  private vec = new THREE.Vector3();
  /*
* Scratch output of `control()`. Fields rather than a returned object: it runs per link per
   *  tick, and an allocation there is garbage during exactly the frames that must stay smooth.
*/
  private _cx = 0; private _cy = 0; private _cz = 0;

  constructor() {
    this.group.name = "evidence-graph-batched";
    this.group.renderOrder = 1;
    this.nodeGroup.name = "evidence-graph-nodes";
    this.group.add(this.nodeGroup);
  }

  /*
   *  The layer rings and sector arcs were removed (2026-08-16, operator-reported).
   * They rendered as 8 hairline rims plus 100 short arcs, and on screen the arcs read as a DASHED
   * ring — each continent's wedge is a separate segment with a deliberate gap beside it, which at
   * a distance is indistinguishable from a dotted line drawn for no reason. They were also not
   * doing the job they were kept for: at PLANE_RADIUS 1600 against LAYER_GAP 200 the discs overlap
   * about 4x in projection, so the rims did not trace 8 readable planes — they traced 8 nested
   * ellipses over one continuous mass.
   *  What this costs, stated rather than quietly dropped. `spine.ts` records that the non-overlap
   * invariant (2R*sin0 < GAP*cos0) was deliberately abandoned for aspect ratio, on the argument
   * That the plates would carry layer separation instead. With them gone, nothing does: the Y
   * ordering is still correct in the data and still pinned by `fy`, but there is no longer any
   * visual cue marking where one layer ends. Restoring readable layers needs a geometry change
   * (a smaller radius or a larger gap), not another annotation.

*/

  attach(scene: THREE.Scene) {
    if (this.scene === scene) return;
    this.scene?.remove(this.group);
    this.scene = scene;
    scene.add(this.group);
  }

  /*
* Rebuild geometry for a new filtered set. Cheap enough to run on every filter change.
   *  `layerR` is the per-class disc radius the LAYOUT is targeting — supplied rather than
   *  re-derived, so the containment map and the simulation's own trap read one number.
*/
  setData(nodes: BatchNode[], links: BatchLink[], dark: boolean, layerR?: Map<string, number>) {
    this.nodes = nodes;
    this.links = links;
    this.nodeScale = sparseNodeScale(nodes.length);
    this.nodeById = new Map(nodes.map((n) => [n.id, n]));
    this.layerR = layerR ?? new Map();

    //  ── nodes: one InstancedMesh per class ────────────────────────────────────────────────────
    //  Dispose via the tracking map, but REMOVE via the sub-group, so a stale/emptied map can never
    //  leave orphaned meshes behind (see the `nodeGroup` note above).
    for (const m of this.meshes.values()) {
      m.dispose();
      (m.material as THREE.Material).dispose();
    }
    this.meshes.clear();
    this.nodeGroup.clear();
    this.byClass.clear();

    for (const n of nodes) {
      const c = n.cls || "Unknown";
      if (!this.byClass.has(c)) this.byClass.set(c, []);
      this.byClass.get(c)!.push(n);
    }
    for (const [cls, list] of this.byClass) {
      const material = new THREE.MeshLambertMaterial({
        color: new THREE.Color(CLASS_COLOR[cls as SpineClass] ?? CLASS_COLOR.Unknown),
        transparent: true,
        //  Sparse bounded views (Entity Focus) draw nodes fully opaque; the full map keeps 0.92.
        opacity: densityBoost(links.length) > 1.5 ? 1 : 0.92,
        //   Required for per-node dimming, and it is why `this.geom` carries a unit `color`
        //  attribute (see the constructor). Highlight needs to dim ONE node and not its class, and
        //  the material colour is per-CLASS — so the only per-instance channel available is
        //  `InstancedMesh.setColorAt`, which three.js multiplies into `vColor`. That product only
        //  reaches `diffuseColor` when the material declares `vertexColors`, and with the flag set
        //  but no `color` attribute on the geometry WebGL supplies (0,0,0) for the missing attribute
        //  and every node renders BLACK. The unit attribute makes the identity case correct, so
        //  instance colour alone decides brightness.
        vertexColors: true,
      });
      const mesh = new THREE.InstancedMesh(this.geom, material, list.length);
      mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      //  The simulation moves nodes far outside any bounds three.js could precompute, and a stale
      //  bounding sphere makes the whole class vanish under frustum culling.
      mesh.frustumCulled = false;
      mesh.name = `nodes:${cls}`;
      //  Allocate the instance-colour buffer up front at full brightness. Doing it lazily inside
      //  `setHighlight` would mean the FIRST highlight allocates mid-interaction and, worse, that a
      //  graph which has never been highlighted has a null buffer some other reader could trip on.
      //   Re-apply the active highlight, don't reset to full. A filter change rebuilds these
      //  meshes, and initialising them all bright while `buildLinkBatches` below still dims the
      //  links would leave the view half-highlighted — every node lit, every edge faded — which
      //  reads as a rendering fault rather than as a selection. The two must be decided by the same
      //  `highlightIds`, at every entry point.
      const hlNow = this.highlightIds;
      for (let i = 0; i < list.length; i++) {
        mesh.setColorAt(i, !hlNow || hlNow.has(list[i].id) ? NODE_FULL : NODE_DIM);
      }
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
      this.meshes.set(cls, mesh);
      this.nodeGroup.add(mesh);
    }

    //  ── ROUTE + SPAN, resolved once for every link ───────────────────────────────────────────
    //  Both need the ENDPOINT CLASSES, which live on the node objects rather than on the link, so
    //  this is the one place with cheap access to both. `update()` then reads a plain array.
    this.geomOf = new Array(links.length);
    for (let i = 0; i < links.length; i++) {
      const l = links[i];
      const a = this.nodeById.get(endId(l.source));
      const b = this.nodeById.get(endId(l.target));
      this.geomOf[i] = {
        route: routeOf(l.tier, b?.cls),
        span: layerSpan(a?.cls, b?.cls),
      };
    }

    this.dark = dark;
    this.buildLinkBatches();
    this.update();
  }

  /*
   * Build (or rebuild) every link batch from `this.links`, `this.geomOf` and `this.highlightIds`.
   *  One builder, two entry points — `setData` for a new filtered set, `setHighlight` for a new
   * selection. A separate "recolour for highlight" path would be a second derivation of batch
   * membership, and the moment the two disagreed a link would be drawn by one batch and coloured by
   * another. Rebuilding wholesale costs one O(links) pass on a user-initiated action, which is a
   * few milliseconds against a 162,159-link graph and never runs per frame.

*/
  private buildLinkBatches() {
    const links = this.links;
    const dark = this.dark;
    const hl = this.highlightIds;

    for (const b of this.lineBatches) {
      this.group.remove(b.obj);
      b.obj.geometry.dispose();
      (b.obj.material as THREE.Material).dispose();
    }
    this.lineBatches = [];

    //  A link is lit when BOTH endpoints are lit. Anything looser lights every edge leaving the
    //  selection, which for a hub is thousands of edges and defeats the point of selecting.
    const litLink = (i: number): boolean => {
      if (!hl) return false;
      return hl.has(endId(links[i].source)) && hl.has(endId(links[i].target));
    };

    //  The base specs, plus a highlight batch when a selection is active. The highlight batch is
    //  LAST in draw order and full opacity — see the HIGHLIGHT_DIM note for why a colour change
    //  inside a 0.013-alpha batch could never have produced "lit".
    const specs: {
      key: string; route: EdgeRoute | null; min: number; max: number;
      opacityDark: number; opacityLight: number; order: number;
    }[] = LINK_BATCHES.map((b) => ({
      key: b.key, route: b.route as EdgeRoute, min: b.min, max: b.max,
      opacityDark: boostedOpacity(b.opacityDark, links.length) * (hl ? HIGHLIGHT_DIM : 1),
      opacityLight: boostedOpacity(b.opacityLight, links.length) * (hl ? HIGHLIGHT_DIM : 1),
      order: b.order,
    }));
    if (hl) {
      specs.push({ key: "highlight", route: null, min: 0, max: Infinity,
                   opacityDark: HIGHLIGHT_OPACITY_DARK, opacityLight: HIGHLIGHT_OPACITY_LIGHT,
                   order: 9 });
    }

    const col = new THREE.Color();
    for (const spec of specs) {
      //  Membership is decided ONCE here, not per frame. `support` is absent on some payloads and
      //  an absent count is treated as 1 — the conservative reading, since an edge whose support we
      //  cannot see must not be promoted into the emphasised band.
      const idx: number[] = [];
      for (let i = 0; i < links.length; i++) {
        //   The highlight batch claims its links exclusively. A lit link must appear in exactly
        //  ONE batch: leaving it in its base batch as well would draw it twice, once dimmed and
        //  once lit, and the dimmed copy sits at the same depth so it muddies the very edge the
        //  user asked to see. `route: null` marks the batch that takes them.
        if (!this.connectionShown(i)) continue;
        const lit = litLink(i);
        if (spec.route === null) { if (lit) idx.push(i); continue; }
        if (lit) continue;
        if (this.geomOf[i].route !== spec.route) continue;
        const s = links[i].support ?? 1;
        if (s >= spec.min && s <= spec.max) idx.push(i);
      }
      if (!idx.length) continue;

      //  CURVE_SEG segments per link ⇒ CURVE_SEG*2 vertices ⇒ CURVE_SEG*6 floats.
      const pos = new Float32Array(idx.length * CURVE_SEG * 6);
      const colors = new Float32Array(idx.length * CURVE_SEG * 6);
      //  The per-link angular offset is no longer cached here: it moved to `linkJitter(linkIndex)`,
      //  a pure function both `control()` and `pick()` call. A cached-per-batch copy would have been
      //  unreachable from the picker, which is indexed by LINK rather than by batch slot — and a
      //  picker computing a different jitter than the renderer hit-tests a curve that was never
      //  drawn. One function, both readers.
      for (let k = 0; k < idx.length; k++) {
        //   Colour carries route, not `strength_tier`. The old encoding spent the one
        //  per-link colour channel on a PMID support count that `app/README.md` forbids presenting
        //  as evidence quality, and that resolves to the same slate on 91.3% of edges — a channel
        //  paying rent on a field it must not be read as. See `strengthColor`'s note in spine.ts.

        //    interior → the SOURCE class's hue, so a rung is identifiable with the node legend that
        //               is already on screen, and the ladder reads as a top-to-bottom colour run.
        //    bypass   → the association's DIRECTION, the property a clinician acts on.
        const li = idx[k];
        const l = links[li];
        if (this.geomOf[li].route === "bypass") {
          col.set(POLARITY_COLOR[polarityOf(l.edge_type)]);
        } else {
          const src = this.nodeById.get(endId(l.source));
          col.set(CLASS_COLOR[(src?.cls as SpineClass) ?? "Unknown"] ?? CLASS_COLOR.Unknown);
        }
        const base = k * CURVE_SEG * 6;
        for (let v = 0; v < CURVE_SEG * 2; v++) {
          colors[base + v * 3 + 0] = col.r;
          colors[base + v * 3 + 1] = col.g;
          colors[base + v * 3 + 2] = col.b;
        }
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
      g.setAttribute("color", new THREE.BufferAttribute(colors, 3));
      const lm = new THREE.LineBasicMaterial({
        vertexColors: true, transparent: true,
        opacity: dark ? spec.opacityDark : spec.opacityLight, depthWrite: false,
      });
      const obj = new THREE.LineSegments(g, lm);
      obj.frustumCulled = false;
      obj.name = `links:batched:${spec.key}`;
      //  Bypass first, interior last, well-supported after faint within each. `depthWrite` is off on
      //  every link material, so with additive-ish blending the LAST drawn wins the eye — which must
      //  be the mechanistic interior, the layer this product exists to show.
      obj.renderOrder = spec.order;
      this.group.add(obj);
      this.lineBatches.push({
        obj, pos, idx, opacityDark: spec.opacityDark, opacityLight: spec.opacityLight,
      });
    }

    this.update();
  }

  setTheme(dark: boolean) {
    this.dark = dark;
    for (const b of this.lineBatches) {
      (b.obj.material as THREE.LineBasicMaterial).opacity = dark ? b.opacityDark : b.opacityLight;
    }
  }

  /*
   * Light a subgraph and dim everything else. `null` clears.
   *  An empty set is treated as `null`, NOT AS "LIGHT NOTHING". A caller that resolves zero
   * entities — an Ask answer whose chain named nothing in this graph, a path search that found no
   * route — would otherwise dim the ENTIRE graph to 22% and light nothing, which reads as the
   * renderer having broken rather than as a query having returned nothing. Failing back to the
   * normal view keeps an empty result legible as an empty result.

*/
  setHighlight(ids: Set<string> | null) {
    const next = ids && ids.size ? ids : null;
    const same = (!next && !this.highlightIds)
      || (!!next && !!this.highlightIds && next.size === this.highlightIds.size
          && [...next].every((id) => this.highlightIds!.has(id)));
    if (same) return;
    this.highlightIds = next;

    //  Nodes: per-instance tint. The class material still carries the hue, so a lit node keeps its
    //  layer colour and a dimmed one is the same hue at low value — the legend stays true in both
    //  states, which a grey-out would break.
    for (const [cls, list] of this.byClass) {
      const mesh = this.meshes.get(cls);
      if (!mesh) continue;
      for (let i = 0; i < list.length; i++) {
        mesh.setColorAt(i, !next || next.has(list[i].id) ? NODE_FULL : NODE_DIM);
      }
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }

    this.buildLinkBatches();
  }

  /*
* The ids currently lit, for callers that need to reason about the selection.
*/
  highlighted(): Set<string> | null { return this.highlightIds; }

  /*
   * Centroid of the lit nodes in DISPLAY space, for a camera move. Null when nothing is lit or
   * none of the lit ids are in this view.
   *  DISPLAY space, not simulation space — the camera has to fly to where the nodes were DRAWN,
   * and `radialSquash` means those are different coordinates. A centroid computed from `n.x/n.z`
   * would aim the camera at empty space, and convincingly so, because the target would be in
   * roughly the right direction and simply too far out.

*/
  highlightCentroid(): { x: number; y: number; z: number; radius: number } | null {
    if (!this.highlightIds) return null;
    let x = 0, y = 0, z = 0, n = 0;
    for (const id of this.highlightIds) {
      const d = this.disp.get(id);
      if (!d) continue;
      x += d.x; y += d.y; z += d.z; n++;
    }
    if (!n) return null;
    x /= n; y /= n; z /= n;
    //  Radius of the lit cloud about its own centroid, so the caller can frame it rather than
    //  guessing a distance that is wrong for both a two-node hop and a 200-node neighbourhood.
    let r = 0;
    for (const id of this.highlightIds) {
      const d = this.disp.get(id);
      if (!d) continue;
      r = Math.max(r, Math.hypot(d.x - x, d.y - y, d.z - z));
    }
    return { x, y, z, radius: r };
  }

  /*
* DEV/PROBE SEAM: the coordinates actually drawn, after radial saturation. A probe that read
   *  `data.nodes[i].x` would measure the SIMULATION and report the picture is unbounded even when
   *  the render is correctly contained — the frame error this instrument exists to avoid.
*/
  displayPositions(): { id: string; cls: string; x: number; y: number; z: number }[] {
    return this.nodes.map((n) => {
      const d = this.disp.get(n.id);
      return { id: n.id, cls: n.cls, x: d?.x ?? 0, y: d?.y ?? 0, z: d?.z ?? 0 };
    });
  }

  /** Read-only framing target, using the exact displayed center and focus-ring radius. */
  focusGeometry(id: string): { position: { x: number; y: number; z: number }; radius: number } | null {
    const node = this.nodeById.get(id), position = this.disp.get(id);
    if (!node || !position) return null;
    return { position: { ...position }, radius: this.nodeRadius(node.degree) * 2.6 };
  }

  /** One-pass, read-only scene context for camera framing; radius is the node sphere, not its ring. */
  *framingSpheres(): IterableIterator<{ id: string; position: { x: number; y: number; z: number }; radius: number }> {
    for (const node of this.nodes) {
      const position = this.disp.get(node.id);
      if (position) yield { id: node.id, position: { ...position }, radius: this.nodeRadius(node.degree) };
    }
  }

  setFocus(id: string | null) {
    this.focusId = id;
    if (!this.focusRing) {
      const m = new THREE.Mesh(
        new THREE.SphereGeometry(1, 12, 12),
        new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.55 }),
      );
      m.frustumCulled = false;
      m.name = "focus-ring";
      this.focusRing = m;
      this.group.add(m);
    }
    this.focusRing.visible = !!id;
    this.update();
  }

  /*
   * Rewrite positions IN PLACE from the simulation's current coordinates.
   * No allocation happens here — the buffers were sized in `setData` and are only overwritten.
   * Called on every engine tick, so allocating would produce garbage-collector pressure exactly
   * during the frames that need to be smooth.

*/
  update() {
    //  ── PASS 0: display positions ────────────────────────────────────────────────────────────
    //  Every consumer below reads `this.disp`, never `n.x/n.z` directly. See the field's note: the
    //  renderer and the picker must agree on where a node IS, and the only way to guarantee that is
    //  to compute it once. Reused objects, no allocation after the first tick.

    //   Normalise by the layer's own spread before saturating, or the map is a ring-maker.
    //  Measured: saturating against the fixed disc radius alone bounded the picture correctly and
    //  DESTROYED it — Microbe came back p50 2,684 against max 2,700, i.e. all 7,584 nodes pressed
    //  into a thin annulus, and Enzyme returned p50 = p95 = max exactly. That is the donut this
    //  layout has already been rebuilt once to escape. The cause is structural rather than a bad
    //  constant: `tanh` only preserves structure BELOW its knee, and the simulation was delivering
    //  radii 5-10x past it, so every node landed on the flat part of the curve where all inputs map
    //  to the same output.

    //  Dividing by the layer's own mean radius first makes the map SCALE-INVARIANT: whatever
    //  absolute scale the simulation happens to settle at, the layer's median lands mid-disc and its
    //  internal structure — the evidence gradient, the community wedges — is preserved as RELATIVE
    //  radius, which is the only thing that was ever readable anyway. The absolute number the
    //  simulation produced carries no meaning; its ordering does, and ordering is what survives.

    //  Mean rather than median: O(n) per tick against a sort, and it only sets a normalisation
    //  constant, so the tail-sensitivity that would disqualify it as a summary statistic is
    //  irrelevant here.
    const sumR = new Map<string, number>();
    const cntR = new Map<string, number>();
    for (const n of this.nodes) {
      const r = Math.hypot(n.x ?? 0, n.z ?? 0);
      sumR.set(n.cls, (sumR.get(n.cls) ?? 0) + r);
      cntR.set(n.cls, (cntR.get(n.cls) ?? 0) + 1);
    }
    for (const n of this.nodes) {
      const R = this.layerR.get(n.cls) ?? PLANE_RADIUS;
      const mean = (sumR.get(n.cls) ?? 0) / Math.max(1, cntR.get(n.cls) ?? 1);
      //  1.9 puts the layer's MEAN radius at tanh(1/1.9) = 0.48 of its disc — filled, not rimmed.

      //   CONTRACT-ONLY: `ref` is floored at R, so this map never MAGNIFIES a layout. Without the
      //  floor, normalising by the layer's own mean makes the transform scale-invariant in both
      //  directions — a layer that settled compactly inside its disc gets inflated to fill it, which
      //  manufactures spread that the simulation did not produce. Caught by the unit tests: a
      //  two-node fixture at x=+-100 rendered at x=-1303, i.e. the renderer moved a node 13x its own
      //  coordinate and the drawn graph no longer matched the layout at all.

      //  With the floor the map is near-identity whenever the layout is already inside its disc
      //  (tanh(r/R) ~ r/R for r << R) and only engages as a normaliser when the layout has escaped —
      //  which is exactly the condition it was built for.
      const ref = Math.max(R, mean > 1e-6 ? mean * 1.9 : R);
      const s = radialSquash(n.x ?? 0, n.z ?? 0, R, ref);
      let d = this.disp.get(n.id);
      if (!d) { d = { x: 0, y: 0, z: 0 }; this.disp.set(n.id, d); }
      const override = this.displayOverride?.get(n.id);
      d.x = override?.x ?? s.x; d.y = override?.y ?? n.y ?? 0; d.z = override?.z ?? s.z;
    }

    for (const [cls, list] of this.byClass) {
      const mesh = this.meshes.get(cls);
      if (!mesh) continue;
      for (let i = 0; i < list.length; i++) {
        const n = list[i];
        const d = this.disp.get(n.id);
        const r = this.nodeRadius(n.degree);
        this.mat.makeScale(r, r, r);
        this.mat.setPosition(d?.x ?? 0, d?.y ?? 0, d?.z ?? 0);
        mesh.setMatrixAt(i, this.mat);
      }
      mesh.instanceMatrix.needsUpdate = true;
    }

    //  ── curved links, evaluated in place ─────────────────────────────────────────────────────
    //   Zero allocation in this loop. It runs on every engine tick, so a `new THREE.Vector3`
    //  here would create garbage during exactly the frames that must stay smooth. Every intermediate
    //  is a plain local number; the quadratic Bezier is expanded by hand rather than via Vector3
    //  helpers for the same reason.
    for (const batch of this.lineBatches) {
      const p = batch.pos;
      for (let k = 0; k < batch.idx.length; k++) {
        const l = this.links[batch.idx[k]];
        //  DISPLAY positions, so a link lands on the sphere the user can see rather than on the
        //  simulation's raw coordinate, which may be far outside the disc.
        const a = this.disp.get(endId(l.source));
        const b = this.disp.get(endId(l.target));
        const ax = a?.x ?? 0, ay = a?.y ?? 0, az = a?.z ?? 0;
        const bx = b?.x ?? 0, by = b?.y ?? 0, bz = b?.z ?? 0;



        //  The first version offset each control point perpendicular to its OWN chord. That fans two
        //  parallel links apart, which is what it was written for, but it does nothing for the real
        //  congestion: thousands of links converging on a handful of central hubs (butyrate has 705
        //  producers; well-supported nodes are pulled to the middle by the evidence gradient). Those
        //  links arrive from every direction and end at the same point, so no per-chord offset can
        //  separate them — they were drawn as one opaque vertical rope through the axis.

        //  Bowing outward from the Y axis instead turns that rope into a hyperboloid: every strand
        //  leaves the axis on its own side and comes back, so the bundle is hollow in the middle
        //  where it used to be solid. The push is strongest for links whose midpoint sits near the
        //  axis — precisely the ones forming the rope — and fades to a gentle arc out at the rim,
        //  where there was never any congestion to relieve.
        const dx = bx - ax, dy = by - ay, dz = bz - az;
        const mx = ax + dx * 0.5, my = ay + dy * 0.5, mz = az + dz * 0.5;
        const mr = Math.hypot(mx, mz);
        const chord = Math.hypot(dx, dy, dz);

        this.control(batch.idx[k], ax, ay, az, bx, by, bz);
        const cx = this._cx, cy = this._cy, cz = this._cz;

        //  Emit CURVE_SEG segments as consecutive vertex PAIRS (LineSegments is a pair list, not a
        //  strip, so each segment repeats its shared endpoint).
        const base = k * CURVE_SEG * 6;
        let x0 = ax, y0 = ay, z0 = az;
        for (let s = 1; s <= CURVE_SEG; s++) {
          const t = s / CURVE_SEG, u = 1 - t;
          const w0 = u * u, w1 = 2 * u * t, w2 = t * t;
          const x1 = w0 * ax + w1 * cx + w2 * bx;
          const y1 = w0 * ay + w1 * cy + w2 * by;
          const z1 = w0 * az + w1 * cz + w2 * bz;
          const o = base + (s - 1) * 6;
          p[o + 0] = x0; p[o + 1] = y0; p[o + 2] = z0;
          p[o + 3] = x1; p[o + 4] = y1; p[o + 5] = z1;
          x0 = x1; y0 = y1; z0 = z1;
        }
      }
      (batch.obj.geometry.getAttribute("position") as THREE.BufferAttribute).needsUpdate = true;
    }

    if (this.focusRing && this.focusId) {
      const n = this.nodeById.get(this.focusId);
      if (n) {
        const r = this.nodeRadius(n.degree) * 2.6;
        const d = this.disp.get(n.id);
        this.focusRing.position.set(d?.x ?? 0, d?.y ?? 0, d?.z ?? 0);
        this.focusRing.scale.set(r, r, r);
      }
    }
  }

  /*
   * The quadratic-bezier control point for one link, in world space, written to `_cx/_cy/_cz`.
   *  One source, two readers — and the second reader is why this is a method rather than inline
   * arithmetic. `update()` draws the curve; `pick()` must hit-test the SAME curve. While the bow
   * was a modest chord-relative offset the picker could get away with testing the straight chord,
   * and it did. Bypass arcs are anchored to `PLANE_RADIUS` instead, so a Microbe->Outcome edge is
   * now drawn thousands of units from its chord: testing the chord would mean clicking the visible
   * arc opens nothing, while clicking empty space in the vacated interior opens an edge drawn
   * somewhere else entirely. The evidence drawer is the protected novelty of this project — a
   * picker that silently addresses phantom geometry is the failure mode that must not ship.
   * Writes to scratch fields rather than returning an object: this runs per link per tick.

*/
  private control(
    li: number,
    ax: number, ay: number, az: number, bx: number, by: number, bz: number,
  ): void {
    const dx = bx - ax, dy = by - ay, dz = bz - az;
    const mx = ax + dx * 0.5, my = ay + dy * 0.5, mz = az + dz * 0.5;
    if (this.displayOverride) {
      const bend = .08 * linkJitter(li);
      this._cx = mx - dz * bend; this._cy = my; this._cz = mz + dx * bend;
      return;
    }
    const mr = Math.hypot(mx, mz);
    const chord = Math.hypot(dx, dy, dz);
    //  1 near the axis, 0 by half the disc radius.
    const openness = 1 - Math.min(1, mr / (PLANE_RADIUS * 0.5));
    const baseAng = mr > 1e-3 ? Math.atan2(mz, mx) : 0;
    const jitter = linkJitter(li);
    const g = this.geomOf[li] ?? { route: "interior" as EdgeRoute, span: 0 };

    if (g.route === "bypass") {
      //   The bypass is routed outside the stack, and the geometry is the argument.

          //  121,776 of 162,159 edges are associations landing directly on Outcome. Drawn as chords
          //  they pass THROUGH every plane they skip, so the mechanistic interior — the layer this
          //  project's scope claim rests on — is buried under long-haul traffic that has nothing to
          //  do with it. That is the hairball, and it is not a density problem: it is a routing
          //  problem, which is why turning opacity down never fixed it.

          //  Pushing the control point to a radius OUTSIDE the widest disc makes the arc leave the
          //  stack, travel around it, and come back down onto Outcome. The interior is vacated by
          //  construction rather than by tuning, and the picture now states something true: this
          //  edge did not go through the mechanism.

          //   The radius is absolute, not a multiple of the chord. Scaling the bow by chord length
          //  (what `interior` does below) would make a Pathway->Outcome arc — a SHORT chord between
          //  adjacent planes — barely leave the axis, so 17,290 of these would stay inside the core
          //  and the interior would not actually clear. Anchoring to `PLANE_RADIUS` guarantees every
          //  bypass arc clears the disc regardless of how far its endpoints happen to sit apart.
      const reach = PLANE_RADIUS * (BYPASS_R0 + BYPASS_R1 * (g.span / MAX_SPAN));
      //  A narrow angular jitter only: the arc keeps its own radial direction so the community
      //  wedges stay legible, and a family of arcs from one sector reads as one sweep rather
      //  than as a ring. Wider than this and the five Outcome lanes smear into a shell.
      const ang = baseAng + jitter * 0.22;
      this._cx = Math.cos(ang) * reach;
      this._cy = my;
      this._cz = Math.sin(ang) * reach;
    } else {
      //  Deterministic per-link angular offset. WITHOUT IT every central link would bow along
      //  the same radial direction and the rope would become a fan — one plane instead of one
      //  line, which is no less opaque.
      const spread = jitter * (0.30 + 1.45 * openness);
      const ang = baseAng + spread;
      const bow = chord * CURVE_BOW * (1 + INTERIOR_OPENNESS_BOOST * openness);
      this._cx = mx + Math.cos(ang) * bow;
      this._cy = my;
      this._cz = mz + Math.sin(ang) * bow;
    }
  }

  /*
   * SCREEN-SPACE PICKING.
   *  The library's raycast cannot survive batching — a merged LineSegments has no per-link
   * Object3D to hit, so `onLinkClick` would silently stop firing and the evidence drawer, which is
   * the protected novelty of this whole project, would quietly die.
   * The design called for a GPU id-buffer pick. This is a CPU screen-space pick instead, and the
   * reason is worth recording: an id-buffer encodes indices as exact RGB values, and three.js
   * applies output colour-space conversion and tone mapping on the way to the framebuffer, so the
   * bytes read back are not reliably the bytes written unless the render target is configured to
   * bypass both. That is a subtle, silent failure mode on a path that must never fail silently.
   * This runs ONLY on click, never per frame, and its cost is bounded by ONE projection per node
   * (8,594 today) plus one 2-D point-to-segment test per link (67,762) — a few milliseconds in a
   * click handler, against a 16 ms frame budget it never touches.
   * Nodes win ties: a node sits on top of every link that terminates on it, and clicking a visible
   * sphere must not open the drawer for an edge hidden behind it.

*/
  pick(
    px: number, py: number, width: number, height: number, camera: THREE.Camera,
  ): { type: "node"; node: BatchNode } | { type: "link"; link: BatchLink; index: number } | null {
    const proj = new Map<string, { x: number; y: number; r: number; depth: number }>();
    const v = this.vec;

    for (const n of this.nodes) {
      //  DISPLAY position — the picker must address what was drawn, not what the simulation holds.
      const dp = this.disp.get(n.id);
      v.set(dp?.x ?? 0, dp?.y ?? 0, dp?.z ?? 0).project(camera);
      if (v.z < -1 || v.z > 1) continue;   //  behind the camera or beyond the far plane
      const sx = (v.x * 0.5 + 0.5) * width;
      const sy = (-v.y * 0.5 + 0.5) * height;
      //  World radius → screen radius, via a point offset one radius along camera-right.
      const worldR = this.nodeRadius(n.degree);
      const edge = new THREE.Vector3(dp?.x ?? 0, dp?.y ?? 0, dp?.z ?? 0);
      const right = new THREE.Vector3().setFromMatrixColumn(camera.matrixWorld, 0);
      edge.addScaledVector(right, worldR).project(camera);
      const ex = (edge.x * 0.5 + 0.5) * width;
      const ey = (-edge.y * 0.5 + 0.5) * height;
      proj.set(n.id, { x: sx, y: sy, r: Math.max(3, Math.hypot(ex - sx, ey - sy)), depth: v.z });
    }

    //  ── nodes first ───────────────────────────────────────────────────────────────────────────
    let bestNode: { n: BatchNode; d: number; depth: number; normalized: number } | null = null;
    for (const n of this.nodes) {
      const p = proj.get(n.id);
      if (!p) continue;
      const d = Math.hypot(px - p.x, py - p.y);
      const normalized = d / p.r;
      //  Coplanar Atlas dots overlap after the legibility enlargement: tiny depth differences
      //  cannot decide intent. Prefer the nearest normalized center; retain 3D depth ordering.
      const better = !bestNode || (this.displayOverride
        ? normalized < bestNode.normalized - 1e-9 || (Math.abs(normalized-bestNode.normalized) <= 1e-9 && p.depth < bestNode.depth)
        : p.depth < bestNode.depth);
      if (d <= p.r && better) bestNode = { n, d, depth: p.depth, normalized };
    }
    if (bestNode) return { type: "node", node: bestNode.n };

    //  ── then links, on the curve that was actually drawn ─────────────────────────────────────
    //   This used to test the straight chord, and that stopped being an acceptable approximation
    //  the moment bypass arcs were anchored to `PLANE_RADIUS`: a Microbe->Outcome edge is drawn
    //  thousands of world units from its own chord, so chord-testing would make the visible arc
    //  unclickable AND make empty interior space open an unrelated edge's drawer. Both failures are
    //  silent — the drawer opens with a real sentence, just not the one under the cursor.

    //  The control point is projected ONCE per link and the Bezier is then evaluated in SCREEN
    //  space. That is an approximation (projection is not affine, so the projected control point is
    //  not exactly the control point of the projected curve) but the error is far below the 6 px
    //  tolerance at this camera distance, and it costs one extra projection per link instead of
    //  CURVE_SEG of them.
    const TOL = 6;   //  px; a 1px line needs a forgiving hit target
    let bestLink: { link: BatchLink; index: number; d: number } | null = null;
    const cv = new THREE.Vector3();
    for (let i = 0; i < this.links.length; i++) {
      if (!this.connectionShown(i)) continue;
      const l = this.links[i];
      const an = this.disp.get(endId(l.source));
      const bn = this.disp.get(endId(l.target));
      const a = proj.get(endId(l.source));
      const b = proj.get(endId(l.target));
      if (!a || !b || !an || !bn) continue;

      //  Cheap reject: the curve never leaves the bounding box of {a, b, control}, and the control
      //  point's screen position is unknown until projected — so bound on the chord first, widened
      //  by the maximum bow this route can produce. Skips the projection for the vast majority.
      this.control(i, an.x, an.y, an.z, bn.x, bn.y, bn.z);
      cv.set(this._cx, this._cy, this._cz).project(camera);
      const ccx = (cv.x * 0.5 + 0.5) * width;
      const ccy = (-cv.y * 0.5 + 0.5) * height;

      let x0 = a.x, y0 = a.y, best = Infinity;
      for (let s = 1; s <= CURVE_SEG; s++) {
        const t = s / CURVE_SEG, u = 1 - t;
        const w0 = u * u, w1 = 2 * u * t, w2 = t * t;
        const x1 = w0 * a.x + w1 * ccx + w2 * b.x;
        const y1 = w0 * a.y + w1 * ccy + w2 * b.y;
        const d = pointSegmentDistance(px, py, x0, y0, x1, y1);
        if (d < best) best = d;
        x0 = x1; y0 = y1;
      }
      if (best <= TOL && (!bestLink || best < bestLink.d)) {
        bestLink = { link: l, index: i, d: best };
      }
    }
    return bestLink ? { type: "link", link: bestLink.link, index: bestLink.index } : null;
  }

  dispose() {
    this.scene?.remove(this.group);
    for (const m of this.meshes.values()) {
      m.dispose();
      (m.material as THREE.Material).dispose();
    }
    this.meshes.clear();
    this.nodeGroup.clear();          //  ← the line whose absence duplicated the whole node set
    for (const b of this.lineBatches) {
      b.obj.geometry.dispose();
      (b.obj.material as THREE.Material).dispose();
      this.group.remove(b.obj);
    }
    this.lineBatches = [];
    if (this.focusRing) {
      this.focusRing.geometry.dispose();
      (this.focusRing.material as THREE.Material).dispose();
      this.group.remove(this.focusRing);
      this.focusRing = null;
    }
    //  Replace rather than merely dispose: React StrictMode calls dispose() and then re-runs the
    //  mount effect on the SAME instance, so a disposed shared geometry would be handed to the next
    //  InstancedMesh. Leaving a live one here keeps the object reusable by construction.
    this.geom.dispose();
    this.geom = nodeGeometry();
    this.scene = null;
  }
}

export function pointSegmentDistance(
  px: number, py: number, ax: number, ay: number, bx: number, by: number,
): number {
  const dx = bx - ax;
  const dy = by - ay;
  const len2 = dx * dx + dy * dy;
  if (len2 === 0) return Math.hypot(px - ax, py - ay);
  let t = ((px - ax) * dx + (py - ay) * dy) / len2;
  t = t < 0 ? 0 : t > 1 ? 1 : t;
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}
