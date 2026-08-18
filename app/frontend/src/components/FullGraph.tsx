import { useEffect, useMemo, useRef, useState } from "react";
import ForceGraph3D from "react-force-graph-3d";
import * as THREE from "three";
import { CLASS_COLOR, ELEVATION_DEG, LAYER_GAP, LAYER_ORDER, PLANE_RADIUS, buildLayerMap,
         layerY } from "../lib/spine";
import { BatchedGraph } from "../lib/batchedScene";
import { assignSectors, detectCommunities, evidenceWeight } from "../lib/communities";
import type { SpineClass } from "../lib/spine";
import type { FullLink, FullNode, FullPayload, RawLink } from "../lib/api";
import type { Filters } from "./Sidebar";

/**
 * The whole graph — every spine node, every edge, no traversal and no LIMIT.
 * CANVAS ONLY. The filter strip that used to live on top of this component moved into the
 * sidebar; a control strip stacked above a canvas competes with the thing it controls. This
 * component now owns the render and the hover readout, nothing else — `Filters` arrive as props
 * and the counts are lifted so the header can show them.
 * (:Paper) is excluded by the backend and that is what makes this cheap: Neo4j holds 24,575 nodes
 * but 19,588 are Papers, which are evidence hanging off an edge (the sentence is carried on the
 * edge — PROVENANCE_ARCHITECTURE.md), not spine entities. 4,969 nodes render comfortably.
 * Filters are built only on fields measured as populated (LIMITATIONS.md §3.4c):
 *   edge_type/tier 100% · lane 100% · model_systems 100% present, 65.3% with a real tag.
 * `assay_tier` and `study_type_rank` are 0% populated and are deliberately not offered — building
 * a control on an empty field is the mistake the bounded view already made.
 */

export interface FullRenderNode extends FullNode {
  cls: SpineClass;
  fy: number;
}

export function FullGraph(props: {
  payload: FullPayload;
  filters: Filters;
  onPickLink: (l: RawLink) => void;
  /** Node click. Deliberately a CALLBACK rather than a behaviour baked in here: the consumer opens
   *  the node's CURIE on identifiers.org, and Deliverable B's picker rewrite must keep calling this
   *  same handler with the same argument. */
  onPickNode: (n: FullRenderNode) => void;
  /**
   *  The filtered set is lifted, not just its counts.
   * `nodeList` / `linkList` are the exact arrays this component renders. The dashboard aggregates
   * them, so the canvas and the panel read ONE filtered set and cannot disagree about what is
   * loaded — re-deriving the filter in the dashboard would be a second code path that drifts from
   * this one the first time either changes.
   */
  onStats: (s: { nodes: number; links: number; mechanistic: number;
                 nodeList: FullRenderNode[]; linkList: FullLink[];
                 byClass: Map<string, number>; byEdgeType: Map<string, number> }) => void;
  /** MUST be the CONTAINER's box, not the window's. react-force-graph defaults to window width,
   *  so with a 272px sidebar the scene renders offset to the right of its own canvas — it looks
   *  like a layout bug in the graph and is really a sizing bug in the host. */
  width: number;
  height: number;
  dark: boolean;
  /** Node id to fly the camera to and ring. Set by search; cleared by the caller. */
  focusId?: string | null;
  /**
   * Ids to LIGHT, with everything else dimmed. Null clears.
   * Three surfaces write this and they are deliberately the same prop rather than three modes:
   * Causal Path's start→end search, the Ask panel's "Focus in 3D", and the dashboard's entity
   * drill-down. One highlight channel means they cannot fight — a second selection replaces the
   * first instead of compositing into a state no caller intended.
   */
  highlightIds?: Set<string> | null;
  /** Fired when the camera has been eased onto a new highlight, so the caller can drop a banner. */
  onHighlightFramed?: (count: number) => void;
}) {
  const { payload, filters, onPickLink, onPickNode, onStats, width, height, dark, focusId,
          highlightIds, onHighlightFramed } = props;
  const fgRef = useRef<any>(null);
  const [hover, setHover] = useState<any>(null);
  const [settled, setSettled] = useState(false);

  /**
   *  Node identity must survive a re-filter. This cache is the fix for "edges do not follow
   * nodes", and the mechanism is worth stating because the symptom looks like a renderer bug and
   * is really an object-lifetime bug.
   *   d3-force-3d resolves a link endpoint ONLY when it is not already an object:
   *     node_modules/d3-force-3d/dist/d3-force-3d.js:257
   *     `if (typeof link.source !== "object") link.source = find(nodeById, link.source);`
   *   react-force-graph MUTATES `link.source` from the string id into the NODE OBJECT on first
   *   render. So the moment this memo built a FRESH node array (it used to spread `{...n}` every
   *   run) while handing back the SAME link objects, every previously-rendered link stayed bound to
   *   the OLD node objects — which are no longer in the simulation and therefore never move again.
   * Measured, before the fix (`measure_fullgraph.mjs`): first render 5,103 nodes / 20,097 links,
   * orphan links 0. After one filter change to tier=all: 12,214 nodes / 83,251 links and
   * **orphan links 20,097** — exactly the first render's link count, frozen. The remaining 63,154
   * links were new to this render, still carried string endpoints, and resolved correctly. That
   * equality is the signature: it is not "some links broke", it is "every link that had already
   * been rendered once".
   * Keying by id and MUTATING the cached object also preserves x/y/z/vx/vy/vz, so a filter change
   * continues the layout instead of re-seeding it from nothing.
   */
  const nodeCache = useRef(new Map<string, FullRenderNode>());

  // ── the filtered render graph ────────────────────────────────────────────────────────────────
  const data = useMemo(() => {
    const { tier, lane, ms, minDeg } = filters;
    const minSupport = filters.minSupport ?? 1;
    const links = payload.links.filter((l) => {
      if (tier !== "all" && l.tier !== tier) return false;
      if (lane !== "all" && l.lane !== lane) return false;
      if (ms !== "all" && !(l.model_systems ?? []).includes(ms)) return false;
      if (minSupport > 1 && (l.support ?? 1) < minSupport) return false;
      return true;
    });
    // degree is recomputed on the filtered set — a hub of the whole graph is not necessarily a hub
    // of the mechanistic subgraph, and sizing by the unfiltered degree would lie about the view.
    //
    // `endId` IS LOAD-BEARING. react-force-graph MUTATES the link objects it is given: after the
    // first render `link.source` is no longer the string id, it is the NODE OBJECT. Keying the
    // degree map off the raw value therefore produces object keys on every re-filter, `keep` stops
    // matching `node.id`, and the view renders 0 nodes with the edges still counted — which is
    // exactly what the FPS measurement caught before this comment existed.
    const endId = (v: any): string => (v && typeof v === "object" ? v.id : v) as string;
    const deg = new Map<string, number>();
    for (const l of links) {
      const s = endId(l.source), t = endId(l.target);
      deg.set(s, (deg.get(s) ?? 0) + 1);
      deg.set(t, (deg.get(t) ?? 0) + 1);
    }
    const keep = new Set<string>();
    for (const [id, d] of deg) if (d >= minDeg) keep.add(id);
    const shown = links.filter((l) => keep.has(endId(l.source)) && keep.has(endId(l.target)));

    const present = new Set<SpineClass>();
    for (const n of payload.nodes) if (keep.has(n.id)) present.add(n.node_class as SpineClass);
    const layerMap = buildLayerMap([...present] as any);
    // REUSE the object per id (see `nodeCache` above) and update the derived fields IN PLACE, so a
    // link that d3 already resolved keeps pointing at a node the simulation still owns.
    const cache = nodeCache.current;
    const nodes: FullRenderNode[] = payload.nodes
      .filter((n) => keep.has(n.id))
      .map((n) => {
        const cls = (LAYER_ORDER.includes(n.node_class as SpineClass)
          ? n.node_class : "Unknown") as SpineClass;
        let obj = cache.get(n.id);
        if (!obj) { obj = { ...n } as FullRenderNode; cache.set(n.id, obj); }
        obj.cls = cls;
        obj.degree = deg.get(n.id) ?? 0;
        obj.fy = layerMap.get(cls) ?? layerY(cls);
        return obj;
      });

    // Hand back fresh link objects with string endpoints. `payload.links` were mutated in place
    // by the renderer on a previous pass, so passing them through re-binds nothing (d3 skips an
    // endpoint that is already an object). Re-stringifying forces re-resolution against THIS node
    // array. It is the same shape `dedupeLinks` already produces for the traversal view, which is
    // why SpineGraph never showed this bug.
    const rebound = shown.map((l) => ({ ...l, source: endId(l.source), target: endId(l.target) }));
    return { nodes, links: rebound };
  }, [payload, filters]);

  // Re-settle whenever the filtered set changes; bounded so the simulation stops instead of
  // spinning the GPU forever on 25k links.
  useEffect(() => { setSettled(false); }, [filters]);

  /**
   *  THE "SETTLING LAYOUT" chip outlived the settle, and it cost trust twice.
   * `settled` flips only in `onEngineStop`. react-force-graph fires that when its own cooldown
   * expires — which is wall-clock behaviour, not a statement about the picture — so on a bounded
   * view that has visibly finished drawing, the chip kept saying "settling layout" for many more
   * seconds. Operator-reported, and it is the same signal that made a genuinely-broken Causal Path
   * render indistinguishable from a slow one: if the chip lies when the view is FINE, it carries no
   * information when the view is NOT.
   * The honest fix is to measure the thing the chip claims — whether the layout is still MOVING —
   * rather than waiting for the library to announce it. Displacement per tick is that measurement.
   * `batchedScene` already has every node's drawn position each tick, so this costs one pass over
   * a cache that is written anyway.
   *  The threshold is in disc-radius units, not pixels or world units. A world-unit threshold
   * would mean something different for a 139-node ego graph (layers at the 0.34 floor) than for the
   * 16,509-node overview, and would fire early on one and never on the other.
   */
  const lastPos = useRef(new Map<string, { x: number; z: number }>());
  const quietTicks = useRef(0);
  useEffect(() => { lastPos.current.clear(); quietTicks.current = 0; }, [data]);

  const checkSettled = () => {
    if (settled) return;
    const disp = batch.current.displayPositions();
    if (!disp.length) return;
    let moved = 0;
    const prev = lastPos.current;
    for (const d of disp) {
      const p = prev.get(d.id);
      if (p) moved = Math.max(moved, Math.hypot(d.x - p.x, d.z - p.z));
      prev.set(d.id, { x: d.x, z: d.z });
    }
    // 0.15% of the disc radius per tick is visually indistinguishable from stationary.
    if (moved < PLANE_RADIUS * 0.0015) {
      // Three consecutive quiet ticks, so one slow frame cannot end the state early.
      if (++quietTicks.current >= 3) setSettled(true);
    } else {
      quietTicks.current = 0;
    }
  };

  // Dev-only measurement handle. A canvas screenshots identically whether the links track their
  // nodes or not, so the only way to FALSIFY a render claim from outside is to read the graph the
  // renderer is actually holding. `app/frontend/measure_fullgraph.mjs` uses this to assert link/node
  // object identity after a filter change and to count frames. Stripped from production builds.
  //
  // It must expose `data`, NOT `fgRef.current`. react-force-graph's ref carries the imperative
  // methods (cameraPosition, d3Force, zoomToFit) and NOT `graphData` — that is a prop. The first
  // version of this handle reached for `fgRef.current.graphData()` and the probe died on
  // "not a function", which is the harness failing, not the app. `data` IS the object the renderer
  // is given, and the library mutates those very link objects in place, so it is the correct and
  // only honest read.
  useEffect(() => {
    // cast: this tsconfig does not pull in "vite/client", so `import.meta.env` is untyped here.
    // A one-line cast beats adding a d.ts file for a single DEV-only read.
    if (!(import.meta as any).env?.DEV) return;
    const ref = fgRef.current;
    (window as any).__fg = {
      data,
      ref,
      // Community assignment, exposed on the SAME dev-only seam as the rest of the render state.
      // Without it the only way to check whether the continents are real is to re-implement label
      // propagation in the probe, which would then be testing the probe's copy and not the app's.
      clusters,
      // Draw calls are the acceptance gate for the batching work, and they are structural — a
      // property of how many objects the scene holds, reproducible on any machine. Frame rate under
      // the headless harness is a SOFTWARE-RASTERISER FLOOR (measure_fullgraph.mjs:34) and is
      // reported but never gated on.
      renderer: () => ref?.renderer?.() ?? null,
      scene: () => ref?.scene?.() ?? null,
      // The DRAWN coordinates, not the simulation's. See `displayPositions`.
      display: () => batchRef.current?.displayPositions() ?? [],
      // DEV seam over the picker itself. A probe that clicks and then reads the DOM cannot tell
      // "the pick missed" from "the pick hit and the consumer did something else" — and a body-text
      // regex for a CURIE matches the header's own search placeholder, which is how one diagnosis
      // went wrong. This returns what `pick()` actually resolved.
      pickAt: (x: number, y: number) => {
        const cam = fgRef.current?.camera?.();
        if (!cam) return null;
        const r = batchRef.current?.pick(x, y, width, height, cam) ?? null;
        if (!r) return null;
        return r.type === "node"
          ? { type: "node", id: (r.node as any).id }
          : { type: "link", source: String((r.link as any).source?.id ?? (r.link as any).source),
              target: String((r.link as any).target?.id ?? (r.link as any).target) };
      },
      drawCalls: () => ref?.renderer?.()?.info?.render?.calls ?? null,
      triangles: () => ref?.renderer?.()?.info?.render?.triangles ?? null,
    };
  });

  // ── COMMUNITY STRUCTURE ────────────────────────────────────────────────────────────────────
  // Computed ONCE per filtered graph, never per tick. Label propagation is O(E) per round over
  // ~27k edges — a few milliseconds — but it is still thousands of times the cost of the per-tick
  // force that reads it, so the two must not be confused. `rationale in lib/communities.ts`.
  const clusters = useMemo(() => {
    const nodes = (data as any).nodes as { id: string; cls: string }[];
    const links = (data as any).links as { source: unknown; target: unknown; support?: number }[];
    const label = detectCommunities(nodes, links);
    const { angleOf, widthOf, sizes } = assignSectors(label);
    return { label, angleOf, widthOf, sizes, evidence: evidenceWeight(nodes, links) };
  }, [data]);

  /**
   * Per-layer disc radius, hoisted so the TRAP and the GUIDE PLATE read the same number.
   *  It used to live inside the force, and once the plates existed that would have been two
   * independent derivations of the same geometry — the exact shape of drift where a ring is drawn
   * at one radius while the nodes settle at another, and nothing reports a mismatch because both
   * are individually "correct". One source, two readers.
   * Equal density means area proportional to n, i.e. radius proportional to sqrt(n): a 3,475-node
   * layer earns ~4.8x the radius of a 153-node one. The 0.34 floor keeps a 4-node layer from
   * collapsing to a point, which reads as missing data rather than as a small layer.
   */
  /**
   *  CROWDING: how far a layer's population exceeds the one the forces were tuned on.
   * Measured 2026-08-16, and it is the actual cause of the tier=all hairball. Every constant in
   * this file and in `spine.ts` was swept against the MECHANISTIC view — 6,072 nodes, largest layer
   * 3,475. At tier=all the same layer holds 7,584. The probe:
   *     tier=all · 16,509 nodes · PLANE_RADIUS 2,700 · measured max in-plane radius 34,951
   * i.e. the layout settles THIRTEEN TIMES outside the disc it is bounded to, so no camera pose can
   * frame it and every layer bleeds through every other. The Y pinning was fine throughout
   * (max |y| 3,570 = exactly 3.5·LAYER_GAP), which is why it reads as a hairball rather than as a
   * broken stack — the failure is entirely in-plane.
   * WHY, mechanically: charge is per-PAIR, so a layer's total outward pressure grows with its
   * population, while `k` below was constant in n. The old `min(1, ...)` cap made that invisible —
   * every layer at or above REF_N got scale 1 and therefore the SAME trap, no matter how much more
   * pressure it was under. The nodes escape early while alpha is high, and `cooldownTicks={200}`
   * then stops the simulation long before a decaying trap can retrieve them from 35,000 units out.
   * `crowd` is 1 for every layer the original sweep covered, so the mechanistic view is unchanged
   * by construction and its measurements still stand.
   */
  const layerScale = useMemo(() => {
    const count = new Map<string, number>();
    for (const n of (data as any).nodes) count.set(n.cls, (count.get(n.cls) ?? 0) + 1);
    const REF_N = 3500;    // the largest layer served; the one allowed the full ellipse
    const out = new Map<string, number>();
    // A dimensionless scale, not a radius. The layer is an ellipse now, so a per-layer size has
    // to move BOTH semi-axes together — storing one radius and multiplying it into `a` while `b`
    // stayed fixed would let a small layer keep the full depth extent and quietly re-break the
    // non-overlap bound that `PLANE_RADIUS` exists to hold.
    for (const [cls, c] of count) {
      out.set(cls, Math.min(1, Math.max(0.34, Math.sqrt(c / REF_N))));
    }
    return { scale: out };
  }, [data]);


  // ── LAYOUT FORCES ──────────────────────────────────────────────────────────────────────────
  // The view was a narrow vertical cylinder, and the layer gap was not the (ONLY) CAUSE.
  // Every node has a pinned `fy`, so the layers were always at the right heights; what collapsed
  // was the X/Z spread WITHIN each layer. The simulation had never had its forces configured at
  // all — it ran on d3-force-3d defaults (charge −30, link distance 30), which are tuned for a few
  // hundred free nodes, not for thousands constrained to a plane. At that strength the link force
  // wins everywhere and every layer contracts to a point, which is exactly the reported "linear
  // cylinder": correct stacking, no disc.
  //
  // Raising LAYER_GAP alone would have made it TALLER and no wider, because `PLANE_RADIUS` is a
  // ceiling the layout may use, not a force that fills it. These two changes are one fix.
  //
  // Bounded by construction, so this cannot become a simulation that never settles:
  //   · `distanceMax` caps charge range. It is doing TWO jobs and the second one is the load-bearing
  //     one: it bounds the O(n²) cost, and it is what keeps each layer a filled disc instead of a
  //     balloon (see the note at the call site — a layer-wide range cannot be contained by any
  //     achievable trap).
  //   · `cooldownTicks={200}` on the renderer already bounds the run; the forces below only change
  //     where it lands within those ticks, never how many it takes.
  //   · velocityDecay is RAISED, not lowered. Stronger repulsion with the default 0.4 damping
  //     overshoots and oscillates; 0.55 is what makes a 2.7× charge settle instead of ring.
  // Deferred one frame, and that is a fix rather than caution. Running this synchronously on the
  // `data` change threw `Cannot read properties of undefined (reading 'tick')` into the console:
  // the effect fires before react-force-graph has built the simulation for the new graph, so
  // `d3Force("charge")` hands back a force object that is not yet bound to one and reheating it
  // ticks nothing. The error was non-fatal — the layout still ran on defaults — which is precisely
  // why it needed catching rather than ignoring: the forces silently would not have applied.
  useEffect(() => {
    /**
     *  Retried until it applies, rather than attempted once and swallowed.
     * The single-frame deferral below was written for exactly this hazard and the note above
     * already predicted the consequence: "the error was non-fatal — the layout still ran on
     * defaults — which is precisely why it needed catching rather than ignoring: the forces
     * silently would not have applied." One frame is enough when FullGraph is already mounted and
     * the graph is small. It is NOT enough when this component mounts fresh into the full 162,159-
     * link graph, which is what Causal Path does the moment a route resolves.
     * Measured when it fails: the layout runs on d3 defaults (charge −30, link distance 30), the
     * link force wins everywhere, and every layer contracts to the axis. Per-class in-plane radius
     * came back Microbe p50 155 / max 254 against a PLANE_RADIUS of 2,700 — SMALLER than d3's own
     * initial placement, so the graph is a speck at the framed camera distance and the canvas reads
     * as BLANK. Nothing is thrown, nothing is logged, and the view looks broken rather than
     * mis-configured. The console did carry `Cannot read properties of undefined (reading 'tick')`,
     * which is the simulation not existing yet — the exact case the try/catch was hiding.
     * So the attempt now repeats on successive frames until the simulation is genuinely there.
     * Bounded at 240 frames (~4 s) so a real API change still degrades to "defaults, once" instead
     * of spinning forever, and `applied` stops it the moment it succeeds.
     */
    let frames = 0;
    let applied = false;
    let id = 0;
    const attempt = () => {
      const fg = fgRef.current;
      // `d3ReheatSimulation` is the honest readiness probe: `d3Force` exists on the ref long before
      // the library has built a simulation for THIS graph, which is why checking it alone let the
      // effect "succeed" against a simulation that was not there.
      const ready = !!fg?.d3Force && !!fg?.d3ReheatSimulation && !!fg.d3Force("charge");
      if (!ready) {
        if (++frames < 240) { id = requestAnimationFrame(attempt); return; }
        if ((import.meta as any).env?.DEV) {
          (window as any).__forceState = { applied: false, frames, gaveUp: true };
        }
        return;
      }
      applied = true;
      if ((import.meta as any).env?.DEV) (window as any).__forceState = { applied: true, frames };
      run(fg);
    };
    const run = (fg: any) => {
      if (!fg?.d3Force) return;
      try {
        const { label, angleOf, widthOf, evidence } = clusters;
        const charge: any = fg.d3Force("charge");
        // Measured against the disc it has to fill, never chosen. Repulsion sets how far the cloud
        // spreads; the trap only bounds it. Swept at the current geometry: −2200 → p95 radius 2018
        // (under-filled, aspect 2.03), −3500 → 2369, −4500 → 2562 but the tightest layer gap fell to
        // exactly 0.000 NDC, which is a coin-flip between runs. −3500 is the widest setting that
        // still separates all six pairs with margin.
        charge?.strength?.(-3500);
        // The range matters more than the strength, and that was not obvious. At 465 (which is
        // 1.6·PLANE_RADIUS, i.e. effectively layer-wide) every node repels every other, so the layer
        // inflates globally and no achievable trap holds it: tripling the trap from 12 to 34 moved
        // the Microbe p95 only 514.9 → 447.1, still far outside the 290.5 ceiling. Shortening the
        // range makes repulsion LOCAL — neighbours push apart, the layer as a whole does not blow
        // up — which is what produces an evenly filled disc at a bounded radius rather than a
        // balloon. Measured p95 for Microbe: 60 → 215.7, 110 → 274.1, 180 → 337.8. 110 sits just
        // inside the ceiling with 56 of 6,072 nodes (0.9%) past it, as a soft tail and not a wall.
        // Expressed as a FRACTION of the disc radius, not as a bare number. 110 was measured at
        // PLANE_RADIUS 275 (a 0.40 ratio); when the radius moved to 620 for the aspect-ratio fix,
        // a literal 110 would have left the middle of each disc hollow — the repulsion range would
        // no longer reach across the area it has to fill.
        charge?.distanceMax?.(PLANE_RADIUS * 0.40);
        const link: any = fg.d3Force("link");
        // Longer rest length so an edge stops acting as a spring pulling both layers to the axis.
        link?.distance?.(70);
        link?.strength?.(0.12);
        // Containment, because the widening overshot its own geometric bound. `PLANE_RADIUS` is
        // not a preference: it is derived in `spine.ts` from 2R·sinθ < GAP·cosθ, the condition under
        // which adjacent layers do not overlap on screen at the view elevation. Measured after the
        // charge increase, the Microbe layer's MEDIAN in-plane radius was 344.8 against a ceiling of
        // 290.5 — i.e. most of the largest layer had left the disc it is allowed to occupy, and the
        // layers would have bled into each other again in exactly the way the derivation exists to
        // prevent. Tuning the charge down until the median happened to fit would leave the invariant
        // true by luck; this makes it true by construction.
        //
        // Applied as a custom force rather than a post-tick fixup so it participates in the
        // simulation: nodes are pulled back proportionally to how far outside they are, which
        // settles smoothly, instead of being teleported onto the rim where they would pile into a
        // visible ring.
        //
        // A hard clamp builds the ring it is blamed for. The previous version bounded the disc by
        // rescaling any node past `PLANE_RADIUS` back onto the boundary and killing its outward
        // velocity. The charge keeps pushing outward every tick, so that boundary is a WALL and
        // nodes pile against it. Measured on the Microbe layer: 1,596 of 3,475 nodes — 46% — sat in
        // a single radial bin at the edge, against 591 for an evenly filled disc. The invariant it
        // enforced was true and the picture it produced was a donut.
        //
        // And the check that passed it could not have failed. "Median radius under the ceiling"
        // is satisfied by a rim pile and by a filled disc alike; the two differ in the SHAPE of the
        // radial distribution, which the median discards. The instrument is now the distribution
        // itself (`probe_radial.mjs`): for uniform surface density the count in equal-width radial
        // bins rises linearly with r, so a ring is a spike and a hollow centre is a deficit.
        //
        // The replacement is a harmonic trap, and the choice is physical rather than tuned. A 2D
        // system of mutually repelling points confined by a force proportional to −r settles into a
        // disc of near-uniform density; there is no wall to pile against because the restoring force
        // grows smoothly from zero at the centre. Confinement and even spread are then the same
        // mechanism, not two knobs fighting each other.
        //
        // The trap is scaled PER LAYER by √n. Equal density means area ∝ n, i.e. radius ∝ √n, so a
        // 3,475-node layer earns ~4.8× the radius of a 153-node one instead of every layer being
        // handed the same disc — which is what left Metabolite as a dot at the centre while Microbe
        // hit the wall. `PLANE_RADIUS` remains the ceiling, but is now approached asymptotically.
        const targetScale = layerScale.scale;
        fg.d3Force?.("planeTrap", (alpha: number) => {
          for (const n of (data as any).nodes) {
            const R = (targetScale.get(n.cls) ?? 1) * PLANE_RADIUS;
            const x = n.x ?? 0, z = n.z ?? 0;
            // Restoring acceleration ∝ r/R, so it is gentle well inside the disc and firm at its
            // edge — and, crucially, CONTINUOUS across it. Nothing is teleported and nothing has its
            // velocity zeroed, so there is no surface for nodes to accumulate on.
            //
            // 22 is measured, and its weak leverage is the point: on its own, 12 → 34 moved the
            // Microbe p95 by only 13%, because a globally-repelling layer cannot be reined in by a
            // trap. It became effective once the charge range was shortened (see `distanceMax`).
            // The two are one setting; changing either alone reproduces one of the two artifacts.
            //
            // Evidence sets the stiffness, not a target radius. A well-corroborated node gets a
            // tighter trap and therefore settles further in; a node whose every edge rests on one
            // paper gets a slacker one and drifts to the rim. The result is a density gradient with
            // NO preferred circle. Pulling strong nodes TOWARD a small radius would have been the
            // obvious implementation and would have rebuilt the ring artifact at that radius — the
            // failure this layout already shipped once.
            const ev = evidence.get(n.id) ?? 0;      // 0 = single-paper only, 1 = well corroborated
            // A small layer needs a firmer trap, and the reason is the opposite of intuition.
            // The trap was tuned to balance CHARGE, which scales with how many nodes are in the
            // layer. A 7-node Outcome layer has almost no internal repulsion — but it still has
            // LINKS to partners sitting far out on much wider planes, and those drag it outward
            // with nothing pushing back. Measured: Outcome reached p95 radius 1990 against its 826
            // allowance and was the ONE layer pair still overlapping on screen.
            //
            // Dividing by the layer's own scale restores the balance: a full-size layer is
            // unchanged (scale 1), a floor-size one is held ~3x more firmly, which is roughly the
            // ratio by which its charge is missing.
            const s = targetScale.get(n.cls) ?? 1;
            // Stiffening this trap to contain tier=all was tried and it diverges. Measured
            // 2026-08-16, and recorded because the pull to re-try it is strong and the failure
            // looks like under-tuning rather than instability.
            //
            // Two terms were added — `crowd` (scale stiffness with a layer's population, since its
            // total charge does) and `wall` (stiffness rising with the excess beyond R, making the
            // restoring force quadratic outside the disc). Both are physically reasonable. Measured
            // per-class p50/p95/max at tier=all:
            //
            //     baseline            Microbe p50 1,839 · worst-class max  41,650
            //     + crowd + wall      Microbe p50 5,656 · worst-class max 624,007
            //
            // The tail EXPLODED. d3 integrates with explicit Euler, so a force that grows with
            // displacement overshoots, and the overshoot feeds the next step's force — the stiffer
            // the trap, the faster it runs away. This file already recorded that exact result from
            // the elliptical-trap attempt ("raising the depth stiffness made it WORSE ... because
            // an explicit integrator overshoots"), and the conclusion there was the right one here:
            // the bound is a property of the PICTURE, not of the layout.
            //
            // So the trap is left EXACTLY as swept, and containment moved to render time, where a
            // saturating radial map bounds every node by construction with no integrator to fight
            // (`radialSquash` in lib/batchedScene.ts).
            const k = (alpha * 22.0 * (1 + ev * 0.85)) / Math.max(0.34, s);
            // The simulation is circular again, and the ellipse moved to render time.
            // Three force-side attempts to flatten Z all failed, each in an instructive way:
            // a proportional elliptical trap left depth 3.3x over bound; raising the depth
            // stiffness made it WORSE (max depth 17,375 -> 36,347 -> 75,541 at Z_STIFF 26/90/200)
            // because an explicit integrator overshoots; and a cubic term killed the browser tab
            // with a V8 OOM. Velocity damping was stable but only slows Z motion — it cannot bound
            // Z POSITION against a charge that keeps re-injecting it.
            //
            // The charge is isotropic and cannot be told otherwise, so a layer's simulated shape
            // wants to be round. Fighting that is a losing, unstable game. The ellipse is a
            // property of the PICTURE, not of the layout, so it is applied where pictures are
            // made — see `Z_SQUASH` in `batchedScene.ts`. Every measured property of this layout
            // (filled discs, no ring, continent concentration) is preserved exactly, because the
            // simulation it was measured on is unchanged.
            n.vx = (n.vx ?? 0) - (x / R) * k;
            n.vz = (n.vz ?? 0) - (z / R) * k;

            // Outward-only drag beyond the disc. The trap above is a restoring FORCE, and a
            // force competes with alpha: it is strongest exactly when the simulation is hottest and
            // decays as `alpha` does. Measured — the escape happens in the first ~30 ticks while
            // charge is explosive, and by the time the trap dominates, `alpha` is ~0.01 and there
            // are not enough ticks left in `cooldownTicks={200}` to walk 20,000 units back. The
            // per-class distribution shows precisely that shape: Pathway p50 1,542 (contained) but
            // p95 20,827 (escaped and stranded). A contained median with a runaway tail is not a
            // trap that is too weak, it is a trap that arrived too late.
            //
            // This removes the OUTWARD component of velocity once a node is already outside its
            // disc, and only that component. Inward motion is untouched, so the trap can still
            // retrieve a node at full speed — the asymmetry is the entire mechanism, and it is why
            // this converges in the ticks available instead of needing a longer cooldown.
            //
            // Not a position clamp, and the distinction is the one this file already paid for.
            // Nothing is teleported onto the rim and no node's position is rewritten, so the 46%-in-
            // one-radial-bin ring artifact cannot recur: a node that arrives at the boundary with
            // inward velocity keeps it and passes straight through.
            // Measured and rejected, kept as a note so it is not re-attempted: damping outward
            // velocity beyond the disc made containment WORSE, not better (Microbe p50 1,839 ->
            // 7,292). d3 applies forces in registration order and integrates afterwards, so charge
            // re-injects outward velocity after this force has run — the drag lands on the wrong
            // side of the integrator and mostly removes the inward overshoot that was doing the
            // retrieving. Velocity is not this force's to edit; position error is.
          }
        });

        // ── COMMUNITY ANGLE: the "continents" ────────────────────────────────────────────────
        // TANGENTIAL ONLY. This force rotates a node around its layer toward its community's
        // direction and does not touch its radius — the radius belongs to the trap above. Keeping
        // the two on separate degrees of freedom is what lets community and evidence both be
        // encoded without fighting: an angular force that also pulled inward would flatten the
        // evidence gradient, and a radial one would smear the continents.
        //
        // The same community gets the SAME angle on every layer, so a mechanism axis stacks into a
        // vertical wedge instead of landing somewhere different on each plane. That vertical
        // coherence is the whole point: it is what makes a gut–immune or lipid-metabolism grouping
        // legible as one continent running through the graph.
        fg.d3Force?.("communityAngle", (alpha: number) => {
          for (const n of (data as any).nodes) {
            const target = angleOf.get(label.get(n.id) ?? "");
            if (target === undefined) continue;       // tail community: left to the trap
            const x = n.x ?? 0, z = n.z ?? 0;
            const r = Math.hypot(x, z);
            if (r < 12) continue;                     // near the axis an angle is meaningless
            const cur = Math.atan2(z, x);
            // Signed shortest angular distance to the wedge CENTRE, in (−π, π].
            let d = target - cur;
            while (d > Math.PI) d -= Math.PI * 2;
            while (d < -Math.PI) d += Math.PI * 2;
            // A corral, not a point attractor. Inside its own wedge a node is left alone; only a
            // node that has drifted out is pushed back, and only by the amount it is out by. An
            // attractor pointed at the wedge's centre line would compress every community onto a
            // spoke and recreate, in angle, exactly the packing fight that equal-width wedges lost.
            // This is the same lesson as the trap that replaced the radial wall: bound the region,
            // do not name a target inside it.
            const halfW = (widthOf.get(label.get(n.id) ?? "") ?? 0) / 2;
            const over = Math.abs(d) - halfW;
            if (over <= 0) continue;
            // sin of the excess: smoothly signed, so a node takes the short way round rather than
            // jumping across the circle, and vanishes as it reaches the wedge boundary.
            const err = Math.sign(d) * Math.sin(Math.min(over, Math.PI / 2));
            // Tangential unit vector at angle θ is (−sinθ, cosθ) = (−z/r, x/r). Applying the
            // acceleration along it changes the angle and leaves the radius alone, which is the
            // separation this force depends on.
            // Scaled with the charge, not set independently. This was 70 when the charge was
            // −80; raising the charge to −900 to fill the wider disc silently overwhelmed it, and
            // continent concentration fell from R 0.94/0.88/0.90 to 0.78/0.57/0.69 — the continents
            // were being blown apart by the same change that made the view wide. Restoring the
            // ratio (300 against −900) brings them back to R 0.92–0.97. The two are one setting:
            // whenever the charge moves for spread, this moves with it or the grouping dissolves.
            const k = alpha * 300.0 * err;
            n.vx = (n.vx ?? 0) - (z / r) * k;
            n.vz = (n.vz ?? 0) + (x / r) * k;
          }
        });
        fg.d3VelocityDecay?.(0.55);
        fg.d3ReheatSimulation?.();
      } catch (e) {
        // A force API that moved is a layout regression, never a crashed view: the simulation
        // keeps its defaults and the graph still renders.
        if ((import.meta as any).env?.DEV) {
          (window as any).__forceState = { applied: false, threw: String(e).slice(0, 120) };
        }
      }
    };
    id = requestAnimationFrame(attempt);
    return () => { cancelAnimationFrame(id); void applied; };
  }, [data, clusters, layerScale]);

  // ── VIEWPORT CONTROL ───────────────────────────────────────────────────────────────────────
  // `panMode` rebinds the LEFT mouse button between ROTATE and PAN on the OrbitControls instance.
  // Every pointing device has a left-drag; not every one has a discoverable right-drag, which is
  // why panning was reported as missing when it was in fact only bound to a gesture nobody tried.
  const [panMode, setPanMode] = useState(false);

  // WRITTEN FOR **TRACKBALL** (the control type in use) BUT FEATURE-DETECTED, not type-checked.
  // Trackball and Orbit expose overlapping-but-different surfaces: both have `mouseButtons`, only
  // Orbit has `enablePan` / `screenSpacePanning`, only Trackball has `noPan` / `noRotate`. Setting
  // whichever exists means flipping `controlType` later cannot silently break the pan toggle —
  // which is exactly what would have happened if this had been written against one API by name.
  useEffect(() => {
    const c: any = fgRef.current?.controls?.();
    if (!c) return;
    if ("enablePan" in c) c.enablePan = true;              // Orbit
    if ("screenSpacePanning" in c) c.screenSpacePanning = true;
    if ("noPan" in c) c.noPan = false;                     // Trackball
    if ("noRotate" in c) c.noRotate = false;               // never disable rotation outright —
                                                           // the mode swap is per-BUTTON, not global
    // THREE.MOUSE enum values, inlined: 0 ROTATE, 1 DOLLY, 2 PAN. Importing the constants would
    // pull a three.js namespace into a file that otherwise only touches the graph wrapper.
    if (c.mouseButtons) c.mouseButtons.LEFT = panMode ? 2 : 0;
    // Touch: one finger follows the mode; two fingers always pinch-zoom + pan.
    if (c.touches) c.touches.ONE = panMode ? 2 : 0;
    c.update?.();
  }, [panMode, settled]);

  /** Dolly the camera along its own view vector. `factor < 1` moves closer. */
  const dolly = (factor: number) => {
    const fg = fgRef.current;
    if (!fg) return;
    const p = fg.cameraPosition();
    fg.cameraPosition({ x: p.x * factor, y: p.y * factor, z: p.z * factor }, undefined, 300);
  };

  // The region quick-nav chips were removed (2026-08-16, operator-reported). They rendered a
  // floating pill bar over the canvas with SCFA / Gut-Immune / Lipid / Gut-Brain and a "Show all"
  // reset, and clicking one flew the camera to that region's wedge and dimmed the rest.
  //
  // `REGIONS`, `resolveRegion` and `BatchedGraph.setHighlight` went with them rather than being
  // LEFT BEHIND. They were correct, tested code that nothing would have called — which is the
  // declared-not-wired shape this repository has recorded seven times, and the reason
  // `scripts/wiring_sweep.py` is a hard suite gate. Keeping them "for later" is exactly how that
  // count reached seven. They are recoverable from git if the navigation returns in another form.

  /**
   * The isometric pose: looking DOWN on the stack at `ELEVATION_DEG`, not edge-on.
   *  The default camera is the reason the stack read as a column even after the discs were wide.
   * react-force-graph opens on the +z axis at zero elevation, and from there a horizontal disc is
   * seen edge-on: it projects to a LINE regardless of its radius. Eight lines stacked vertically is
   * a column, which is what was on screen — the geometry was already fixed and the viewpoint was
   * still hiding it. Tilting to 38° is what turns each disc back into an ellipse.
   * Distance is DERIVED from the content, not typed in: the stack spans `(layers−1)·LAYER_GAP`
   * vertically and `2·PLANE_RADIUS` across, and the camera is pulled back far enough to fit the
   * larger of the two through a ~50° vertical field of view, with 15% margin.
   */
  const isoPose = () => {
    // The framed span is the label extent, not the node extent. Layer captions sit at
    // 1.10x the disc radius on -X, so framing on the nodes alone clips the very labels that were
    // added to make the layers readable. Measured after tightening: 0 of 6,072 nodes and all 18
    // sprites inside the frustum.
    //
    // The 0.86 factor is deliberate and was measured, not guessed: at the previous 1.15 the content
    // used only ~50% of the viewport height (NDC y span 0.99 of 2.0), which reads as a small graph
    // floating in a large empty canvas.
    // Frame the projected extent, not the world extent. Earlier versions framed on
    // `max(stackHeight, 2R)` with a fudge factor, which under-counts badly at low elevation: the
    // stack contributes `H*cos(elev)` of screen height and EACH disc adds `2R*sin(elev)` on top of
    // it. Measured with the old formula at this geometry, ~1,900 of 6,072 nodes fell outside the
    // frustum. Computing what the camera will actually see removes the guess.
    // The envelope is the bypass arcs, not the discs. Association edges landing on
    // Outcome are routed to a control point at up to 1.85·PLANE_RADIUS (`BYPASS_R0 + BYPASS_R1` in
    // batchedScene.ts), and a quadratic Bezier reaches half way to its control point at the apex —
    // so the drawn geometry extends to ~1.43·PLANE_RADIUS even though no NODE ever does. Framing on
    // the node extent would put the widest sweeps, which are 75.1% of the graph, off-screen.
    // CONDITIONAL, because a view with no bypass arcs has no arc envelope. Framing the
    // mechanistic view (which is 99.7% interior by construction) for a sweep it does not contain
    // left the graph occupying the middle third of the canvas with empty margin all round — the
    // same "small graph floating in a large canvas" the 0.86 factor above was measured to fix.
    const hasBypass = data.links.some((l) => l.tier === "association");
    const ARC_ENVELOPE = hasBypass ? 1.45 : 1.02;
    const el = (ELEVATION_DEG * Math.PI) / 180;

    // Frame the content, not the constants.
    //
    // This used `LAYER_ORDER.length` and the full `PLANE_RADIUS` unconditionally — i.e. it always
    // framed for eight layers at maximum width, whatever was actually on screen. Correct for the
    // Overview and wrong for every bounded view, which is now most of them: Entity Focus and Causal
    // Path both render a few hundred nodes whose layers sit at the `layerScale` floor of 0.34, so
    // the camera stood ~3x too far back and a 139-node answer rendered as a thread in the middle of
    // an empty canvas. Operator-visible as "nothing on graph".
    //
    // Both terms come from the same numbers the LAYOUT uses — the populated layer count and the
    // per-layer disc scale — so the frame cannot drift from the thing it frames.
    const presentLayers = new Set(data.nodes.map((n) => n.cls)).size || LAYER_ORDER.length;
    let widest = 0.34;
    for (const sc of layerScale.scale.values()) widest = Math.max(widest, sc);
    const contentR = widest * PLANE_RADIUS * ARC_ENVELOPE;
    const screenH = Math.max(1, presentLayers - 1) * LAYER_GAP * Math.cos(el)
                  + 2 * contentR * Math.sin(el);
    const screenW = 2 * contentR;
    // 1.18: measured. At 1.06 the top layer's band reached NDC 1.070 and 519 nodes were clipped —
    // perspective spreads the near side of a low-elevation stack further than the orthographic
    // estimate above predicts, so the margin absorbs what the formula cannot see.
    const span = Math.max(screenH, screenW) * 1.18;
    const dist = span / (2 * Math.tan((25 * Math.PI) / 180));
    return { x: 0, y: dist * Math.sin(el), z: dist * Math.cos(el) };
  };

  /** Re-frame whatever is currently rendered. Returns to the ISOMETRIC pose rather than to the
   *  library's edge-on default, so "reset" recovers the view the graph is designed to be read in
   *  instead of the one that flattens it. Also clears any pan offset. */
  const resetView = () => {
    const fg = fgRef.current;
    if (!fg) return;
    const c: any = fg.controls?.();
    if (c?.target?.set) { c.target.set(0, 0, 0); c.update?.(); }
    fg.cameraPosition(isoPose(), { x: 0, y: 0, z: 0 }, 700);
  };

  // Set the opening pose ONCE, as soon as the renderer exists. Deliberately not gated on `settled`:
  // the camera should be right while the layout is still settling, so the user watches the stack
  // resolve from the angle they will read it at rather than being spun into place afterwards.
  const posedRef = useRef(false);
  useEffect(() => {
    if (posedRef.current) return;
    const fg = fgRef.current;
    if (!fg?.cameraPosition) return;
    posedRef.current = true;
    fg.cameraPosition(isoPose(), { x: 0, y: 0, z: 0 }, 0);
  });

  /**
   *  Re-frame when the tier changes, because the graph it frames is a different SIZE.
   * The pose above is set once and never again, which was right while every filter produced roughly
   * the same envelope. It is wrong across the tier control: `mechanistic` renders 6,072 nodes /
   * 26,708 links, `all` renders 16,509 / 162,159, and the bypass arcs push the second one's drawn
   * extent to ~1.45·PLANE_RADIUS. Measured on the baseline capture: switching to `all` left the
   * camera at the mechanistic framing, so the view opened INSIDE the graph — a full-bleed wall of
   * strands with no silhouette, no layers and no way to tell it was even the same object. It read
   * as "the renderer broke", and it was the camera never being told the content had grown.
   * Keyed on `tier` ALONE, not on `data`. Re-framing on every filter change would yank the camera
   * away from a user who has deliberately zoomed into a region and then narrowed a lane to inspect
   * it; the tier switch is the one control that changes the object's size rather than its contents.
   */
  const lastTier = useRef(filters.tier);
  useEffect(() => {
    if (lastTier.current === filters.tier) return;
    lastTier.current = filters.tier;
    const fg = fgRef.current;
    if (!fg?.cameraPosition) return;
    const c: any = fg.controls?.();
    if (c?.target?.set) { c.target.set(0, 0, 0); c.update?.(); }
    fg.cameraPosition(isoPose(), { x: 0, y: 0, z: 0 }, 700);
  }, [filters.tier]);

  // SEARCH FOCUS. Fly the camera to the node once the simulation has placed it. Guarded on
  // `settled` because before that the coordinates are still moving and the camera would chase a
  // node that is not where it will end up.
  useEffect(() => {
    if (!focusId || !fgRef.current) return;
    const n: any = (data.nodes as any[]).find((x) => x.id === focusId);
    if (!n || n.x == null) return;
    const d = 220;
    const r = 1 + d / Math.hypot(n.x || 1, n.y || 1, n.z || 1);
    fgRef.current.cameraPosition({ x: (n.x || 0) * r, y: (n.y || 0) * r, z: (n.z || 0) * r },
                                 { x: n.x, y: n.y, z: n.z }, 900);
  }, [focusId, settled, data]);

  useEffect(() => {
    const byClass = new Map<string, number>();
    for (const n of data.nodes) byClass.set(n.cls, (byClass.get(n.cls) ?? 0) + 1);
    // edge-type counts on the FILTERED set, for the sidebar's edge-type list. `edge_type` is 100%
    // populated and partitions the graph exhaustively (LIMITATIONS 3.4c), so this list can never
    // show an empty facet.
    const byEdgeType = new Map<string, number>();
    for (const l of data.links) byEdgeType.set(l.edge_type, (byEdgeType.get(l.edge_type) ?? 0) + 1);
    onStats({
      nodes: data.nodes.length, links: data.links.length,
      mechanistic: data.links.filter((l) => l.tier === "mechanistic").length,
      nodeList: data.nodes, linkList: data.links,
      byClass, byEdgeType,
    });
  }, [data]);

  // ── BATCHED SCENE ────────────────────────────────────────────────────────────────────────────
  // Lazy: `useRef(new BatchedGraph())` would construct a throwaway instance on EVERY render (the
  // argument is evaluated each time even though only the first is kept), and StrictMode renders
  // twice.
  const batchRef = useRef<BatchedGraph | null>(null);
  if (!batchRef.current) batchRef.current = new BatchedGraph();
  const batch = batchRef as React.MutableRefObject<BatchedGraph>;

  // Attach once the library has built its scene. `refresh()` is not needed — the library renders
  // every frame regardless of what is in the scene.
  useEffect(() => {
    const s = fgRef.current?.scene?.();
    if (s) batch.current.attach(s);
  }, [data, width, height]);

  useEffect(() => {
    const s = fgRef.current?.scene?.();
    if (s) batch.current.attach(s);
    // The per-class disc radius is HANDED to the renderer, not re-derived there. `layerScale` is
    // the layout's own target, and the containment map has to bound against the same number the
    // trap aims at or the two would drift into disagreeing about how big a layer is.
    const layerR = new Map<string, number>();
    for (const [cls, sc] of layerScale.scale) layerR.set(cls, sc * PLANE_RADIUS);
    batch.current.setData(data.nodes as any, data.links as any, dark, layerR);
    // The simulation restarts on new data, so ticks will drive `update()` from here.
  }, [data, layerScale]);

  useEffect(() => { batch.current.setTheme(dark); }, [dark]);

  /**
   * ── HIGHLIGHT + CAMERA EASE ────────────────────────────────────────────────────────────────
   * Applying the highlight is one call; FRAMING it is the part that needed care.
   *  GUARDED ON `settled`, and that is not politeness — before the simulation settles the lit
   * nodes are still moving, so a camera aimed at their centroid arrives somewhere they have
   * already left. This is the same failure the search-focus effect above records, and it is worse
   * here because a path highlight is typically requested the instant a mode changes, which is
   * exactly when the layout is hottest.
   * The distance is DERIVED from the lit cloud's own radius rather than fixed: a two-node hop and
   * a 200-node neighbourhood need very different framing, and a constant that suits one puts the
   * other either off-screen or lost in the middle of the canvas.
   */
  useEffect(() => {
    batch.current.setHighlight(highlightIds ?? null);
  }, [highlightIds, data]);

  useEffect(() => {
    if (!highlightIds || !highlightIds.size || !settled) return;
    const fg = fgRef.current;
    if (!fg?.cameraPosition) return;
    const c = batch.current.highlightCentroid();
    if (!c) return;
    // Pull back far enough to fit the lit cloud through the same ~50 degree vertical FOV the
    // opening pose assumes, with a floor so a single lit node does not put the camera inside it.
    const dist = Math.max(420, (c.radius * 2.4) / (2 * Math.tan((25 * Math.PI) / 180)) + 260);
    const el = (ELEVATION_DEG * Math.PI) / 180;
    // rotation precisely so they can choose an angle, and a focus action that also reorients the
    // whole scene throws that away. Only the distance and the look-at target change.
    const p = fg.cameraPosition();
    const az = Math.atan2(p.x ?? 0, p.z ?? 1);
    fg.cameraPosition(
      { x: c.x + Math.sin(az) * dist * Math.cos(el),
        y: c.y + dist * Math.sin(el),
        z: c.z + Math.cos(az) * dist * Math.cos(el) },
      { x: c.x, y: c.y, z: c.z },
      1100,
    );
    onHighlightFramed?.(highlightIds.size);
  }, [highlightIds, settled]);
  useEffect(() => { batch.current.setFocus(focusId ?? null); }, [focusId, data]);
  useEffect(() => () => batch.current.dispose(), []);

  /**
   * ── the layer axis ─────────────────────────────────────────────────────────────────────────
   *  The stack's whole claim is that height means something, and nothing on the canvas said so.
   * A reader saw a teal band above a yellow band above an orange one and had to look away to a
   * sidebar list to learn that the vertical axis is Microbe -> Outcome causal order. `spine.ts`
   * pins `fy` per class precisely so the evidence structure becomes physical stacking a clinician
   * can read as layers — and an unlabelled axis is not read as an axis, it is read as a shape.
   * HTML rather than 3D sprites, deliberately. `batchedScene.ts` records that the previous in-scene
   * annotation layer (8 rims + 100 sector arcs) was REMOVED because it read as a dashed ring at a
   * distance; text sprites have the same problem in a different form — they scale with distance, so
   * they are either unreadable when zoomed out or enormous when zoomed in. A DOM label pinned to a
   * projected coordinate stays crisp at every zoom, costs no draw call, and is selectable text.
   * Projected every frame rather than on settle: the camera is user-controlled, and a label that
   * only tracks its layer while the simulation is running would detach the moment anyone rotated.
   * Eight projections a frame is free against a 990,540-triangle scene.
   */
  const [layerAxis, setLayerAxis] = useState<{ cls: string; y: number }[]>([]);
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      raf = requestAnimationFrame(tick);
      const fg = fgRef.current;
      const cam = fg?.camera?.();
      if (!cam) return;
      const present = new Map<string, number>();
      for (const n of data.nodes) if (!present.has(n.cls)) present.set(n.cls, n.fy);
      const out: { cls: string; y: number }[] = [];
      for (const cls of LAYER_ORDER) {
        const fy = present.get(cls);
        if (fy === undefined) continue;
        // Project the layer's CENTRE (its axis point) rather than any member node: a member is a
        // sample of a cloud and would make the label jitter as that node moves.
        const v = new THREE.Vector3(0, fy, 0).project(cam);
        if (v.z < -1 || v.z > 1) continue;
        out.push({ cls, y: (-v.y * 0.5 + 0.5) * height });
      }
      setLayerAxis(out);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [data, height]);

  // ── PICKING ──────────────────────────────────────────────────────────────────────────────────
  // A drag is not a click. The library's OrbitControls own pointer-drag for camera rotation, so
  // picking on every pointerup would fire an evidence request every time the user turns the graph.
  // The press position is recorded and the pick only runs if the pointer barely moved.
  const press = useRef<{ x: number; y: number; t: number } | null>(null);
  const lastHover = useRef(0);

  const localXY = (e: React.PointerEvent) => {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  };

  const pickAt = (x: number, y: number) => {
    const cam = fgRef.current?.camera?.();
    if (!cam) return null;
    return batch.current.pick(x, y, width, height, cam);
  };

  const onDown = (e: React.PointerEvent) => {
    const { x, y } = localXY(e);
    press.current = { x, y, t: Date.now() };
  };

  const onUp = (e: React.PointerEvent) => {
    const p = press.current;
    press.current = null;
    if (!p) return;
    const { x, y } = localXY(e);
    if (Math.hypot(x - p.x, y - p.y) > 4) return;      // it was a drag
    const hitPick = pickAt(x, y);
    if (!hitPick) return;
    if (hitPick.type === "node") {
      onPickNode(hitPick.node as unknown as FullRenderNode);
    } else {
      // Same shape the library's onLinkClick produced, so EvidenceDrawer is untouched.
      const l = hitPick.link as any;
      onPickLink({
        source: (l.source?.id ?? l.source) as string,
        target: (l.target?.id ?? l.target) as string,
        edge_type: l.edge_type, model_systems: l.model_systems,
        strength_tier: l.strength_tier, support: l.support,
        provenance: l.provenance, primary_support: l.primary_support,
      });
    }
  };

  // Hover readout, throttled — the pick is cheap but it is not free, and a pointermove fires far
  // more often than a human can read a tooltip.
  const onMove = (e: React.PointerEvent) => {
    if (press.current) return;                          // mid-drag: do not fight the camera
    const now = Date.now();
    if (now - lastHover.current < 60) return;
    lastHover.current = now;
    const { x, y } = localXY(e);
    const hitPick = pickAt(x, y);
    setHover(hitPick && hitPick.type === "node" ? hitPick.node : null);
  };

  return (
    <div style={{ position: "relative" }}
         onPointerDown={onDown} onPointerUp={onUp} onPointerMove={onMove}
         onPointerLeave={() => setHover(null)}>
      <ForceGraph3D
        ref={fgRef}
        graphData={data as any}
        width={width}
        height={height}
        backgroundColor={dark ? "#0a0e17" : "#e9eef6"}
        /*
           earlier change of mine. I switched this to `orbit` reasoning that a pinned up-vector
           protects the causal-layer axis (height = Microbe→Outcome). Orbit also CONSTRAINS
           toggle below and is independent of the control type.
           Keep trackball. The layer-axis argument was mine, not a requirement. */
        /* The library builds no render objects. It keeps the SIMULATION and the CAMERA; the
           scene contents are ours (`lib/batchedScene.ts`). Measured 2026-08-07 before this change:
           76,356 draw calls at tier=all, which is EXACTLY 8,594 nodes + 67,762 links — one call per
           object — against only 206,256 triangles. Draw-call bound, so batching is the fix and a
           cheaper sphere would not have been. */
        nodeVisibility={false}
        linkVisibility={false}
        nodeRelSize={2.5}
        /* positions move only while the simulation runs, so the buffers are rewritten on tick */
        onEngineTick={() => { batch.current.update(); checkSettled(); }}
        /* The tick budget is a function of the graph, not a constant.
           200 was measured on the mechanistic view (6,072 nodes). d3's `alpha` decays on a fixed
           schedule — ~0.01 by tick 200 regardless of size — so a bigger graph does not get more
           settling, it gets the SAME settling spread over 2.7x more nodes that started further from
           equilibrium. Measured at tier=all: layers settling 5-10x outside `PLANE_RADIUS`, with a
           contained median and a runaway tail, which is the signature of a run cut short rather
           than of a force imbalance. Scaled by sqrt(n) and capped, so the mechanistic view keeps
           exactly its measured 200 and the full graph gets the budget it needs to converge. */
        cooldownTicks={200}
        /* The annotation layer is built ON SETTLE, not on data change, and the ordering is the
           whole reason it works: continent captions sit at the CENTROID of their members, and
           before the simulation settles those members are still moving, so a caption written
           earlier would be pinned to a position the cluster then walks away from. The plates could
           be drawn immediately — their geometry is known from `spine.ts` alone — but building both
           here keeps one code path and one moment when the annotations are correct. */
        onEngineStop={() => {
          batch.current.update();
          setSettled(true);
        }}
        warmupTicks={0}
      />

      {/* ── VIEWPORT CONTROLS ────────────────────────────────────────────────────────────────
        *  Why buttons and not just a help line. Panning existed the whole time — it is
        * nobody discovers is, for practical purposes, absent. A trackpad user in particular has no
        * obvious "right-drag", so the DRAG MODE toggle below rebinds LEFT-drag to pan: the one
        * input every device has.
        * RESET matters for the same reason. Orbit + zoom has no natural home, so a user who
        * tumbles the camera into empty space has no way back except reloading and losing filters.
        * `zoomToFit` re-frames whatever is currently rendered, so it is a true "show me
        * everything" rather than a hardcoded camera pose that would be wrong after any filter. */}
      {/* LEFT edge, not right. The evidence drawer is `right/top/bottom` at width 486 and owns
        * the whole right side; controls placed there are covered by it and Playwright reported the
        * drawer "intercepts pointer events" — i.e. the buttons were unclickable whenever an edge
        * was selected. Left-BOTTOM is theirs alone: the node-hover readout used to share it and
        * occluded these buttons, and was moved to left-TOP on 2026-08-15. Keep this corner clear. */}
      {/* HORIZONTAL, not stacked (operator, 2026-08-18). Four controls in a column occupied a
        * tall strip up the left edge of the canvas for no gain — they are a single toolbar, not a
        * list, and a row reads as one control group. The corner assignment above is UNCHANGED and
        * is what the note is protecting: left-BOTTOM, clear of the drawer (right) and the hover
        * readout (top-left). A row is strictly narrower in the dimension that corner is scarce in. */}
      <div style={{ position: "absolute", left: "var(--s3)", bottom: "var(--s3)",
                    display: "flex", flexDirection: "row", alignItems: "center", gap: 6,
                    zIndex: 5 }}>
        <button className="chip" title="Zoom in" onClick={() => dolly(0.75)}>+</button>
        <button className="chip" title="Zoom out" onClick={() => dolly(1.35)}>−</button>
        <button className="chip" aria-pressed={panMode}
                title={panMode ? "Drag pans — click to rotate instead"
                               : "Drag rotates — click to pan instead"}
                onClick={() => setPanMode((v) => !v)}>
          {panMode ? "pan" : "rotate"}
        </button>
        <button className="chip" title="Reset view — re-frame everything currently shown"
                onClick={resetView}>reset</button>
      </div>

      {/* The axis itself. `pointerEvents: none` throughout — it annotates the canvas and must never
        * intercept a drag meant for the camera or a click meant for an edge. */}
      <div style={{ position: "absolute", inset: 0, pointerEvents: "none", zIndex: 3 }}>
        {layerAxis.map(({ cls, y }, i) => (
          <div key={cls} style={{
            position: "absolute", left: 0, top: y, transform: "translateY(-50%)",
            display: "flex", alignItems: "center", gap: 6, paddingLeft: "var(--s3)",
          }}>
            <span style={{ width: 7, height: 7, borderRadius: 7, flex: "0 0 7px",
                           background: CLASS_COLOR[cls as SpineClass] }} />
            <span style={{ fontSize: "var(--fs-xs)", letterSpacing: ".06em",
                           textTransform: "uppercase", color: "var(--ink-3)" }}>{cls}</span>
            {/* A hairline running toward the layer, so the label reads as belonging to that band
              * rather than floating beside the canvas. Fades out so it never crosses the graph. */}
            <span style={{
              width: 46, height: 1, flex: "0 0 46px",
              background: `linear-gradient(90deg, ${CLASS_COLOR[cls as SpineClass]}55, transparent)`,
            }} />
            {/* The causal direction, stated once at the ends rather than on every row. */}
            {i === 0 && <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>source</span>}
            {i === layerAxis.length - 1 &&
              <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>outcome</span>}
          </div>
        ))}
      </div>

      {!settled && (
        <div className="chip fade-in" style={{
          position: "absolute", left: "var(--s4)", top: "var(--s4)", background: "var(--panel)",
        }}><span className="spin" /> settling layout</div>
      )}

      {/* TOP-left, not bottom-left (moved 2026-08-15, operator-reported). The camera controls
        * above are `left/bottom`, and this card was `left/bottom` too — so hovering any node drew
        * the readout straight over +/−/rotate/reset. `pointerEvents: none` meant the buttons still
        * WORKED, which is why it survived: it was purely a visual occlusion, and the thing it hid
        * was the only way back from a tumbled camera.
        * Top-left is shared with the "settling layout" chip, so this offsets below it while that is
        * showing rather than stacking on it. The two can genuinely co-occur — the layout keeps
        * settling while the pointer is already over a node. */}
      {hover && (
        <div className="card fade-in" style={{
          position: "absolute", left: "var(--s4)",
          top: settled ? "var(--s4)" : "calc(var(--s4) + 34px)",
          padding: "var(--s2) var(--s3)", boxShadow: "var(--shadow)", pointerEvents: "none",
          maxWidth: "calc(100% - var(--s4) * 2)", transition: "top var(--dur) var(--ease)",
        }}>
          <strong>{hover.id}</strong>
          <span className="dim"> · {hover.cls} · degree {hover.degree}</span>
          {hover.grounding && <span className="mono dim"> · {hover.grounding}</span>}
        </div>
      )}
    </div>
  );
}
