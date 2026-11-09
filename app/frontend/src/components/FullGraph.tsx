import { useEffect, useMemo, useRef, useState } from "react";
import ForceGraph3D from "react-force-graph-3d";
import * as THREE from "three";
import { classifyStall, nextRecoveryStep, type StallKind } from "../lib/renderWatchdog";
import { CLASS_COLOR, ELEVATION_DEG, LAYER_GAP, LAYER_ORDER, PLANE_RADIUS, buildLayerMap,
         getSectorForNode, routeOf,
         layerY } from "../lib/spine";
import { readGraphLayout, withGraphLayout, type GraphLayoutMode } from "../lib/graphLayoutUrl";
import { atlasContentInsets, atlasGroupBounds, atlasHubIds, declutterAtlasLabels, atlasScopeForFocus, buildAtlasLayout, fitAtlasCamera } from "../lib/atlasLayout";
import { BatchedGraph, maximumDrawnRadius } from "../lib/batchedScene";
import { cameraFramingOwner, cameraRangeForDistance, fitPerspectiveDistance, focusDistance, highlightDistance,
         pointFocusPose, sceneFocusDistance, type CameraPoint } from "../lib/cameraFraming";
import { retainProjectedLabels } from "../lib/projectedLabels";
import { assignSectors, detectCommunities, evidenceWeight } from "../lib/communities";
import type { SpineClass } from "../lib/spine";
import type { FullLink, FullNode, FullPayload, RawLink } from "../lib/api";
import type { Filters } from "./Sidebar";

/*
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

/*
 * The auto-reload latch. `sessionStorage` rather than a ref, because the whole point is to survive
 * the reload it guards — a ref is gone the moment the page navigates. Every access is wrapped:
 * a browser in a privacy mode can throw on the mere property access, and a storage policy must
 * never be able to take down the graph it exists to protect.

*/
const RELOAD_LATCH = "evidence_graph.glReloadAttempted";
function readReloadLatch(): boolean {
  try { return window.sessionStorage.getItem(RELOAD_LATCH) === "1"; } catch { return true; }
}
function writeReloadLatch(): void {
  try { window.sessionStorage.setItem(RELOAD_LATCH, "1"); } catch { /* storage blocked */ }
}
function clearReloadLatch(): void {
  try { window.sessionStorage.removeItem(RELOAD_LATCH); } catch { /* storage blocked */ }
}

export function FullGraph(props: {
  payload: FullPayload;
  filters: Filters;
  onPickLink: (l: RawLink) => void;
  /*
* Node click. Deliberately a CALLBACK rather than a behaviour baked in here: the consumer opens
   *  the node's CURIE on identifiers.org, and Deliverable B's picker rewrite must keep calling this
   *  same handler with the same argument.
*/
  onPickNode: (n: FullRenderNode) => void;
  /*
   *  The filtered set is lifted, not just its counts.
   * `nodeList` / `linkList` are the exact arrays this component renders. The dashboard aggregates
   * them, so the canvas and the panel read ONE filtered set and cannot disagree about what is
   * loaded — re-deriving the filter in the dashboard would be a second code path that drifts from
   * this one the first time either changes.

*/
  onStats: (s: { nodes: number; links: number; mechanistic: number;
                 nodeList: FullRenderNode[]; linkList: FullLink[];
                 byClass: Map<string, number>; byEdgeType: Map<string, number> }) => void;
  /*
* MUST be the CONTAINER's box, not the window's. react-force-graph defaults to window width,
   *  so with a 272px sidebar the scene renders offset to the right of its own canvas — it looks
   *  like a layout bug in the graph and is really a sizing bug in the host.
*/
  width: number;
  height: number;
  dark: boolean;
  /*
* Node id to fly the camera to and ring. Set by search; cleared by the caller.
*/
  focusId?: string | null;
  /*
   * Ids to LIGHT, with everything else dimmed. Null clears.
   * Three surfaces write this and they are deliberately the same prop rather than three modes:
   * Causal Path's start→end search, the Ask panel's "Focus in 3D", and the dashboard's entity
   * drill-down. One highlight channel means they cannot fight — a second selection replaces the
   * first instead of compositing into a state no caller intended.

*/
  highlightIds?: Set<string> | null;
  /*
* The entity whose card is open (a name), `null` once nothing about the selection is open (no
   *  card and no evidence drawer), or `undefined` when the caller does not track it. On `null` the
   *  Atlas drops its selection so its connections do not stay drawn with nothing explaining them;
   *  opening one of those connections keeps it (`undefined`, not `null`).
*/
  pickedId?: string | null;
  /*
* Fired when the camera has been eased onto a new highlight, so the caller can drop a banner.
*/
  onHighlightFramed?: (count: number) => void;
  /** Reset must clear parent-owned search/highlight targets before they can reapply a close-up. */
  onResetFocus?: () => void;
  /*
* Optional presentation labels; stable graph IDs still own identity and picking.
*/
  displayName?: (id: string) => string;
  /*
* Public support is a citation-record count; protected support counts distinct papers.
*/
  supportUnit?: "paper" | "citation";
}) {
  const { payload, filters, onPickLink, onPickNode, onStats, width, height, dark, focusId,
          highlightIds, onHighlightFramed, onResetFocus, displayName, supportUnit = "paper", pickedId } = props;
  const fgRef = useRef<any>(null);
  /*
   * ── the hover readout is colour-coded by what is under the cursor ──────────────────────────
   * ENTITY or a RELATION. Two arbitrary pastels would satisfy that literally; this does something
   * slightly more useful for the same pixels.
   * ENTITY   → a wash of that entity's OWN class colour, with a solid bar in the full colour.
   *            So the card does not just say "entity", it says WHICH KIND, and it is visibly the
   *            same colour as the cloud the cursor is sitting in.
   * RELATION → ACHROMATIC grey, with a DASHED bar. Every one of the eight class hues is
   *            saturated, so "no hue at all" cannot be mistaken for any of them — and it is the
   *            semantically honest choice, because relations are not colour-typed by kind in this
   *            app (on the canvas an edge is coloured by the plane it leaves, or by its sign).
   *            A neutral card is the card saying "my colour carries no type information".
   *  Colour is not the only channel, and must not be. Roughly 8% of men have a colour vision
   * deficiency, and this palette's own comments already flag Receptor (11°) and Cytokine (28°) as
   * an uncomfortably close warm pair. So the distinction is carried THREE ways at once: hue,
   * bar style (solid vs dashed — a dot versus a line, matching what the thing IS), and an explicit
   * word. Any one of the three is sufficient on its own.

*/
  const NEUTRAL_REL = "#9aa3af";          //  achromatic: not adjacent to any class hue
  const rgba = (hex: string, a: number) => {
    const h = hex.replace("#", "");
    const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  };

  type ViewMode = GraphLayoutMode;
  const [viewMode, setViewMode] = useState<ViewMode>(() => readGraphLayout(window.location.search));
  useEffect(() => {
    window.history.replaceState(window.history.state, "", withGraphLayout(window.location.href, viewMode));
  }, [viewMode]);
  const [atlasLayer, setAtlasLayer] = useState<string>("all");
  const [atlasConnections, setAtlasConnections] = useState<"selection" | "all">("selection");
  const [atlasSelectedId, setAtlasSelectedId] = useState<string | null>(null);
  useEffect(() => { if (pickedId === null) setAtlasSelectedId(null); }, [pickedId]);

  const atlasToolbarRef = useRef<HTMLElement | null>(null);
  const atlasNoteRef = useRef<HTMLDivElement | null>(null);
  const [atlasInsets, setAtlasInsets] = useState({top:132,bottom:116,side:24});
  useEffect(() => {
    if (viewMode !== "atlas" || !atlasToolbarRef.current || !atlasNoteRef.current) return;
    const toolbar = atlasToolbarRef.current, note = atlasNoteRef.current;
    const container = note.offsetParent;
    if (!(container instanceof HTMLElement) || toolbar.offsetParent !== container) return;
    const measure = () => {
      //  The imperative canvas may still have its old height when React's new height prop arrives.
      //  Measure all offsets against that same current DOM parent, then observe its eventual resize.
      const next = atlasContentInsets({ containerHeight: container.clientHeight,
        toolbarTop: toolbar.offsetTop, toolbarHeight: toolbar.offsetHeight, noteTop: note.offsetTop });
      setAtlasInsets(previous => previous.top === next.top && previous.bottom === next.bottom ? previous : next);
    };
    const observer = new ResizeObserver(measure);
    observer.observe(container);observer.observe(toolbar);observer.observe(note);measure();
    return () => observer.disconnect();
  }, [viewMode,width,height]);

  const lastScopeFocus = useRef<string | null>(null);
  useEffect(() => {
    const request = `${viewMode}:${focusId ?? ""}`;
    if (lastScopeFocus.current === request) return;
    lastScopeFocus.current = request;
    if (viewMode === "atlas") setAtlasLayer(scope => atlasScopeForFocus(scope, focusId, payload.nodes));
  }, [focusId, viewMode, payload]);

  const [hover, setHover] = useState<any>(null);
  /*
   *  The readout and the layer axis share the top-left corner, so they must negotiate for it.
   * Operator-reported twice: the card sat on top of the first axis row and clipped its glyphs.
   * Shrinking the card makes that rarer, not impossible — whether they collide depends on where
   * the topmost layer happens to PROJECT, which changes with every camera move. So the card is
   * measured and the axis rows that fall inside its band indent past it. Self-correcting, because
   * it reads the real rect rather than a guessed constant.

*/
  const readoutRef = useRef<HTMLDivElement | null>(null);
  const [readoutBox, setReadoutBox] = useState<{ w: number; h: number } | null>(null);
  useEffect(() => {
    if (!hover) { setReadoutBox(null); return; }
    const el = readoutRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    setReadoutBox({ w: Math.round(r.width), h: Math.round(r.height) });
  }, [hover]);

  const [settled, setSettled] = useState(false);

  /*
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

  //  ── the filtered render graph ────────────────────────────────────────────────────────────────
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
    //  degree is recomputed on the filtered set — a hub of the whole graph is not necessarily a hub
    //  of the mechanistic subgraph, and sizing by the unfiltered degree would lie about the view.

    //   `endId` IS LOAD-BEARING. react-force-graph MUTATES the link objects it is given: after the
    //  first render `link.source` is no longer the string id, it is the NODE OBJECT. Keying the
    //  degree map off the raw value therefore produces object keys on every re-filter, `keep` stops
    //  matching `node.id`, and the view renders 0 nodes with the edges still counted — which is
    //  exactly what the FPS measurement caught before this comment existed.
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
    //  REUSE the object per id (see `nodeCache` above) and update the derived fields IN PLACE, so a
    //  link that d3 already resolved keeps pointing at a node the simulation still owns.
    const cache = nodeCache.current;
    const nodes: FullRenderNode[] = payload.nodes
      .filter((n) => keep.has(n.id))
      .map((n) => {
        const cls = (LAYER_ORDER.includes(n.node_class as SpineClass)
          ? n.node_class : "Unknown") as SpineClass;
        let obj = cache.get(n.id);
        const fresh = !obj;
        if (!obj) { obj = { ...n } as FullRenderNode; cache.set(n.id, obj); }
        obj.cls = cls;
        obj.degree = deg.get(n.id) ?? 0;
        obj.fy = layerMap.get(cls) ?? layerY(cls);
        /*
         *  Seed the angle at initialisation, not only in the force — and this was the whole
         * difference between sectors that exist and sectors you can see.
         * The corral is proportional to `alpha`, which decays as the simulation cools. That was
         * fine for the community angle because those targets were DERIVED from the emergent
         * layout, so a node started near its own wedge and only had to be nudged. An ontology
         * sector has no such relationship to a random starting position: a node can need to travel
         * up to π radians, and alpha runs out first. Measured by eye twice — the sectors were
         * being computed and applied, and the Top view was still a uniform disc.
         * Placing the node inside its wedge to begin with turns the corral back into what it is
         * good at: holding a position, not driving a migration. Jitter fills the wedge instead of
         * stacking every member on the centre line, and the radius is seeded from `degree` only
         * enough to break ties — the trap owns the radius and will overwrite it.
         *  Only on first sight of a node. `cache` persists render objects across filter changes;
         * re-seeding an existing node would teleport a settled layout every time a filter moved.

*/
        //  `x`/`z` are d3 simulation state, added at runtime and absent from FullRenderNode.
        const sim = obj as unknown as { x?: number; z?: number };
        if (fresh && sim.x === undefined) {
          const hit = getSectorForNode(n as any);
          if (hit) {
            const jitter = (Math.random() - 0.5) * 2 * hit.halfWidthRad * 0.9;
            const th = hit.angleRad + jitter;
            const r = PLANE_RADIUS * (0.25 + Math.random() * 0.5);
            sim.x = Math.cos(th) * r;
            sim.z = Math.sin(th) * r;
          }
        }
        return obj;
      });

    //   Hand back fresh link objects with string endpoints. `payload.links` were mutated in place
    //  by the renderer on a previous pass, so passing them through re-binds nothing (d3 skips an
    //  endpoint that is already an object). Re-stringifying forces re-resolution against THIS node
    //  array. It is the same shape `dedupeLinks` already produces for the traversal view, which is
    //  why SpineGraph never showed this bug.
    const rebound = shown.map((l) => ({ ...l, source: endId(l.source), target: endId(l.target) }));

    if (viewMode === "atlas" && atlasLayer !== "all") {
      const inLayer = nodes.filter((n) => (n.node_class || n.cls) === atlasLayer);
      const ids = new Set(inLayer.map((n) => n.id));
      return { nodes: inLayer, links: rebound.filter((l) => ids.has(l.source as string) && ids.has(l.target as string)) };
    }
    return { nodes, links: rebound };
  }, [payload, filters, viewMode, atlasLayer]);

  //  The galaxy core (most connected metabolites in view) exists only in the all-classes landscape;
  //  a class detail view is that class alone.
  const atlasLayout = useMemo(() => buildAtlasLayout(data.nodes, width / Math.max(height, 1),
    atlasLayer === "all" ? atlasHubIds(data.nodes, data.links) : new Set()), [data, width, height, atlasLayer]);
  /*
* Fly-to target: a group key from the HUD (`core`, a class, or `Class:Sector`), or null.
*/
  const [atlasFly, setAtlasFly] = useState<string | null>(null);
  //  A class or view change reframes the camera itself; clearing the fly-to target then must not
  //  animate a second time.
  const flySilentClear = useRef(false);
  useEffect(() => { if (atlasFly) flySilentClear.current = true; setAtlasFly(null); }, [atlasLayer, viewMode]);
  const atlasFlyGroup = useMemo(() => {
    if (viewMode !== "atlas" || !atlasFly) return null;
    return [atlasLayout.core, ...atlasLayout.classes, ...atlasLayout.sectors].find(g => g?.key === atlasFly) ?? null;
  }, [viewMode, atlasFly, atlasLayout]);
  const atlasFlyIds = useMemo(() => atlasFlyGroup ? new Set(atlasFlyGroup.ids) : null, [atlasFlyGroup]);
  const atlasRef = useRef({ on: false });
  atlasRef.current.on = viewMode === "atlas";
  const atlasClasses = useMemo(() => [...new Set(payload.nodes.map(n => n.node_class || "Unknown"))]
    .sort((a,b) => {
      const order = (c: string) => { const i = (LAYER_ORDER as string[]).indexOf(c); return i < 0 ? 99 : i; };
      return order(a)-order(b) || a.localeCompare(b);
    }), [payload]);
  const atlasSelection = useMemo(() => new Set([
    ...(highlightIds ?? []), ...(focusId ? [focusId] : []), ...(atlasSelectedId ? [atlasSelectedId] : []),
  ]), [highlightIds, focusId, atlasSelectedId]);
  const drawnAtlasLinks = useMemo(() => atlasConnections === "all" ? data.links.length : data.links.filter(l => {
    const id = (v: any) => v?.id ?? v;
    return atlasSelection.has(id(l.source)) || atlasSelection.has(id(l.target));
  }).length, [data, atlasConnections, atlasSelection]);

  //  Re-settle whenever the filtered set changes; bounded so the simulation stops instead of
  //  spinning the GPU forever on 25k links.
  useEffect(() => { setSettled(viewMode === "atlas"); }, [filters, viewMode]);

  /*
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
    //  0.15% of the disc radius per tick is visually indistinguishable from stationary.
    if (moved < PLANE_RADIUS * 0.0015) {
      //  Three consecutive quiet ticks, so one slow frame cannot end the state early.
      if (++quietTicks.current >= 3) setSettled(true);
    } else {
      quietTicks.current = 0;
    }
  };

  //  Dev-only measurement handle. A canvas screenshots identically whether the links track their
  //  nodes or not, so the only way to FALSIFY a render claim from outside is to read the graph the
  //  renderer is actually holding. `app/frontend/measure_fullgraph.mjs` uses this to assert link/node
  //  object identity after a filter change and to count frames. Stripped from production builds.

  //   It must expose `data`, NOT `fgRef.current`. react-force-graph's ref carries the imperative
  //  methods (cameraPosition, d3Force, zoomToFit) and NOT `graphData` — that is a prop. The first
  //  version of this handle reached for `fgRef.current.graphData()` and the probe died on
  //  "not a function", which is the harness failing, not the app. `data` IS the object the renderer
  //  is given, and the library mutates those very link objects in place, so it is the correct and
  //  only honest read.
  useEffect(() => {
    //  cast: this tsconfig does not pull in "vite/client", so `import.meta.env` is untyped here.
    //  A one-line cast beats adding a d.ts file for a single DEV-only read.
    if (!(import.meta as any).env?.DEV) return;
    const ref = fgRef.current;
    (window as any).__fg = {
      data,
      ref,
      //  Community assignment, exposed on the SAME dev-only seam as the rest of the render state.
      //  Without it the only way to check whether the continents are real is to re-implement label
      //  propagation in the probe, which would then be testing the probe's copy and not the app's.
      clusters,
      //  Draw calls are the acceptance gate for the batching work, and they are structural — a
      //  property of how many objects the scene holds, reproducible on any machine. Frame rate under
      //  the headless harness is a SOFTWARE-RASTERISER FLOOR (measure_fullgraph.mjs:34) and is
      //  reported but never gated on.
      renderer: () => ref?.renderer?.() ?? null,
      scene: () => ref?.scene?.() ?? null,
      //  The DRAWN coordinates, not the simulation's. See `displayPositions`.
      display: () => batchRef.current?.displayPositions() ?? [],
      //  DEV seam over the picker itself. A probe that clicks and then reads the DOM cannot tell
      //  "the pick missed" from "the pick hit and the consumer did something else" — and a body-text
      //  regex for a CURIE matches the header's own search placeholder, which is how one diagnosis
      //  went wrong. This returns what `pick()` actually resolved.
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

  //  ── COMMUNITY STRUCTURE ────────────────────────────────────────────────────────────────────
  //  Computed ONCE per filtered graph, never per tick. Label propagation is O(E) per round over
  //  ~27k edges — a few milliseconds — but it is still thousands of times the cost of the per-tick
  //  force that reads it, so the two must not be confused. `rationale in lib/communities.ts`.
  const clusters = useMemo(() => {
    const nodes = (data as any).nodes as { id: string; cls: string }[];
    const links = (data as any).links as { source: unknown; target: unknown; support?: number }[];
    const label = detectCommunities(nodes, links);
    const { angleOf, widthOf, sizes } = assignSectors(label);

    /*
     * ── ontology sectors, layered over the emergent ones ───────────────────────────────────
     *  Sector where declared, community where not — and the fallback is the whole design.
     * The declared partition (`getSectorForNode`) classifies 50.8% of the served nodes; measured
     * per class it runs from Enzyme 98.8% (EC numbers are an authority) down to Outcome 25.3%
     * (the five declared disease wedges genuinely do not span asthma, allergy, sepsis, arthritis
     * or osteoporosis). Driving the angle from sectors ALONE would therefore have unsorted half
     * the graph — so an unsectored node keeps the community angle it already had, and nothing
     * regresses for the nodes the ontology has no rule for.
     *  And this trades away one property, deliberately. The community angle put the SAME group
     * at the SAME angle on every layer, so a mechanism axis stacked into a vertical wedge — the
     * "continents". Ontology sectors are per-class by construction (Bacteroidetes exists only on
     * Microbe), so a sectored node's angle no longer aligns with its partners on other planes.
     * stated intent, and it is recorded here because the loss is real and is not a bug.
     * Keys are CLASS-SCOPED: two classes may declare a wedge at the same angle and they are not
     * the same group.

*/
    const sLabel = new Map(label);
    const sAngle = new Map(angleOf);
    const sWidth = new Map(widthOf);
    let sectored = 0;
    for (const n of nodes as any[]) {
      const hit = getSectorForNode(n);
      if (!hit) continue;
      const key = `${n.cls ?? n.node_class}\u00b7${hit.sector}`;
      sLabel.set(n.id, key);
      sAngle.set(key, hit.angleRad);
      sWidth.set(key, hit.halfWidthRad * 2);
      sectored++;
    }
    return { label: sLabel, angleOf: sAngle, widthOf: sWidth, sizes,
             sectored, nodeTotal: (nodes as any[]).length,
             evidence: evidenceWeight(nodes, links) };
  }, [data]);

  /*
   * Per-layer disc radius, hoisted so the TRAP and the GUIDE PLATE read the same number.
   *  It used to live inside the force, and once the plates existed that would have been two
   * independent derivations of the same geometry — the exact shape of drift where a ring is drawn
   * at one radius while the nodes settle at another, and nothing reports a mismatch because both
   * are individually "correct". One source, two readers.
   * Equal density means area proportional to n, i.e. radius proportional to sqrt(n): a 3,475-node
   * layer earns ~4.8x the radius of a 153-node one. The 0.34 floor keeps a 4-node layer from
   * collapsing to a point, which reads as missing data rather than as a small layer.

*/
  /*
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
   *  And the fix is not in this function. A `crowd` term — scale trap stiffness with a layer's
   * population, since its total charge does — was written for exactly this diagnosis, Measured, and
   * REJECTED: worst-class max went 41,650 → 624,007, because d3 integrates with explicit Euler and a
   * force that grows with displacement overshoots into its own next step. The numbers are at the
   * `planeTrap` force below. `crowd` therefore exists in NO code path — `layerScale` is √n with a
   * floor and nothing else — and containment moved to render time, where `radialSquash`
   * (lib/batchedScene.ts) bounds every node by construction with no integrator to fight.

*/
  const layerScale = useMemo(() => {
    const count = new Map<string, number>();
    for (const n of (data as any).nodes) count.set(n.cls, (count.get(n.cls) ?? 0) + 1);
    const REF_N = 3500;    //  the largest layer served; the one allowed the full ellipse
    const out = new Map<string, number>();
    //   A dimensionless scale, not a radius. The layer is an ellipse now, so a per-layer size has
    //  to move BOTH semi-axes together — storing one radius and multiplying it into `a` while `b`
    //  stayed fixed would let a small layer keep the full depth extent and quietly re-break the
    //  non-overlap bound that `PLANE_RADIUS` exists to hold.
    for (const [cls, c] of count) {
      out.set(cls, Math.min(1, Math.max(0.34, Math.sqrt(c / REF_N))));
    }
    return { scale: out };
  }, [data]);

  /*
   * The renderer's EPOCH. `<ForceGraph3D key={`fg-${glEpoch}`}>` remounts whenever it changes — a
   * WebGL context restore, the watchdog's rebuild, or the manual "Rebuild the view" — and a remount is
   * a brand-new renderer: new camera, new d3 simulation, new scene.
   *  Declared above every effect that lists it, and that placement is load-bearing: a dependency
   * array is evaluated during render, so declaring it further down is a temporal-dead-zone
   * ReferenceError rather than a subtle bug. It moved up here on 2026-09-10 so the FORCE effect below
   * could depend on it: that effect was keyed on the data alone, so every remounted renderer ran on
   * d3's default forces — measured, per-class median in-plane radius Microbe 1,454 -> 254 after one
   * remount. The attach effects and the opening pose further down are keyed on it for the same reason.

*/
  const [glState, setGlState] = useState<"ok" | "lost" | "restored">("ok");
  const [glEpoch, setGlEpoch] = useState(0);


  //  ── LAYOUT FORCES ──────────────────────────────────────────────────────────────────────────
  //   The view was a narrow vertical cylinder, and the layer gap was not the (ONLY) CAUSE.
  //  Every node has a pinned `fy`, so the layers were always at the right heights; what collapsed
  //  was the X/Z spread WITHIN each layer. The simulation had never had its forces configured at
  //  all — it ran on d3-force-3d defaults (charge −30, link distance 30), which are tuned for a few
  //  hundred free nodes, not for thousands constrained to a plane. At that strength the link force
  //  wins everywhere and every layer contracts to a point, which is exactly the reported "linear
  //  cylinder": correct stacking, no disc.

  //  Raising LAYER_GAP alone would have made it TALLER and no wider, because `PLANE_RADIUS` is a
  //  ceiling the layout may use, not a force that fills it. These two changes are one fix.

  //   Bounded by construction, so this cannot become a simulation that never settles:
  //    · `distanceMax` caps charge range. It is doing TWO jobs and the second one is the load-bearing
  //      one: it bounds the O(n²) cost, and it is what keeps each layer a filled disc instead of a
  //      balloon (see the note at the call site — a layer-wide range cannot be contained by any
  //      achievable trap).
  //    · `cooldownTicks={200}` on the renderer already bounds the run; the forces below only change
  //      where it lands within those ticks, never how many it takes.
  //    · velocityDecay is RAISED, not lowered. Stronger repulsion with the default 0.4 damping
  //      overshoots and oscillates; 0.55 is what makes a 2.7× charge settle instead of ring.
  //   Deferred one frame, and that is a fix rather than caution. Running this synchronously on the
  //  `data` change threw `Cannot read properties of undefined (reading 'tick')` into the console:
  //  the effect fires before react-force-graph has built the simulation for the new graph, so
  //  `d3Force("charge")` hands back a force object that is not yet bound to one and reheating it
  //  ticks nothing. The error was recorded here as non-fatal — the layout still ran on defaults — and
  //   That is not what it does: the throw happens a frame later inside the library's
  //  animation cycle and ends the render loop, out of reach of any try/catch here. See `layoutBuilt`.
  useEffect(() => {
    /*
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
    //   `d3Force("charge")` exists before the library has built a layout, so it is not readiness
    // . three-forcegraph creates its d3 simulation — default forces included — when the
    //  component is constructed, but assigns `state.layout` only inside its first digest, a debounced
    //  `setTimeout(1)`. A reheat that lands in between sets `engineRunning` with no layout, and the
    //  next animation frame throws `Cannot read properties of undefined (reading 'tick')` from inside
    //  3d-force-graph's `_animationCycle` — which re-registers requestAnimationFrame only after the
    //  tick, so the throw ends the render loop. Measured with the digest pushed behind one frame: the
    //  loop stopped after 2 frames on every run. The try/catch in `run` cannot see it, because it is
    //  raised a frame later inside the library.

    //  The link force is the witness: the digest binds the graph's links to it in the same synchronous
    //  block that assigns the layout, and a remounted renderer brings a fresh, empty one. A graph with
    //  no links has nothing to bind, so it cannot be witnessed; there the manual reheat is skipped and
    //  the digest's own reheat (`alpha(1)` plus a countdown reset) starts the configured forces instead.
    const layoutBuilt = (fg: any) =>
      (fg?.d3Force?.("link")?.links?.()?.length ?? 0) > 0 || engineTicks.current > 0;
    const attempt = () => {
      const fg = fgRef.current;
      const ready = !!fg?.d3Force && !!fg?.d3ReheatSimulation && !!fg.d3Force("charge")
                    && (layoutBuilt(fg) || data.links.length === 0);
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
        //  Measured against the disc it has to fill, never chosen. Repulsion sets how far the cloud
        //  spreads; the trap only bounds it. Swept at the current geometry: −2200 → p95 radius 2018
        //  (under-filled, aspect 2.03), −3500 → 2369, −4500 → 2562 but the tightest layer gap fell to
        //  exactly 0.000 NDC, which is a coin-flip between runs. −3500 is the widest setting that
        //  still separates all six pairs with margin.
        charge?.strength?.(-3500);
        //   The range matters more than the strength, and that was not obvious. At 465 (which is
        //  1.6·PLANE_RADIUS, i.e. effectively layer-wide) every node repels every other, so the layer
        //  inflates globally and no achievable trap holds it: tripling the trap from 12 to 34 moved
        //  the Microbe p95 only 514.9 → 447.1, still far outside the 290.5 ceiling. Shortening the
        //  range makes repulsion LOCAL — neighbours push apart, the layer as a whole does not blow
        //  up — which is what produces an evenly filled disc at a bounded radius rather than a
        //  balloon. Measured p95 for Microbe: 60 → 215.7, 110 → 274.1, 180 → 337.8. 110 sits just
        //  inside the ceiling with 56 of 6,072 nodes (0.9%) past it, as a soft tail and not a wall.
        //  Expressed as a FRACTION of the disc radius, not as a bare number. 110 was measured at
        //  PLANE_RADIUS 275 (a 0.40 ratio); when the radius moved to 620 for the aspect-ratio fix,
        //  a literal 110 would have left the middle of each disc hollow — the repulsion range would
        //  no longer reach across the area it has to fill.
        charge?.distanceMax?.(PLANE_RADIUS * 0.40);
        const link: any = fg.d3Force("link");
        //  Longer rest length so an edge stops acting as a spring pulling both layers to the axis.
        link?.distance?.(70);
        link?.strength?.(0.12);
        //   Containment, because the widening overshot its own geometric bound. `PLANE_RADIUS` is
        //  not a preference: it is derived in `spine.ts` from 2R·sinθ < GAP·cosθ, the condition under
        //  which adjacent layers do not overlap on screen at the view elevation. Measured after the
        //  charge increase, the Microbe layer's MEDIAN in-plane radius was 344.8 against a ceiling of
        //  290.5 — i.e. most of the largest layer had left the disc it is allowed to occupy, and the
        //  layers would have bled into each other again in exactly the way the derivation exists to
        //  prevent. Tuning the charge down until the median happened to fit would leave the invariant
        //  true by luck; this makes it true by construction.

        //  Applied as a custom force rather than a post-tick fixup so it participates in the
        //  simulation: nodes are pulled back proportionally to how far outside they are, which
        //  settles smoothly, instead of being teleported onto the rim where they would pile into a
        //  visible ring.

        //   A hard clamp builds the ring it is blamed for. The previous version bounded the disc by
        //  rescaling any node past `PLANE_RADIUS` back onto the boundary and killing its outward
        //  velocity. The charge keeps pushing outward every tick, so that boundary is a WALL and
        //  nodes pile against it. Measured on the Microbe layer: 1,596 of 3,475 nodes — 46% — sat in
        //  a single radial bin at the edge, against 591 for an evenly filled disc. The invariant it
        //  enforced was true and the picture it produced was a donut.

        //   And the check that passed it could not have failed. "Median radius under the ceiling"
        //  is satisfied by a rim pile and by a filled disc alike; the two differ in the SHAPE of the
        //  radial distribution, which the median discards. The instrument is now the distribution
        //  itself (`probe_radial.mjs`): for uniform surface density the count in equal-width radial
        //  bins rises linearly with r, so a ring is a spike and a hollow centre is a deficit.

        //   The replacement is a harmonic trap, and the choice is physical rather than tuned. A 2D
        //  system of mutually repelling points confined by a force proportional to −r settles into a
        //  disc of near-uniform density; there is no wall to pile against because the restoring force
        //  grows smoothly from zero at the centre. Confinement and even spread are then the same
        //  mechanism, not two knobs fighting each other.

        //  The trap is scaled PER LAYER by √n. Equal density means area ∝ n, i.e. radius ∝ √n, so a
        //  3,475-node layer earns ~4.8× the radius of a 153-node one instead of every layer being
        //  handed the same disc — which is what left Metabolite as a dot at the centre while Microbe
        //  hit the wall. `PLANE_RADIUS` remains the ceiling, but is now approached asymptotically.
        const targetScale = layerScale.scale;
        fg.d3Force?.("planeTrap", (alpha: number) => {
          for (const n of (data as any).nodes) {
            const R = (targetScale.get(n.cls) ?? 1) * PLANE_RADIUS;
            const x = n.x ?? 0, z = n.z ?? 0;
            //  Restoring acceleration ∝ r/R, so it is gentle well inside the disc and firm at its
            //  edge — and, crucially, CONTINUOUS across it. Nothing is teleported and nothing has its
            //  velocity zeroed, so there is no surface for nodes to accumulate on.

            //  22 is measured, and its weak leverage is the point: on its own, 12 → 34 moved the
            //  Microbe p95 by only 13%, because a globally-repelling layer cannot be reined in by a
            //  trap. It became effective once the charge range was shortened (see `distanceMax`).
            //  The two are one setting; changing either alone reproduces one of the two artifacts.

            //   Evidence sets the stiffness, not a target radius. A well-corroborated node gets a
            //  tighter trap and therefore settles further in; a node whose every edge rests on one
            //  paper gets a slacker one and drifts to the rim. The result is a density gradient with
            //  NO preferred circle. Pulling strong nodes TOWARD a small radius would have been the
            //  obvious implementation and would have rebuilt the ring artifact at that radius — the
            //  failure this layout already shipped once.
            const ev = evidence.get(n.id) ?? 0;      //  0 = single-paper only, 1 = well corroborated
            //   A small layer needs a firmer trap, and the reason is the opposite of intuition.
            //  The trap was tuned to balance CHARGE, which scales with how many nodes are in the
            //  layer. A 7-node Outcome layer has almost no internal repulsion — but it still has
            //  LINKS to partners sitting far out on much wider planes, and those drag it outward
            //  with nothing pushing back. Measured: Outcome reached p95 radius 1990 against its 826
            //  allowance and was the ONE layer pair still overlapping on screen.

            //  Dividing by the layer's own scale restores the balance: a full-size layer is
            //  unchanged (scale 1), a floor-size one is held ~3x more firmly, which is roughly the
            //  ratio by which its charge is missing.
            const s = targetScale.get(n.cls) ?? 1;
            //   Stiffening this trap to contain tier=all was tried and it diverges. Measured
            //  2026-08-16, and recorded because the pull to re-try it is strong and the failure
            //  looks like under-tuning rather than instability.

            //  Two terms were added — `crowd` (scale stiffness with a layer's population, since its
            //  total charge does) and `wall` (stiffness rising with the excess beyond R, making the
            //  restoring force quadratic outside the disc). Both are physically reasonable. Measured
            //  per-class p50/p95/max at tier=all:

            //      baseline            Microbe p50 1,839 · worst-class max  41,650
            //      + crowd + wall      Microbe p50 5,656 · worst-class max 624,007

            //  The tail EXPLODED. d3 integrates with explicit Euler, so a force that grows with
            //  displacement overshoots, and the overshoot feeds the next step's force — the stiffer
            //  the trap, the faster it runs away. This file already recorded that exact result from
            //  the elliptical-trap attempt ("raising the depth stiffness made it WORSE ... because
            //  an explicit integrator overshoots"), and the conclusion there was the right one here:
            //  the bound is a property of the PICTURE, not of the layout.

            //  So the trap is left EXACTLY as swept, and containment moved to render time, where a
            //  saturating radial map bounds every node by construction with no integrator to fight
            //  (`radialSquash` in lib/batchedScene.ts).
            const k = (alpha * 22.0 * (1 + ev * 0.85)) / Math.max(0.34, s);
            //   The simulation is circular again, and the ellipse moved to render time.
            //  Three force-side attempts to flatten Z all failed, each in an instructive way:
            //  a proportional elliptical trap left depth 3.3x over bound; raising the depth
            //  stiffness made it WORSE (max depth 17,375 -> 36,347 -> 75,541 at Z_STIFF 26/90/200)
            //  because an explicit integrator overshoots; and a cubic term killed the browser tab
            //  with a V8 OOM. Velocity damping was stable but only slows Z motion — it cannot bound
            //  Z POSITION against a charge that keeps re-injecting it.

            //  The charge is isotropic and cannot be told otherwise, so a layer's simulated shape
            //  wants to be round. Fighting that is a losing, unstable game. The ellipse is a
            //  property of the PICTURE, not of the layout, so it is applied where pictures are
            //  made — see `Z_SQUASH` in `batchedScene.ts`. Every measured property of this layout
            //  (filled discs, no ring, continent concentration) is preserved exactly, because the
            //  simulation it was measured on is unchanged.
            n.vx = (n.vx ?? 0) - (x / R) * k;
            n.vz = (n.vz ?? 0) - (z / R) * k;

            //   Outward-only drag beyond the disc. The trap above is a restoring FORCE, and a
            //  force competes with alpha: it is strongest exactly when the simulation is hottest and
            //  decays as `alpha` does. Measured — the escape happens in the first ~30 ticks while
            //  charge is explosive, and by the time the trap dominates, `alpha` is ~0.01 and there
            //  are not enough ticks left in `cooldownTicks={200}` to walk 20,000 units back. The
            //  per-class distribution shows precisely that shape: Pathway p50 1,542 (contained) but
            //  p95 20,827 (escaped and stranded). A contained median with a runaway tail is not a
            //  trap that is too weak, it is a trap that arrived too late.

            //  This removes the OUTWARD component of velocity once a node is already outside its
            //  disc, and only that component. Inward motion is untouched, so the trap can still
            //  retrieve a node at full speed — the asymmetry is the entire mechanism, and it is why
            //  this converges in the ticks available instead of needing a longer cooldown.

            //   Not a position clamp, and the distinction is the one this file already paid for.
            //  Nothing is teleported onto the rim and no node's position is rewritten, so the 46%-in-
            //  one-radial-bin ring artifact cannot recur: a node that arrives at the boundary with
            //  inward velocity keeps it and passes straight through.
            //  Measured and rejected, kept as a note so it is not re-attempted: damping outward
            //  velocity beyond the disc made containment WORSE, not better (Microbe p50 1,839 ->
            //  7,292). d3 applies forces in registration order and integrates afterwards, so charge
            //  re-injects outward velocity after this force has run — the drag lands on the wrong
            //  side of the integrator and mostly removes the inward overshoot that was doing the
            //  retrieving. Velocity is not this force's to edit; position error is.
          }
        });

        //  ── SECTOR ANGLE: declared ontology wedges, community wedges elsewhere ───────────────
        //  Renamed from `communityAngle` 2026-08-21: the targets now come from `getSectorForNode`
        //  where the ontology declares one, and from label propagation only where it does not.
        //  The MECHANICS below are unchanged and deliberately so — the corral is what makes either
        //  target source work, and it is the part that was measured.
        //   TANGENTIAL ONLY. This force rotates a node around its layer toward its community's
        //  direction and does not touch its radius — the radius belongs to the trap above. Keeping
        //  the two on separate degrees of freedom is what lets community and evidence both be
        //  encoded without fighting: an angular force that also pulled inward would flatten the
        //  evidence gradient, and a radial one would smear the continents.

        //  The same community gets the SAME angle on every layer, so a mechanism axis stacks into a
        //  vertical wedge instead of landing somewhere different on each plane. That vertical
        //  coherence is the whole point: it is what makes a gut–immune or lipid-metabolism grouping
        //  legible as one continent running through the graph.
        fg.d3Force?.("sectorAngle", (alpha: number) => {
          //  Redundant in atlas mode: the lobe force below places nodes by sector directly, and an
          //  angular corral around a centre the nodes have left is meaningless.
          for (const n of (data as any).nodes) {
            const target = angleOf.get(label.get(n.id) ?? "");
            if (target === undefined) continue;       //  tail community: left to the trap
            const x = n.x ?? 0, z = n.z ?? 0;
            const r = Math.hypot(x, z);
            if (r < 12) continue;                     //  near the axis an angle is meaningless
            const cur = Math.atan2(z, x);
            //  Signed shortest angular distance to the wedge CENTRE, in (−π, π].
            let d = target - cur;
            while (d > Math.PI) d -= Math.PI * 2;
            while (d < -Math.PI) d += Math.PI * 2;
            //   A corral, not a point attractor. Inside its own wedge a node is left alone; only a
            //  node that has drifted out is pushed back, and only by the amount it is out by. An
            //  attractor pointed at the wedge's centre line would compress every community onto a
            //  spoke and recreate, in angle, exactly the packing fight that equal-width wedges lost.
            //  This is the same lesson as the trap that replaced the radial wall: bound the region,
            //  do not name a target inside it.
            const halfW = (widthOf.get(label.get(n.id) ?? "") ?? 0) / 2;
            const over = Math.abs(d) - halfW;
            if (over <= 0) continue;
            //  sin of the excess: smoothly signed, so a node takes the short way round rather than
            //  jumping across the circle, and vanishes as it reaches the wedge boundary.
            const err = Math.sign(d) * Math.sin(Math.min(over, Math.PI / 2));
            //  Tangential unit vector at angle θ is (−sinθ, cosθ) = (−z/r, x/r). Applying the
            //  acceleration along it changes the angle and leaves the radius alone, which is the
            //  separation this force depends on.
            //   Scaled with the charge, not set independently. This was 70 when the charge was
            //  −80; raising the charge to −900 to fill the wider disc silently overwhelmed it, and
            //  continent concentration fell from R 0.94/0.88/0.90 to 0.78/0.57/0.69 — the continents
            //  were being blown apart by the same change that made the view wide. Restoring the
            //  ratio (300 against −900) brings them back to R 0.92–0.97. The two are one setting:
            //  whenever the charge moves for spread, this moves with it or the grouping dissolves.
            const k = alpha * 300.0 * err;
            n.vx = (n.vx ?? 0) - (z / r) * k;
            n.vz = (n.vz ?? 0) + (x / r) * k;
          }
        });
        fg.d3VelocityDecay?.(0.55);
        //  Only once a layout exists — see `layoutBuilt`. Before it, the digest's own reheat applies these.
        if (layoutBuilt(fg)) fg.d3ReheatSimulation?.();
      } catch (e) {
        //  A force API that moved is a layout regression, never a crashed view: the simulation
        //  keeps its defaults and the graph still renders.
        if ((import.meta as any).env?.DEV) {
          (window as any).__forceState = { applied: false, threw: String(e).slice(0, 120) };
        }
      }
    };
    id = requestAnimationFrame(attempt);
    return () => { cancelAnimationFrame(id); void applied; };
  }, [data, clusters, layerScale, glEpoch]);

  //  ── VIEWPORT CONTROL ───────────────────────────────────────────────────────────────────────
  //  `panMode` rebinds the LEFT mouse button between ROTATE and PAN on the OrbitControls instance.
  //  Every pointing device has a left-drag; not every one has a discoverable right-drag, which is
  //  why panning was reported as missing when it was in fact only bound to a gesture nobody tried.
  const [panMode, setPanMode] = useState(false);

  //   WRITTEN FOR **TRACKBALL** (the control type in use) BUT FEATURE-DETECTED, not type-checked.
  //  Trackball and Orbit expose overlapping-but-different surfaces: both have `mouseButtons`, only
  //  Orbit has `enablePan` / `screenSpacePanning`, only Trackball has `noPan` / `noRotate`. Setting
  //  whichever exists means flipping `controlType` later cannot silently break the pan toggle —
  //  which is exactly what would have happened if this had been written against one API by name.
  useEffect(() => {
    const c: any = fgRef.current?.controls?.();
    if (!c) return;
    if ("enablePan" in c) c.enablePan = true;              //  Orbit
    if ("screenSpacePanning" in c) c.screenSpacePanning = true;
    if ("noPan" in c) c.noPan = false;                     //  Trackball
    if ("noRotate" in c) c.noRotate = false;               //  never disable rotation outright —
                                                           //  the mode swap is per-BUTTON, not global
    //  THREE.MOUSE enum values, inlined: 0 ROTATE, 1 DOLLY, 2 PAN. Importing the constants would
    //  pull a three.js namespace into a file that otherwise only touches the graph wrapper.
    if (c.mouseButtons) c.mouseButtons.LEFT = (viewMode === "atlas" || panMode) ? 2 : 0;
    //  Touch: one finger follows the mode; two fingers always pinch-zoom + pan.
    if (c.touches) c.touches.ONE = (viewMode === "atlas" || panMode) ? 2 : 0;
    c.update?.();
  }, [panMode, settled, viewMode, glEpoch]);

  //  The renderer defaults to a 50,000-unit control limit. Narrow/telephoto fits can legitimately
  //  exceed it; reserve finite headroom before moving so controls and the far plane cannot undo a fit.
  const moveCamera = (position: CameraPoint, target: CameraPoint | undefined, duration: number) => {
    const fg = fgRef.current, cam = fg?.camera?.(), controls = fg?.controls?.();
    if (!fg || !cam) return;
    const lookAt = target ?? controls?.target ?? { x: 0, y: 0, z: 0 };
    const distance = Math.max(1, Math.hypot(position.x - lookAt.x, position.y - lookAt.y, position.z - lookAt.z));
    const range = cameraRangeForDistance(distance, controls?.maxDistance ?? 50000, cam.far ?? 125000);
    if (controls) controls.maxDistance = range.maxDistance;
    if (cam.far !== range.far) { cam.far = range.far; cam.updateProjectionMatrix(); }
    fg.cameraPosition(position, target, duration);
  };

  /*
* Dolly the camera along its own view vector. `factor < 1` moves closer.
*/
  const dolly = (factor: number) => {
    const fg = fgRef.current;
    if (!fg) return;
    const p = fg.cameraPosition();
    const target = fg.controls?.()?.target ?? {x:0,y:0,z:0};
    moveCamera({ x: target.x+(p.x-target.x)*factor, y: target.y+(p.y-target.y)*factor,
      z: target.z+(p.z-target.z)*factor }, undefined, 300);
  };

  //  Resolve route/vertical-span bounds once per dataset, not from millions of curve vertices per frame.
  const framingEnvelope = useMemo(() => {
    const nodeRadius = Math.max(0.34, ...layerScale.scale.values()) * PLANE_RADIUS;
    const byId = new Map(data.nodes.map(n => [n.id, n]));
    const end = (value: unknown) => typeof value === "object" && value !== null ? String((value as { id: unknown }).id) : String(value);
    let halfHeight = 0, hasBypass = false, interiorVerticalSpan: number | null = null;
    for (const node of data.nodes) halfHeight = Math.max(halfHeight, Math.abs(node.fy));
    for (const link of data.links) {
      const a = byId.get(end(link.source)), b = byId.get(end(link.target));
      if (!a || !b) continue;
      if (routeOf(link.tier, b.cls) === "bypass") hasBypass = true;
      else interiorVerticalSpan = Math.max(interiorVerticalSpan ?? 0, Math.abs(a.fy - b.fy));
    }
    return { radius: maximumDrawnRadius(nodeRadius, hasBypass, interiorVerticalSpan), halfHeight };
  }, [data, layerScale]);

  //   The region quick-nav chips were removed (2026-08-16, operator-reported). They rendered a
  //  floating pill bar over the canvas with SCFA / Gut-Immune / Lipid / Gut-Brain and a "Show all"
  //  reset, and clicking one flew the camera to that region's wedge and dimmed the rest.

  //   `REGIONS`, `resolveRegion` and `BatchedGraph.setHighlight` went with them rather than being
  //  LEFT BEHIND. They were correct, tested code that nothing would have called — which is the
  //  declared-not-wired shape this repository has recorded seven times, and the reason
  //  `scripts/wiring_sweep.py` is a hard suite gate. Keeping them "for later" is exactly how that
  //  count reached seven. They are recoverable from git if the navigation returns in another form.

  /*
   * The isometric pose: looking DOWN on the stack at `ELEVATION_DEG`, not edge-on.
   *  The default camera is the reason the stack read as a column even after the discs were wide.
   * react-force-graph opens on the +z axis at zero elevation, and from there a horizontal disc is
   * seen edge-on: it projects to a LINE regardless of its radius. Eight lines stacked vertically is
   * a column, which is what was on screen — the geometry was already fixed and the viewpoint was
   * still hiding it. Tilting to `ELEVATION_DEG` is what turns each disc back into an ellipse.
   *  That angle is 8°, NOT THE 38° this note claimed until 2026-08-25. `spine.ts` argues the
   * elevation DOWN, not up: at the non-overlap bound `aspect = 8·sin(elev)`, so every extra degree
   * of pitch is paid for in height and a 35° view of eight separated circular layers is a 4.59:1
   * needle — the shape this layout has twice been rebuilt to escape. Read the constant, not this
   * sentence.
   * Distance is DERIVED from the content, not typed in: the stack spans `(presentLayers−1)·LAYER_GAP`
   * vertically and `2·contentR` across — both re-derived per view rather than taken from the
   * constants, see the 2026-08-17 note below — and the camera is pulled back far enough to fit the
   * larger of the two through a ~50° vertical field of view, with the margin set at the foot of
   * this function.

*/
  const isoPose = () => {
    //   The framed span is the label extent, not the node extent. Layer captions sit at
    //  1.10x the disc radius on -X, so framing on the nodes alone clips the very labels that were
    //  added to make the layers readable. Measured after tightening: 0 of 6,072 nodes and all 18
    //  sprites inside the frustum.

    //   Historical, and the constant it names is gone. This paragraph used to attribute the
    //  framing to a `0.86` factor applied to a `1.15` span. Neither survives: the margin is now the
    //  `1.18` at the foot of this function and it MULTIPLIES the span rather than shrinking it. The
    //  measured finding behind the old number is what still governs, and it is the reason the margin
    //  is kept small — a looser factor left the content using only ~50% of the viewport height
    //  (NDC y span 0.99 of 2.0), which reads as a small graph floating in a large empty canvas.
    //   Frame the projected extent, not the world extent. Earlier versions framed on
    //  `max(stackHeight, 2R)` with a fudge factor, which under-counts badly at low elevation: the
    //  stack contributes `H*cos(elev)` of screen height and EACH disc adds `2R*sin(elev)` on top of
    //  it. Measured with the old formula at this geometry, ~1,900 of 6,072 nodes fell outside the
    //  frustum. Computing what the camera will actually see removes the guess.
    //   The envelope is the bypass arcs, not the discs. Association edges landing on
    //  Outcome are routed to a control point at up to 1.85·PLANE_RADIUS (`BYPASS_R0 + BYPASS_R1` in
    //  batchedScene.ts), and a quadratic Bezier reaches half way to its control point at the apex —
    //  so the drawn geometry extends to ~1.43·PLANE_RADIUS even though no NODE ever does. Framing on
    //  the node extent would put the widest sweeps, which are 75.1% of the graph, off-screen.
    //   CONDITIONAL, because a view with no bypass arcs has no arc envelope. Framing the
    //  mechanistic view (which is 99.7% interior by construction) for a sweep it does not contain
    //  left the graph occupying the middle third of the canvas with empty margin all round — the
    //  same "small graph floating in a large canvas" the tight framing margin above exists to avoid.
    const el = (ELEVATION_DEG * Math.PI) / 180;

    //   Frame the content, not the constants.

    //  This used `LAYER_ORDER.length` and the full `PLANE_RADIUS` unconditionally — i.e. it always
    //  framed for eight layers at maximum width, whatever was actually on screen. Correct for the
    //  Overview and wrong for every bounded view, which is now most of them: Entity Focus and Causal
    //  Path both render a few hundred nodes whose layers sit at the `layerScale` floor of 0.34, so
    //  the camera stood ~3x too far back and a 139-node answer rendered as a thread in the middle of
    //  an empty canvas. Operator-visible as "nothing on graph".

    //  Both terms come from the same numbers the LAYOUT uses — the populated layer count and the
    //  per-layer disc scale — so the frame cannot drift from the thing it frames.
    const contentR = framingEnvelope.radius;
    const screenH = 2 * framingEnvelope.halfHeight * Math.cos(el)
                  + 2 * contentR * Math.sin(el);
    const screenW = 2 * contentR;
    //  1.35: measured, and it is a HEADROOM setting rather than a clipping one — the distinction
    //  matters because the two have different floors and only one of them is visible in a test.

    //  The CLIPPING floor is hard: at 1.06 the top layer's band reached NDC 1.070 and 519 nodes were
    //  lost, because perspective spreads the near side of a low-elevation stack further than the
    //  orthographic estimate above predicts and the margin has to absorb what the formula cannot
    //  see. 1.18 cleared that floor and stayed there for a month.

    //  It was raised on an operator report that the view "opens zoomed in", which `verify_zoom.mjs`
    //  then reproduced as a number rather than an impression. Both arms measured on the settled
    //  mechanistic view, 9,263 drawn nodes, at 1600x1000 and 1440x900:

    //      margin 1.18   fill_y 86.2-86.6%   top band NDC 0.964-0.968   clipped 0/9,263
    //      margin 1.35   fill_y 73.4-74.7%   top band NDC 0.801-0.819   clipped 0/9,263

    //  Nothing was lost at 1.18 and nothing sat between the stack and the edge of the frame, which
    //  is exactly what "zoomed in" describes. So a clipping test cannot defend this constant —

    //  lower it without re-running that probe.


    //  camera there sat at the library default (0, 0, cbrt(n)·170 = 3,570), 3.2x closer than this
    //  pose, because every renderer remount skipped the opening pose. `verify_zoom.mjs` needs a
    //  DEV-only handle, so it could only measure a dev build that had not remounted. Fixed at the pose
    //  latch; `verify_hidden_load.mjs` measures it on a production build.

    //   `fill_x` is 36-38% and that is NOT a second knob to turn. The span is framed against the
    //  VERTICAL field of view, so on any landscape canvas the width is slack by construction; the
    //  empty side margin is the layer stack being tall, not the camera being far.
    const nearDepth = framingEnvelope.halfHeight * Math.sin(el) + contentR * Math.cos(el);
    const dist = fitPerspectiveDistance({ width: screenW, height: screenH }, { width, height }, 50, 1.35, nearDepth);
    return { x: 0, y: dist * Math.sin(el), z: dist * Math.cos(el) };
  };

  /*
* Re-frame whatever is currently rendered. Returns to the ISOMETRIC pose rather than to the
   *  library's edge-on default, so "reset" recovers the view the graph is designed to be read in
   *  instead of the one that flattens it. Also clears any pan offset.
*/
  /*
   * ── 2D / 3d view modes ─────────────────────────────────────────────────────────────────────
   * Three poses over one scene. Nothing about the LAYOUT changes between them — the simulation,
   * the trap and the sector corral are identical in all three — so a screenshot taken in any mode
   * describes the same graph. Only the camera and its focal length move.
   *  "ORTHOGRAPHIC" is approximated with a telephoto camera, and the distinction is worth
   * STATING. react-force-graph owns its `PerspectiveCamera`; swapping the projection would mean
   * reaching past the library into the renderer it manages, and every zoom/orbit control is bound
   * to that camera. A long focal length (FOV 9 deg at ~11x the stack height) makes the residual
   * convergence sub-pixel across the frame — the layers read as parallel shelves — but it is a
   * very-long-lens approximation, not a true parallel projection. Do not describe a Blueprint
   * screenshot as orthographic in a paper.
   *  The top pose is offset by one unit on x on purpose. Looking straight down (0, H, 0) at the
   * origin makes the view direction parallel to the camera's up vector, which is degenerate: the
   * orientation is undefined and three.js resolves it arbitrarily, so the disc can arrive spun to
   * a random roll. One unit against a ~34,000-unit distance is invisible and removes the
   * singularity.

*/
  const flatFrameDistance = (mode: "blueprint" | "top") => {
    const { radius, halfHeight } = framingEnvelope;
    const span = mode === "blueprint"
      ? { width: radius * 2, height: halfHeight * 2 }
      : { width: radius * 2, height: radius * 2 };
    const nearDepth = mode === "blueprint" ? radius : halfHeight;
    return fitPerspectiveDistance(span, { width, height }, mode === "blueprint" ? 9 : 28, 1.35, nearDepth);
  };

  const frameAtlas = (duration = 700) => {
    const fg = fgRef.current, cam = fg?.camera?.();
    if (!fg || !cam) return;
    const pose = fitAtlasCamera(atlasLayout.bounds,width,height,atlasInsets);
    cam.fov = 30; cam.up.set(0,0,-1); cam.updateProjectionMatrix();
    moveCamera(pose.position,pose.target,duration);
  };

  const applyViewMode = (mode: ViewMode) => {
    const fg = fgRef.current;
    setViewMode(mode);
    if (!fg) return;
    const cam: any = fg.camera?.();
    const ctrls: any = fg.controls?.();
    if (mode !== "atlas") cam?.up?.set(0,1,0);
    const setFov = (f: number) => {
      if (!cam) return;
      cam.fov = f;
      cam.updateProjectionMatrix?.();
    };
    if (mode === "3d") {
      setFov(50);                                   //  the library default; restores free orbit feel
      if (ctrls?.target?.set) { ctrls.target.set(0, 0, 0); ctrls.update?.(); }
      moveCamera(isoPose(), { x: 0, y: 0, z: 0 }, 900);
      return;
    }
    if (mode === "blueprint") {
      //  Frame the current layers and their horizontal extent in the actual CSS aspect ratio.
      setFov(9);
      if (ctrls?.target?.set) { ctrls.target.set(0, 0, 0); ctrls.update?.(); }
      moveCamera({ x: flatFrameDistance("blueprint"), y: 0, z: 0 }, { x: 0, y: 0, z: 0 }, 900);
      return;
    }
    if (mode === "atlas") { frameAtlas(); return; }
    //  top: straight down the stack axis, to read the radial sectors as a pie.
    setFov(28);
    if (ctrls?.target?.set) { ctrls.target.set(0, 0, 0); ctrls.update?.(); }
    moveCamera({ x: 1, y: flatFrameDistance("top"), z: 0 }, { x: 0, y: 0, z: 0 }, 900);
  };

  const resetView = () => {
    const fg = fgRef.current;
    if (!fg) return;
    onResetFocus?.();
    flySilentClear.current = true;
    setAtlasFly(null);
    setAtlasSelectedId(null);
    const c: any = fg.controls?.();
    if (c?.target?.set) { c.target.set(0, 0, 0); c.update?.(); }
    //  Reset is "show me everything from the reading angle", which is the 3D pose by definition —
    //  leaving the mode chip on Blueprint while the camera flew back to iso would have the control
    //  lying about the view.
    applyViewMode(viewMode === "atlas" ? "atlas" : "3d");
  };

  //  Set the opening pose once per renderer, as soon as it exists. Deliberately not gated on
  //  `settled`: the camera should be right while the layout is still settling, so the user watches
  //  the stack resolve from the angle they will read it at rather than being spun into place after.

  //   Per renderer, not per component. This latched a boolean on FullGraph, but the
  //  camera belongs to `<ForceGraph3D key={`fg-${glEpoch}`}>`, which the watchdog's rebuild, a WebGL
  //  context restore and the manual "Rebuild the view" all REMOUNT. Every remounted renderer therefore
  //  kept the library's default camera — edge-on at (0, 0, cbrt(n)·170), 3,570 for the 9,263-node
  //  overview against the iso pose's 11,345 — and 3d-force-graph re-aims only that default. That is

  const posedEpoch = useRef<number | null>(null);
  useEffect(() => {
    if (posedEpoch.current === glEpoch) return;
    const fg = fgRef.current;
    if (!fg?.cameraPosition) return;
    posedEpoch.current = glEpoch;
    if (viewMode === "atlas") frameAtlas(0);
    else if (viewMode !== "3d") applyViewMode(viewMode);
    else moveCamera(isoPose(), { x: 0, y: 0, z: 0 }, 0);
  });

  /*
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
    //  Keep the selected projection and its matching FOV when the dataset's extent changes.
    applyViewMode(viewMode);
  }, [filters.tier]);

  const lastViewport = useRef({ width, height });
  useEffect(() => {
    if (lastViewport.current.width === width && lastViewport.current.height === height) return;
    lastViewport.current = { width, height };
    //  Atlas and focused/highlighted views have their own viewport-aware framing effects.
    if (viewMode !== "atlas" && !focusId && !highlightIds?.size) applyViewMode(viewMode);
  }, [width, height]);

  //  General layout framing precedes entity focus so a scope change cannot overwrite the search camera.
  useEffect(() => {
    if (viewMode === "atlas") frameAtlas();
  }, [viewMode, atlasLayer, atlasLayout, glEpoch, atlasInsets]);

  //  SEARCH FOCUS. Fly the camera to the node once the simulation has placed it. Guarded on
  //  `settled` because before that the coordinates are still moving and the camera would chase a
  //  node that is not where it will end up.
  useEffect(() => {
    if (cameraFramingOwner(focusId, highlightIds?.size ?? 0) !== "point" || !focusId
      || !fgRef.current || (viewMode !== "atlas" && !settled)) return;
    //  Wait until this commit's batched geometry has received the new data/layout.
    const frame = requestAnimationFrame(() => {
      const fg = fgRef.current, cam = fg?.camera?.(), scene = batchRef.current, geometry = scene?.focusGeometry(focusId);
      if (!fg || !cam || !scene || !geometry) return;
      const distance = focusDistance({ radius: geometry.radius, viewport: { width, height },
        verticalFovDegrees: cam.fov, contextDistance: viewMode === "atlas" ? 2100 : 220,
        contextFovDegrees: viewMode === "atlas" ? 30 : 50, maxDiameterFraction: 0.12 });
      const target = geometry.position;
      let pose;
      if (viewMode === "atlas") {
        pose = { position: { x: target.x, y: target.y + distance, z: target.z + .01 }, target };
      } else {
        const position = viewMode === "blueprint" ? { x: 1, y: 0, z: 0 }
          : viewMode === "top" ? { x: .0001, y: 1, z: 0 } : fg.cameraPosition();
        const oldTarget = viewMode === "3d" ? fg.controls?.()?.target ?? { x: 0, y: 0, z: 0 }
          : { x: 0, y: 0, z: 0 };
        pose = pointFocusPose(target, position, oldTarget, distance);
      }
      const direction = { x: pose.position.x - target.x, y: pose.position.y - target.y, z: pose.position.z - target.z };
      const contextDistance = sceneFocusDistance({ target, direction,
        minimumDistance: Math.hypot(direction.x, direction.y, direction.z), spheres: scene.framingSpheres(),
        viewport: { width, height }, verticalFovDegrees: cam.fov, maxDiameterFraction: 0.12 });
      const framed = pointFocusPose(target, pose.position, target, contextDistance);
      moveCamera(framed.position, framed.target, 900);
    });
    return () => cancelAnimationFrame(frame);
  }, [focusId, highlightIds, settled, data, viewMode, atlasLayout, atlasInsets, width, height]);

  useEffect(() => {
    const byClass = new Map<string, number>();
    for (const n of data.nodes) byClass.set(n.cls, (byClass.get(n.cls) ?? 0) + 1);
    //  edge-type counts on the FILTERED set, for the sidebar's edge-type list. `edge_type` is 100%
    //  populated and partitions the graph exhaustively (LIMITATIONS 3.4c), so this list can never
    //  show an empty facet.
    const byEdgeType = new Map<string, number>();
    for (const l of data.links) byEdgeType.set(l.edge_type, (byEdgeType.get(l.edge_type) ?? 0) + 1);
    onStats({
      nodes: data.nodes.length, links: data.links.length,
      mechanistic: data.links.filter((l) => l.tier === "mechanistic").length,
      nodeList: data.nodes, linkList: data.links,
      byClass, byEdgeType,
    });
  }, [data]);

  //  `glState` / `glEpoch` are declared above the force-configuration effect — see the note there.

  //  ── BATCHED SCENE ────────────────────────────────────────────────────────────────────────────
  //  Lazy: `useRef(new BatchedGraph())` would construct a throwaway instance on EVERY render (the
  //  argument is evaluated each time even though only the first is kept), and StrictMode renders
  //  twice.
  const batchRef = useRef<BatchedGraph | null>(null);
  if (!batchRef.current) batchRef.current = new BatchedGraph();
  const batch = batchRef as React.MutableRefObject<BatchedGraph>;

  //  Attach once the library has built its scene. `refresh()` is not needed — the library renders
  //  every frame regardless of what is in the scene.

  //   `glEpoch` is in these deps because "rebuild the view" did nothing without it.
  //  The epoch keys `<ForceGraph3D>`, so bumping it remounts the LIBRARY and hands us a brand-new
  //  `THREE.Scene`. But `batchRef` is a ref on THIS component, which does not remount, so the batch
  //  kept every mesh parented to the scene that was just thrown away: the new scene came up empty
  //  and the canvas stayed blank no matter how many times the user pressed the button. Operator-
  //  reported as "Rebuild doesn't solve it unless I do cmd+shift+r" — a full page load rebuilt this
  //  component and therefore the batch, which is precisely the difference.

  //  Re-running both effects on the epoch re-parents the group (`attach` is a no-op when the scene
  //  is unchanged, so healthy renders pay nothing) and re-runs `setData`, which IS the construction
  //  path the recovery copy promises.
  useEffect(() => {
    const s = fgRef.current?.scene?.();
    if (s) batch.current.attach(s);
  }, [data, width, height, glEpoch]);

  useEffect(() => {
    const s = fgRef.current?.scene?.();
    if (s) batch.current.attach(s);
    //  The per-class disc radius is HANDED to the renderer, not re-derived there. `layerScale` is
    //  the layout's own target, and the containment map has to bound against the same number the
    //  trap aims at or the two would drift into disagreeing about how big a layer is.
    const layerR = new Map<string, number>();
    for (const [cls, sc] of layerScale.scale) layerR.set(cls, sc * PLANE_RADIUS);
    batch.current.setDisplayPositions(viewMode === "atlas" ? atlasLayout.positions : null);
    batch.current.setConnectionSelection(viewMode === "atlas" && atlasConnections === "selection" ? atlasSelection : null);
    batch.current.setData(data.nodes as any, data.links as any, dark, layerR);
    if (viewMode === "atlas") setSettled(true);
    //  The simulation restarts on new data, so ticks will drive `update()` from here.
  }, [data, layerScale, glEpoch, atlasLayout, viewMode]);

  useEffect(() => {
    batch.current.setConnectionSelection(viewMode === "atlas" && atlasConnections === "selection" ? atlasSelection : null);
  }, [viewMode, atlasConnections, atlasSelection, data, glEpoch]);

  useEffect(() => { batch.current.setTheme(dark); }, [dark]);

  /*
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
    //  An explicit highlight (path, answer, focus) wins; otherwise an Atlas fly-to dims everything
    //  outside the chosen group. Never an empty set (see `setHighlight`).
    batch.current.setHighlight(highlightIds ?? (atlasFlyIds?.size ? atlasFlyIds : null));
  }, [highlightIds, atlasFlyIds, data]);

  //  A target that filters removed is cleared rather than left selected with nothing behind it.
  useEffect(() => { if (atlasFly && !atlasFlyGroup && viewMode === "atlas") setAtlasFly(null); }, [atlasFly, atlasFlyGroup, viewMode]);

  //  Atlas fly-to: glide to the chosen group, or back to the whole landscape when the visitor clears
  //  it. Keyed on the TARGET only, so a resize or filter change that rebuilds the layout does not
  //  re-fly over a camera the visitor has since moved.
  const flyPrev = useRef<string | null>(null);
  useEffect(() => {
    const previous = flyPrev.current; flyPrev.current = atlasFly;
    if (viewMode !== "atlas") return;
    const fg = fgRef.current, cam = fg?.camera?.();
    if (!fg || !cam) return;
    if (!atlasFly) {
      if (previous && !flySilentClear.current) frameAtlas();
      flySilentClear.current = false;
      return;
    }
    const group = [atlasLayout.core, ...atlasLayout.classes, ...atlasLayout.sectors].find(g => g?.key === atlasFly);
    if (!group) return;
    const pose = fitAtlasCamera(atlasGroupBounds(group), width, height, atlasInsets);
    cam.fov = 30; cam.up.set(0,0,-1); cam.updateProjectionMatrix();
    moveCamera(pose.position, pose.target, 900);
  }, [atlasFly]);

  useEffect(() => {
    if (!highlightIds || !highlightIds.size || !settled) return;
    const fg = fgRef.current, cam = fg?.camera?.();
    if (!fg?.cameraPosition || !cam) return;
    const c = batch.current.highlightCentroid();
    if (!c) return;
    const dist = highlightDistance(c.radius, { width, height }, cam.fov, viewMode === "atlas");
    const target = { x: c.x, y: c.y, z: c.z };
    if (viewMode === "atlas") {
      moveCamera({ x: c.x, y: c.y + dist, z: c.z + .01 }, target, 900);
      onHighlightFramed?.(highlightIds.size);
      return;
    }
    //  Honor the selected axis-aligned projection, or retain the visitor's free 3D orbit.
    const position = viewMode === "blueprint" ? { x: 1, y: 0, z: 0 }
      : viewMode === "top" ? { x: .0001, y: 1, z: 0 } : fg.cameraPosition();
    const oldTarget = viewMode === "3d" ? fg.controls?.()?.target ?? { x: 0, y: 0, z: 0 }
      : { x: 0, y: 0, z: 0 };
    const pose = pointFocusPose(target, position, oldTarget, dist);
    moveCamera(pose.position, pose.target, 1100);
    onHighlightFramed?.(highlightIds.size);
  }, [highlightIds, settled, viewMode, atlasLayout, atlasInsets, width, height]);
  useEffect(() => { batch.current.setFocus(focusId ?? null); }, [focusId, data]);
  useEffect(() => () => batch.current.dispose(), []);

  /*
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
  /*
   * ── the layer axis is orientation-aware ────────────────────────────────────────────────────
   *  Operator-reported: rotate the stack horizontal and all eight labels pile up.
   * The labels are placed at each plane's PROJECTED position, and the planes are points on the
   * Y axis. Turn the camera 90 degrees and those eight points project to eight nearly-identical
   * screen-Y values — so eight rows stack on one another and the band becomes an unreadable
   * smear. The bug is not the projection; it is that the label layout assumed one camera.
   * So the axis picks its own orientation from the projection it just computed: whichever screen
   * axis the layers are actually spread along is the axis the labels run along. A stack tumbled
   * to horizontal gets a horizontal legend, in causal order, with no code deciding in advance
   * which way "up" is.
   * Declutter is separate from orientation and both are needed. Even along the better axis two
   * layers can project close together at a shallow angle, so a single sweep pushes each label to
   * at least MIN_GAP from its predecessor. Without it, choosing the right axis merely makes the
   * collision rarer instead of impossible.

*/
  const [layerAxis, setLayerAxis] =
    useState<{ cls: string; x: number; y: number; horizontal: boolean }[]>([]);
  /*
* Projected lobe captions for the atlas — same technique as the layer axis: a DOM label pinned
   *  to a projected world point stays crisp at every zoom and costs no draw call.
*/
  const [lobeLabels, setLobeLabels] =
    useState<{ key:string; cls:string; name: string; n: number; x: number; y: number; isClass:boolean }[]>([]);
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      raf = requestAnimationFrame(tick);
      const fg = fgRef.current;
      const cam = fg?.camera?.();
      if (!cam) return;
      if (viewMode === "atlas") {
        const groups = atlasLayer === "all" ? [...(atlasLayout.core ? [atlasLayout.core] : []), ...atlasLayout.classes] : atlasLayout.sectors;
        setLayerAxis(previous => retainProjectedLabels(previous, []));
        const nextLabels = declutterAtlasLabels(groups.flatMap(c => {
          const v = new THREE.Vector3(c.x,0,c.labelZ).project(cam);
          const x = (v.x*.5+.5)*width, y = (-v.y*.5+.5)*height;
          return v.z < -1 || v.z > 1 || x < 20 || x > width-20 || y < 70 || y > height-65 ? [] :
            [{key:c.key,cls:c.cls,name:c.name,n:c.count,x,y,isClass:atlasLayer === "all" && c.key !== "core"}];
        }));
        setLobeLabels(previous => retainProjectedLabels(previous, nextLabels));
        return;
      }
      setLobeLabels(previous => retainProjectedLabels(previous, []));
      const present = new Map<string, number>();
      for (const n of data.nodes) if (!present.has(n.cls)) present.set(n.cls, n.fy);
      const raw: { cls: string; x: number; y: number }[] = [];
      for (const cls of LAYER_ORDER) {
        const fy = present.get(cls);
        if (fy === undefined) continue;
        //  Project the layer's CENTRE (its axis point) rather than any member node: a member is a
        //  sample of a cloud and would make the label jitter as that node moves.
        const v = new THREE.Vector3(0, fy, 0).project(cam);
        if (v.z < -1 || v.z > 1) continue;
        raw.push({ cls, x: (v.x * 0.5 + 0.5) * width, y: (-v.y * 0.5 + 0.5) * height });
      }
      if (!raw.length) { setLayerAxis(previous => retainProjectedLabels(previous, [])); return; }

      //  Which screen axis are the layers actually spread along? That is the axis to label along.
      const xs = raw.map((r) => r.x), ys = raw.map((r) => r.y);
      const spanX = Math.max(...xs) - Math.min(...xs);
      const spanY = Math.max(...ys) - Math.min(...ys);
      const horizontal = spanX > spanY;

      //  One declutter sweep along the chosen axis. MIN_GAP differs by orientation because a row
      //  is short and wide: stacked vertically it needs ~20px, laid horizontally it needs the
      //  width of a label.
      //   The declutter is bounded and runs both ways. The first version was a single forward
      //  sweep — `x = max(x, prev + GAP)` — which can only ever push a label RIGHT. When the layers
      //  bunch (exactly the case declutter exists for) each shove compounds, so the whole strip
      //  drifted rightward and the last labels walked off the canvas. Operator-reported.

      //  Three passes fix it: push apart from the left, then pull back from the right bound, then
      //  re-push from the left bound. That is the standard 1-D label-separation loop; it keeps
      //  every label inside the canvas and as near its true projected position as the spacing
      //  allows, instead of biasing the whole set one direction.
      const MIN_GAP = horizontal ? 118 : 20;
      const HALF = horizontal ? 62 : 0;          //  labels are centred when horizontal
      const lo = horizontal ? HALF + 8 : 10;
      const hi = (horizontal ? width : height) - (horizontal ? HALF + 8 : 10);
      const key = horizontal ? "x" : "y";
      const sorted = [...raw].sort((a, b) => (a as any)[key] - (b as any)[key]);

      for (let i = 0; i < sorted.length; i++) {                       // spread from the left
        const prev = i ? (sorted[i - 1] as any)[key] : -Infinity;
        (sorted[i] as any)[key] = Math.max((sorted[i] as any)[key], prev + MIN_GAP, lo);
      }
      for (let i = sorted.length - 1; i >= 0; i--) {                  // pull back inside the right
        const next = i < sorted.length - 1 ? (sorted[i + 1] as any)[key] : Infinity;
        (sorted[i] as any)[key] = Math.min((sorted[i] as any)[key], next - MIN_GAP, hi);
      }
      for (let i = 0; i < sorted.length; i++) {                       // final left-bound guard
        const prev = i ? (sorted[i - 1] as any)[key] : -Infinity;
        (sorted[i] as any)[key] = Math.max((sorted[i] as any)[key], prev + MIN_GAP, lo);
      }
      const nextAxis = raw.map((r) => ({ ...r, horizontal }));
      setLayerAxis(previous => retainProjectedLabels(previous, nextAxis));


    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [data, height, width, viewMode, atlasLayer, atlasLayout]);

  //  ── PICKING ──────────────────────────────────────────────────────────────────────────────────
  //   A drag is not a click. The library's OrbitControls own pointer-drag for camera rotation, so
  //  picking on every pointerup would fire an evidence request every time the user turns the graph.
  //  The press position is recorded and the pick only runs if the pointer barely moved.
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
    if (Math.hypot(x - p.x, y - p.y) > 4) return;      //  it was a drag
    const hitPick = pickAt(x, y);
    //  A click on empty Atlas canvas ends the selection, and with it the connections it drew.
    if (!hitPick) { if (viewMode === "atlas") setAtlasSelectedId(null); return; }
    if (hitPick.type === "node") {
      setAtlasSelectedId(hitPick.node.id);
      onPickNode(hitPick.node as unknown as FullRenderNode);
    } else {
      //  Same shape the library's onLinkClick produced, so EvidenceDrawer is untouched.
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

  //  Hover readout, throttled — the pick is cheap but it is not free, and a pointermove fires far
  //  more often than a human can read a tooltip.
  const onMove = (e: React.PointerEvent) => {
    if (press.current) return;                          //  mid-drag: do not fight the camera
    const now = Date.now();
    if (now - lastHover.current < 60) return;
    lastHover.current = now;
    const { x, y } = localXY(e);
    const hitPick = pickAt(x, y);
    //   Links hover now, and until 2026-08-21 they did not.
    //  The evidence drawer — the PMID, the verbatim sentence, the provenance verdict — is the whole
    //  claim this project makes, and the only way to reach it was to click a one-pixel line in a
    //  3D scene with nothing indicating that lines were clickable. The most important interaction
    //  in the application was its least discoverable one.

    //  A hover readout is the cheapest possible fix: it costs no request (everything shown is
    //  already on the link object the renderer holds), it teaches that edges are objects, and it
    //  ends with the sentence that tells you what clicking does.
    if (!hitPick) { setHover(null); return; }
    setHover(hitPick.type === "node"
      ? { kind: "node", ...(hitPick.node as any) }
      : { kind: "link", ...(hitPick.link as any) });
  };

  /*
   * ── webgl context loss: detect, permit recovery, and say so ────────────────────────────────
   *  The browser will never restore a lost context unless someone calls preventDefault.
   * That is the WebGL spec, not a heuristic: the default action of `webglcontextlost` is to make
   * the loss permanent, and a listener that calls `event.preventDefault()` is what opts into a
   * subsequent `webglcontextrestored`. This component had NO listener at all, so every lost
   * context was permanently lost.
   * What that looked like, and why it read as a different bug. The React tree is unaffected: the
   * header chips still say "9,263 nodes", the sidebar still works, every panel still opens. Only
   * the canvas is dead, and a dead canvas holds its last composited frame or goes black. So the
   * user sees a complete, responsive application whose graph "did not show", with no error
   * report ("sometimes I have to do it multiple times").
   * Why it is intermittent and why we could not reproduce it headless. Contexts are lost by the
   * GPU process, not by this code: macOS integrated/discrete switching, driver resets, memory
   * pressure, and eviction when a process exceeds its context cap all do it. Under headless
   * swiftshader none of those occur — 20 reloads at 400 ms produced no loss — so the absence of a
   * local repro is evidence about the harness, not about the browser.
   * Restoration is a rebuild, not a resume. Every GPU-side object (textures, buffers, programs)
   * is invalid after a loss, and `lib/batchedScene.ts` owns all of ours. Rather than attempt a
   * partial re-upload, bump a key that remounts the renderer subtree and lets the normal
   * construction path run again — the same path that works on first load.

*/
  useEffect(() => {
    //  The canvas is created by the library, so poll briefly for it rather than assuming it exists
    //  on our first effect pass.
    let canvas: HTMLCanvasElement | null = null;
    let tries = 0;
    const onLost = (e: Event) => {
      e.preventDefault();                 //  ← without this there is no restore, ever
      setGlState("lost");
    };
    const onRestored = () => {
      setGlState("restored");
      setGlEpoch((n) => n + 1);           //  force a clean rebuild of all GPU-side objects
    };
    const attach = () => {
      const c = fgRef.current?.renderer?.()?.domElement as HTMLCanvasElement | undefined;
      if (!c) {
        if (++tries < 40) { timer = window.setTimeout(attach, 250); }
        return;
      }
      canvas = c;
      c.addEventListener("webglcontextlost", onLost as EventListener, false);
      c.addEventListener("webglcontextrestored", onRestored as EventListener, false);
    };
    let timer = window.setTimeout(attach, 0);
    return () => {
      window.clearTimeout(timer);
      canvas?.removeEventListener("webglcontextlost", onLost as EventListener);
      canvas?.removeEventListener("webglcontextrestored", onRestored as EventListener);
    };
  }, [glEpoch]);

  /*
   * ── RENDER WATCHDOG ────────────────────────────────────────────────────────────────────────
   * A blank canvas has several causes and the user cannot tell them apart: data still loading, a
   * filter that legitimately selects nothing, a lost context, or a renderer that never started.
   * The first two already have their own states. This covers the last: data is present, the
   * canvas exists, and yet no frame has been produced.
   *  It reports, it does not repair. Silently remounting on a timer would turn a diagnosable
   * fault into an intermittent one and would hide exactly the signal we need. The user gets a
   * statement of what is wrong and one button; the console gets the detail.

*/
  /*
   *  `frame === 0` was the wrong question, and it let the worst case through silently.
   * Measured on the live deployment 2026-08-25, in a tab that stayed blank for fifteen minutes:
   * `isContextLost()` was **false**, `requestAnimationFrame` was running at 121 frames per two
   * seconds, the bundle and the 2.18 MB graph payload had both loaded, the sidebar counted its
   * 9,263 drawn nodes, and hovering the empty canvas still named an edge. Every one of those says
   * the renderer was painting. So `painted` was TRUE, this watchdog returned quietly, and the user
   * got a blank canvas with no error, no overlay and no way back except a reload — which is
   * precisely the outcome the block above exists to prevent.
   * The thing that had actually failed was the force engine: `onEngineTick` is what calls
   * `batch.update()`, and `batch.update()` is what writes the instance buffers. No ticks means
   * empty buffers, so the renderer faithfully paints nothing, frame after frame. It is also why
   * the "settling layout" chip never cleared — `checkSettled` only runs from inside a tick — so the
   * two halves of the report ("nothing draws" and "it still says settling") are ONE fault, not two.
   *  So the predicate is ticks, not frames. With `warmupTicks={0}` and a live animation loop,
   * twelve seconds is roughly 720 frames; zero simulation ticks across 720 frames is not slowness,
   * it is an engine that never started. Frames and ticks are independent signals and the fault
   * lives exactly in the gap between them, which is why only checking one of them missed it.
   *  This reports, it does not auto-repair — the same rule as the paragraph above, for the same
   * reason. The first-cause is still unproven: the fault reproduced ONCE and then survived five
   * further load shapes (direct, Access-redirect, DPR 1, DPR 2, backgrounded tab) without
   * recurring. Remounting on a timer would erase the one signal that would let the next occurrence
   * be diagnosed, and would convert a visible fault into an invisible flake.
   *  2026-09-10: "backgrounded tab" in that list could not have backgrounded anything — headless
   * pages always report `visible` (STATUS.md 2026-08-25). Simulating what a hidden tab really does
   * (requestAnimationFrame paused, timers still firing) reproduced the no-tick STATE as a false
   * positive on a healthy engine, and a reheat landing before the library's first digest reproduced it
   * as a dead render loop. Both are handled below; `verify_hidden_load.mjs` guards them.

*/
  const [stalled, setStalled] = useState<StallKind>(null);
  const engineTicks = useRef(0);

  /*
   * ── automatic recovery, as an escalation ladder ────────────────────────────────────────────
   *  The fault is deterministic on the first load after a cloudflare access sign-in, and telling
   * the user about it was not enough. Operator, 2026-08-25: *"first time it always doesn't load"*
   * and *"Rebuild doesn't solve the problem unless I do cmd+shift+r."* A recovery button that does
   * not recover is worse than no button, because it spends the user's trust before the reload they
   * were going to need anyway.
   * The rungs are ordered by cost, and each one is here because the rung above it was Measured to
   * be insufficient:
   *   1. REBUILD — bump `glEpoch`. This is the cheap fix and it now genuinely works, because the
   *      attach effects above finally depend on the epoch; until that change it was a no-op, which
   *   2. RELOAD — `location.reload()`, once per tab session. A full page load is the remedy the
   *      operator confirmed always works, and it is what rung 1 is trying to avoid needing.
   *   3. REPORT — show the overlay and stop. Something is wrong that neither rung fixed, and
   *      silently retrying past this point would spin the tab.
   *  Why this cannot loop, which is the only thing that makes auto-recovery safe to ship:
   * rung 1 runs at most once per DATASET (`autoRebuilt`, reset on `data`, deliberately NOT on
   * `glEpoch` — resetting on the epoch would make the rebuild re-arm itself forever). Rung 2 is
   * latched in `sessionStorage`, and that latch is cleared only by an actual engine tick — i.e.
   * only by the graph genuinely working. A load that fails, reloads, and fails again therefore
   * lands on rung 3 instead of reloading a second time.
   * The 5 s window is not a guess: with `warmupTicks={0}` a live animation loop is ~300 frames by
   * then, and zero simulation ticks across 300 painted frames is not slowness. `no-frame` keeps the
   * original 12 s, because a renderer that has not started deserves the benefit of the doubt.

*/
  const autoRebuilt = useRef(false);
  useEffect(() => { autoRebuilt.current = false; }, [data]);

  useEffect(() => {
    setStalled(null);
    engineTicks.current = 0;
    if (!data.nodes.length) return;
    const frameCount = () => fgRef.current?.renderer?.()?.info?.render?.frame ?? 0;
    const visible = () => document.visibilityState !== "hidden";

    /*
     *  Frames are counted from the start of the window, and a hidden tab opens no window.
     * `renderer.info.render.frame` is a LIFETIME counter, so a frame painted before the data reached
     * the engine used to satisfy "frames > 0". A browser pauses requestAnimationFrame in a hidden or
     * engine can only tick inside a frame, so that load read as a dead engine five seconds later. The
     * ladder then rebuilt (reopening at the library's zoomed-in default camera), reloaded and
     * reported, while the engine was merely waiting for a frame. Reproduced on the production bundle
     * by pausing rAF during load: the rebuild warning after ONE painted frame, renderer key
     * fg-0 -> fg-1, camera distance 11,345 -> 3,570. `verify_hidden_load.mjs` guards it.
     * The window re-opens whenever the tab becomes visible, so every verdict is made on time the page
     * could actually render. Ticks are NOT reset on re-open: they count since this dataset, and an
     * engine that stepped before the tab was hidden has already proved it is alive.

*/
    let tTick = 0;
    let tFrame = 0;
    const disarm = () => { window.clearTimeout(tTick); window.clearTimeout(tFrame); };
    const arm = () => {
      disarm();
      if (!visible()) return;
      const frameBase = frameCount();

      /*
* One rung of the ladder for a verdict. The rung is chosen by the tested pure function, never
       *  by an if-chain here — the termination argument has to live somewhere a test can enumerate.
*/
      const escalate = (kind: StallKind, frames: number) => {
        const step = nextRecoveryStep(kind, autoRebuilt.current, readReloadLatch());
        if (step === null) return;

        if (step === "rebuild") {
          autoRebuilt.current = true;
          // eslint-disable-next-line no-console
          console.warn(`[evidence-graph] ${frames} frames painted, 0 engine ticks for ${data.nodes.length} `
                     + `nodes — rebuilding the renderer subtree (auto-recovery 1/2).`);
          setGlEpoch((n) => n + 1);
          return;
        }
        if (step === "reload") {
          writeReloadLatch();
          // eslint-disable-next-line no-console
          console.warn(`[evidence-graph] rebuild did not restart the layout engine — reloading the page `
                     + `once (auto-recovery 2/2).`);
          window.location.reload();
          return;
        }
        // eslint-disable-next-line no-console
        console.warn(`[evidence-graph] layout engine still produced 0 ticks after a rebuild AND a reload — `
                   + `reporting to the user and stopping.`);
        setStalled("no-tick");
      };

      //  Only the painting-but-not-ticking case is decidable this early; a dead renderer, or a render
      //  loop that painted a few frames and then stopped, waits for `tFrame`.
      tTick = window.setTimeout(() => {
        const frames = frameCount() - frameBase;
        escalate(classifyStall(frames, atlasRef.current.on ? 1 : engineTicks.current, visible()), frames);
      }, 5000);

      tFrame = window.setTimeout(() => {
        const frames = frameCount() - frameBase;
        const kind = classifyStall(frames, atlasRef.current.on ? 1 : engineTicks.current, visible(), "final");
        if (kind === "no-frame") {
          setStalled("no-frame");
          // eslint-disable-next-line no-console
          console.warn(`[evidence-graph] renderer produced no frame for ${data.nodes.length} nodes after `
                     + `12s — WebGL may be unavailable in this tab.`);
          return;
        }
        //   A dead render loop is only decidable here. 3d-force-graph re-registers
        //  requestAnimationFrame only after the tick, so one exception inside it ends the loop after a
        //  couple of frames — measured with a reheat that landed before the library's first digest. That
        //  never reaches the frame threshold `tTick` needs, so without this the canvas would stay blank
        //  with no verdict at all. Only the case `tTick` could NOT decide is escalated here, so no
        //  verdict is acted on twice.
        if (kind === "no-tick" && classifyStall(frames, atlasRef.current.on ? 1 : engineTicks.current, visible()) !== "no-tick") {
          escalate(kind, frames);
        }
      }, 12000);
    };
    const onVisibility = () => (visible() ? arm() : disarm());

    arm();
    document.addEventListener("visibilitychange", onVisibility);
    return () => { disarm(); document.removeEventListener("visibilitychange", onVisibility); };
  }, [data, glEpoch]);

  return (
    <div className={viewMode === "atlas" ? "atlas-view" : undefined} style={{ position: "relative" }}
         onPointerDown={onDown} onPointerUp={onUp} onPointerMove={onMove}
         onPointerLeave={() => setHover(null)}>
      {(glState === "lost" || stalled) && (
        <div style={{
          position: "absolute", inset: 0, display: "grid", placeItems: "center",
          background: "var(--bg)", zIndex: 40, textAlign: "center", padding: "var(--s5)",
        }} data-testid="gl-recovery">
          <div className="card" style={{ maxWidth: 460, padding: "var(--s5)" }}>
            <div className="lbl" style={{ color: "var(--warn)" }}>
              {glState === "lost" ? "The 3D view lost its graphics context"
                : stalled === "no-tick" ? "The 3D view never finished its layout"
                                        : "The 3D view did not start"}
            </div>
            <p style={{ marginTop: "var(--s3)", color: "var(--ink-3)" }}>
              {glState === "lost"
                ? "Your browser released the GPU context this canvas was drawing into — this "
                + "usually follows a graphics driver reset, a laptop switching GPUs, or memory "
                + "pressure from other tabs. The evidence graph itself is unaffected."
                : stalled === "no-tick"
                /*
 Reached only after the automatic rebuild AND the automatic reload have both been
                   spent, so this text must not promise either of them again. Saying what was
                   already tried is what stops the user repeating it.
*/
                ? "The graph and the canvas both loaded, but the layout engine never placed the "
                + "nodes. Rebuilding the view and reloading the page were both tried automatically "
                + "and neither started it. A reload from the browser — hold Shift and press "
                + "reload — clears it; if that fails too, this is worth reporting."
                : "The data loaded but no frame was produced. This tab may have WebGL disabled or "
                + "may have run out of GPU contexts."}
            </p>
            {/*
 The action has to MATCH the diagnosis. A remount is the right move for a lost or
                never-started context, and is precisely the move already proven insufficient for a
                dead layout engine — offering it there would repeat the failure the user reported.
*/}
            {stalled === "no-tick" ? (
              <button className="btn" style={{ marginTop: "var(--s4)" }}
                      onClick={() => window.location.reload()}>
                Reload the page
              </button>
            ) : (
              <button className="btn" style={{ marginTop: "var(--s4)" }}
                      onClick={() => { setGlState("ok"); setStalled(null); setGlEpoch((n) => n + 1); }}>
                Rebuild the view
              </button>
            )}
            <p className="dim" style={{ marginTop: "var(--s3)", fontSize: "var(--fs-xs)" }}>
              Every other panel — Ask, Breakdown, evidence — keeps working without it.
            </p>
          </div>
        </div>
      )}

      <ForceGraph3D
        /*
 Remounted on a context restore or a manual rebuild: every GPU-side object is invalid
           after a loss, so the honest recovery is to run the construction path again.
*/
        key={`fg-${glEpoch}`}
        ref={fgRef}
        graphData={data as any}
        width={width}
        height={height}
        backgroundColor={dark ? "#0a0e17" : "#e9eef6"}
        /*
           earlier change of mine. I switched this to `orbit` reasoning that a pinned up-vector
           protects the causal-layer axis (height = Microbe→Outcome). Orbit also CONSTRAINS
           asked for it back — the actual request was only a PAN affordance, which is now the
           toggle below and is independent of the control type.
           Keep trackball. The layer-axis argument was mine, not a requirement.
*/
        /*
  The library builds no render objects. It keeps the SIMULATION and the CAMERA; the
           scene contents are ours (`lib/batchedScene.ts`). Measured 2026-08-07 before this change:
           76,356 draw calls at tier=all, which is EXACTLY 8,594 nodes + 67,762 links — one call per
           object — against only 206,256 triangles. Draw-call bound, so batching is the fix and a
           cheaper sphere would not have been.
*/
        nodeVisibility={false}
        linkVisibility={false}
        nodeRelSize={2.5}
        /*
 positions move only while the simulation runs, so the buffers are rewritten on tick
*/
        onEngineTick={() => {
          //  The FIRST tick is proof the view recovered, so it is what clears the reload latch —
          //  never a timer. Tying the latch to real success is what lets a future genuine fault
          //  still earn its one reload, while a fault that survives a reload cannot spin the tab.
          if (++engineTicks.current === 1) clearReloadLatch();
          batch.current.update();
          checkSettled();
        }}
        /*
  The tick budget is a function of the graph, not a constant.
           200 was measured on the mechanistic view (6,072 nodes). d3's `alpha` decays on a fixed
           schedule — ~0.01 by tick 200 regardless of size — so a bigger graph does not get more
           settling, it gets the SAME settling spread over 2.7x more nodes that started further from
           equilibrium. Measured at tier=all: layers settling 5-10x outside `PLANE_RADIUS`, with a
           contained median and a runaway tail, which is the signature of a run cut short rather
           than of a force imbalance. Scaled by sqrt(n) and capped, so the mechanistic view keeps
           exactly its measured 200 and the full graph gets the budget it needs to converge.
*/
        cooldownTicks={viewMode === "atlas" ? 0 : 200}
        /*
 The annotation layer is built ON SETTLE, not on data change, and the ordering is the
           whole reason it works: continent captions sit at the CENTROID of their members, and
           before the simulation settles those members are still moving, so a caption written
           earlier would be pinned to a position the cluster then walks away from. The plates could
           be drawn immediately — their geometry is known from `spine.ts` alone — but building both
           here keeps one code path and one moment when the annotations are correct.
*/
        onEngineStop={() => {
          batch.current.update();
          setSettled(true);
        }}
        warmupTicks={0}
      />

      {/*
 ── VIEWPORT CONTROLS ────────────────────────────────────────────────────────────────
        *  Why buttons and not just a help line. Panning existed the whole time — it is
        * nobody discovers is, for practical purposes, absent. A trackpad user in particular has no
        * obvious "right-drag", so the DRAG MODE toggle below rebinds LEFT-drag to pan: the one
        * input every device has.
        * RESET matters for the same reason. Orbit + zoom has no natural home, so a user who
        * tumbles the camera into empty space has no way back except reloading and losing filters.
        * `zoomToFit` re-frames whatever is currently rendered, so it is a true "show me
        * everything" rather than a hardcoded camera pose that would be wrong after any filter.
*/}
      {/*
  LEFT edge, not right. The evidence drawer is `right/top/bottom` at width 486 and owns
        * the whole right side; controls placed there are covered by it and Playwright reported the
        * drawer "intercepts pointer events" — i.e. the buttons were unclickable whenever an edge
        * was selected. Left-BOTTOM is theirs alone: the node-hover readout used to share it and
        * occluded these buttons, and was moved to left-TOP on 2026-08-15. Keep this corner clear.
*/}
      {/*
  HORIZONTAL, not stacked (operator, 2026-08-18). Four controls in a column occupied a
        * tall strip up the left edge of the canvas for no gain — they are a single toolbar, not a
        * list, and a row reads as one control group. The corner assignment above is UNCHANGED and
        * is what the note is protecting: left-BOTTOM, clear of the drawer (right) and the hover
        * readout (top-left). A row is strictly narrower in the dimension that corner is scarce in.
*/}
      {/*
 Pointer events stop here, as on the Atlas toolbar: a click on these controls is not a click
        * on the canvas, and must not end an Atlas selection or reach the picker.
*/}
      <div onPointerDown={e => e.stopPropagation()} onPointerUp={e => e.stopPropagation()}
           style={{ position: "absolute", left: "var(--s3)", bottom: "var(--s3)",
                    display: "flex", flexDirection: "row", alignItems: "center", gap: 6,
                    zIndex: 5 }}>
        <button className="chip" title="Zoom in" onClick={() => dolly(0.75)}>+</button>
        <button className="chip" title="Zoom out" onClick={() => dolly(1.35)}>−</button>
        <button className="chip" aria-pressed={panMode}
                title={viewMode === "atlas" ? "Drag to pan the Atlas" : panMode ? "Drag pans — click to rotate instead"
                               : "Drag rotates — click to pan instead"}
                disabled={viewMode === "atlas"} onClick={() => setPanMode((v) => !v)}>
          {viewMode === "atlas" || panMode ? "pan" : "rotate"}
        </button>
        <button className="chip" title="Reset view — re-frame everything currently shown"
                onClick={resetView}>reset</button>

        {/*
 ── VIEW MODE ────────────────────────────────────────────────────────────────────
          * A segmented control rather than three loose chips: the three are mutually exclusive
          * poses of one camera, and a segment group is the control that says so. Placed in the
          * existing toolbar rather than a new corner — the corner budget on this canvas is spent
          * (drawer right, readout top-left, hint bottom-centre) and a fifth floating control
          * would be the thing this toolbar was consolidated to avoid.
*/}
        <span aria-hidden="true" style={{ width: 1, height: 18, background: "var(--line)",
                                          margin: "0 2px" }} />
        <div role="group" aria-label="View mode"
             style={{ display: "flex", borderRadius: 999, overflow: "hidden",
                      border: "1px solid var(--line)" }}>
          {([
            ["3d", "3D", "Free orbit, perspective camera"],
            ["blueprint", "2D", "Side profile — layers as parallel shelves, near-parallel projection"],
            ["top", "Top", "Straight down the stack — all layers superimposed"],
            ["atlas", "Atlas", "All node classes, grouped into distinct islands"],
          ] as [ViewMode, string, string][]).map(([m, lbl, tip]) => (
            <button key={m} title={tip} aria-pressed={viewMode === m}
                    onClick={() => applyViewMode(m)}
                    style={{
                      border: 0, cursor: "pointer", padding: "3px 9px",
                      fontSize: "var(--fs-xs)", fontWeight: 600, letterSpacing: ".03em",
                      background: viewMode === m ? "var(--accent)" : "transparent",
                      color: viewMode === m ? "var(--accent-ink)" : "var(--ink-3)",
                      transition: "background var(--dur) var(--ease)",
                    }}>{lbl}</button>
          ))}
        </div>


      </div>

      {/*
 The axis itself. `pointerEvents: none` throughout — it annotates the canvas and must never
        * intercept a drag meant for the camera or a click meant for an edge.
*/}
      <div style={{ position: "absolute", inset: 0, pointerEvents: "none", zIndex: 3 }}>
        {viewMode !== "atlas" && layerAxis.map(({ cls, x, y, horizontal }, i) => {
          const col = CLASS_COLOR[cls as SpineClass];
          return (
          <div key={cls} style={
            /*
             * per-layer count and a one-line role ("who is present", "what gets made"). It read
             * well stacked vertically and became noise the moment eight rows compressed toward one
             * another — and the counts already live in the sidebar, which is the surface built to
             * hold them. A legend's job is to name the colour; the sidebar's job is to size it.
*/
            horizontal
              ? { position: "absolute", left: x, top: "auto", bottom: 34,
                  transform: "translateX(-50%)", display: "flex", alignItems: "center",
                  gap: 6, whiteSpace: "nowrap" }
              : { position: "absolute", left: 0, top: y, transform: "translateY(-50%)",
                  display: "flex", alignItems: "center", gap: 6, whiteSpace: "nowrap",
                  /*
 Indent past the hover readout when this row falls inside its band, so the two
                     overlays never stack. Measured, not guessed — see readoutBox above.
*/
                  paddingLeft: "var(--s3)",
                  /*
  Fade the clashing row, do not move it. Indenting it past the readout was
                     the first attempt and it worked — it just parked the label in the middle of a
                     dense colour cloud, where it was harder to read than the overlap had been,
                     and it made the row jump sideways on every hover. Fading costs no layout, no
                     motion, and no legibility anywhere else: while the readout is up you are
                     reading the readout.
*/
                  opacity: (readoutBox && y < readoutBox.h + 26) ? 0.16 : 1,
                  transition: "opacity var(--dur) var(--ease)" }
          }>
            <span style={{ width: 7, height: 7, borderRadius: 7, flex: "0 0 7px",
                           background: col }} />
            <span style={{ fontSize: "var(--fs-xs)", letterSpacing: ".06em",
                           textTransform: "uppercase", color: "var(--ink-3)" }}>{cls}</span>
            {/*
 The causal direction, stated once at the ends rather than on every row. Kept
              * because it is what makes the strip an AXIS rather than a colour key, and it costs
              * two words. Suppressed when horizontal: the ends are already the ends.
*/}
            {!horizontal && i === 0 &&
              <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>source</span>}
            {!horizontal && i === layerAxis.length - 1 &&
              <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>outcome</span>}
          </div>
        );})}
      </div>

      {viewMode === "atlas" && <>
        <section ref={atlasToolbarRef} className="atlas-toolbar" aria-label="Atlas controls" onPointerDown={e=>e.stopPropagation()} onPointerUp={e=>e.stopPropagation()}>
          <div><div className="atlas-eyebrow">KNOWLEDGE ATLAS</div><strong>{atlasLayer === "all" ? "Every class, one landscape" : atlasLayer}</strong></div>
          <div className="atlas-actions">
            <select aria-label="Atlas class" value={atlasLayer} onChange={e=>{setAtlasLayer(e.target.value);setAtlasSelectedId(null);}}>
              <option value="all">All classes</option>
              {atlasClasses.map(c=><option key={c} value={c}>{c}</option>)}
            </select>
            <select aria-label="Atlas connections" value={atlasConnections} onChange={e=>setAtlasConnections(e.target.value as "all"|"selection")}>
              <option value="selection">Connections on selection</option><option value="all">All connections</option>
            </select>
            <select aria-label="Fly to cluster" value={atlasFly ?? ""} onChange={e=>setAtlasFly(e.target.value || null)}>
              <option value="">Fly to…</option>
              {atlasLayout.core && <option value="core">Core metabolite hubs ({atlasLayout.core.count})</option>}
              {(atlasLayer === "all" ? atlasLayout.classes : atlasLayout.sectors).map(g =>
                <option key={g.key} value={g.key}>{g.name} ({g.count.toLocaleString()})</option>)}
            </select>
            {atlasFly && <button onClick={()=>setAtlasFly(null)}>Whole atlas</button>}
            {atlasSelectedId && <button onClick={()=>setAtlasSelectedId(null)}>Clear selection</button>}
          </div>
          <p>{data.nodes.length.toLocaleString()} / {payload.nodes.length.toLocaleString()} loaded nodes · {data.links.length.toLocaleString()} matching connections · {drawnAtlasLinks.toLocaleString()} drawn</p>
        </section>
        {lobeLabels.map(l=><div key={l.key} className="atlas-label" style={{left:l.x,top:l.y}}>
          {l.key === "core" ? <button onClick={()=>setAtlasFly(atlasFly === "core" ? null : "core")} onPointerDown={e=>e.stopPropagation()} onPointerUp={e=>e.stopPropagation()}>
            <span style={{background:CLASS_COLOR.Metabolite}}/>{l.name}<small>{l.n.toLocaleString()}</small>
          </button> : l.isClass ? <button onClick={()=>{setAtlasLayer(l.cls);setAtlasSelectedId(null);}} onPointerDown={e=>e.stopPropagation()} onPointerUp={e=>e.stopPropagation()}>
            <span style={{background:CLASS_COLOR[l.cls as SpineClass] ?? CLASS_COLOR.Unknown}}/>{l.name}<small>{l.n.toLocaleString()}</small>
          </button> : <div className="atlas-sector">{l.name}<small>{l.n.toLocaleString()}</small></div>}
        </div>)}
        <div ref={atlasNoteRef} className="atlas-note" onPointerDown={e=>e.stopPropagation()} onPointerUp={e=>e.stopPropagation()}>Classes ringed in interface order around the most connected metabolites in view · grouped by declared sector · Position does not imply causality<br/>Sidebar filters apply · Dots enlarged for legibility · Select a class to explore</div>
        {!data.nodes.length && <div className="atlas-empty" onPointerDown={e=>e.stopPropagation()} onPointerUp={e=>e.stopPropagation()}>No nodes match this class and the current filters.<button onClick={()=>setAtlasLayer("all")}>Return to all classes</button></div>}
      </>}

      {!settled && (
        <div className="chip fade-in" style={{
          position: "absolute", left: "var(--s4)", top: "var(--s4)", background: "var(--panel)",
        }}><span className="spin" /> settling layout</div>
      )}

      {/*
  TOP-left, not bottom-left (moved 2026-08-15, operator-reported). The camera controls
        * above are `left/bottom`, and this card was `left/bottom` too — so hovering any node drew
        * the readout straight over +/−/rotate/reset. `pointerEvents: none` meant the buttons still
        * WORKED, which is why it survived: it was purely a visual occlusion, and the thing it hid
        * was the only way back from a tumbled camera.
        * Top-left is shared with the "settling layout" chip, so this offsets below it while that is
        * showing rather than stacking on it. The two can genuinely co-occur — the layout keeps
        * settling while the pointer is already over a node.
*/}
      {hover && (() => {
        const isNode = hover.kind === "node";
        const tint = isNode ? (CLASS_COLOR[hover.cls as SpineClass] ?? CLASS_COLOR.Unknown)
                            : NEUTRAL_REL;
        return (
        <div className="fade-in" data-surface="glass" data-testid="hover-readout"
             data-hover-kind={isNode ? "node" : "link"}
             ref={readoutRef}
             style={{
          position: "absolute", left: "var(--s4)",
          top: viewMode === "atlas" ? 128 : settled ? "var(--s4)" : "calc(var(--s4) + 34px)",
          /*
 Smaller (operator: "a little big"). The readout is a glance, not a panel — the drawer
             is where anything gets read properly. Tighter padding, a capped width so a long
             binomial cannot stretch it across the canvas, and a type scale one step down.
*/
          padding: "4px 8px", pointerEvents: "none",
          fontSize: "var(--fs-xs)", lineHeight: 1.3,
          /*
  Smaller type, wider cap. Shrinking the font AND the max width together made the box
             TALLER, not smaller — at 400px a long binomial wraps to two or three lines, so every
             pixel saved on type was spent again on wrapping. The cap is what controls line count;
             the font is what controls bulk. Measured: node 29->48px tall at a 400 cap, back to one
             line at 540.
*/
          maxWidth: "min(540px, calc(100% - var(--s4) * 2))",
          whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis",
          transition: "top var(--dur) var(--ease), background-color var(--dur) var(--ease)",
          /*
 The wash rides ON TOP of the glass surface's own translucent background: `background`
             in the glass rule sets a colour, and a background-IMAGE paints over it, so the blur,
             border radius and shadow all survive and only the hue changes.
*/
          /*
 TWO layered background images, NOT a border-image: `border-image` replaces all four
             borders, which would take out the glass surface's 1px frame on every side to draw one
             bar on the left. A background layer pinned to the left edge does exactly one edge and
             leaves the frame alone.
             Solid bar for a thing; dashed bar for a link between things — a dot versus a line.
*/
          /*
 An ENTITY gets a solid bar in its class colour; a RELATION gets NO bar at all.
             dropping it is no loss: presence-vs-absence of the bar is itself a clean binary
             channel, on top of the hue and the pill, so the distinction is still carried three
             ways without drawing anything fussy.
*/
          backgroundImage: isNode
            ? `linear-gradient(${tint}, ${tint}), `
              + `linear-gradient(0deg, ${rgba(tint, 0.17)}, ${rgba(tint, 0.17)})`
            : `linear-gradient(0deg, ${rgba(tint, 0.15)}, ${rgba(tint, 0.15)})`,
          backgroundSize: isNode ? "3px 100%, 100% 100%" : "100% 100%",
          backgroundPosition: "left top",
          backgroundRepeat: "no-repeat",
          borderColor: rgba(tint, isNode ? 0.5 : 0.34),
          paddingLeft: isNode ? "calc(8px + 3px)" : "8px",
        }}>
          {/*
  The kicker is inline, not its own row, and that is a layout requirement.
            * On its own line it added ~18px, which pushed the card's bottom edge down through the
            * first layer-axis row — measured 14px of overlap, and it visibly clipped the tops of
            * "MICROBE 4,996 who is present". The readout sits top-left precisely because that
            * corner was supposed to be clear (it was moved off bottom-left in 2026-08-15 for
            * occluding the camera controls), so growing it re-created the same class of bug one
            * corner over. Inline, both cards are now SHORTER than before this change: the entity
            * card is one line because the kicker already names the class, and the relation card
            * keeps its two.
*/}
          {(() => {
            const kicker = (
              <span style={{
                fontSize: "8.5px", letterSpacing: ".1em", textTransform: "uppercase",
                fontWeight: 650, flex: "0 0 auto", whiteSpace: "nowrap",
                color: isNode ? tint : "var(--ink-3)",
                border: `1px solid ${rgba(tint, isNode ? 0.55 : 0.4)}`,
                borderRadius: 999, padding: "0 4px", lineHeight: 1.65,
              }}>
                {isNode ? <>Entity <span style={{ opacity: .7 }}>· {hover.cls}</span></> : "Relation"}
              </span>
            );
            if (!isNode) {
              const src = (hover.source?.id ?? hover.source) as string;
              const dst = (hover.target?.id ?? hover.target) as string;
              const n = hover.support ?? 0;
              return (
                <>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 8,
                                flexWrap: "wrap" }}>
                    {kicker}
                    <span>
                      <strong>{displayName?.(src) ?? src}</strong>
                      <span style={{ color: "var(--accent)", margin: "0 5px",
                                     fontSize: "10px", letterSpacing: ".04em",
                                     textTransform: "uppercase", fontWeight: 650 }}>
                        {String(hover.edge_type ?? "").replace(/_/g, " ")}
                      </span>
                      <strong>{displayName?.(dst) ?? dst}</strong>
                    </span>
                  </div>
                  <div className="dim" style={{ fontSize: "10px", marginTop: 2 }}>
                    {/*
 Support is a count of distinct papers, not a quality score — the drawer
                      * says so, and this must not imply otherwise, so it is phrased as papers.
*/}
                    {n > 0 && <>{n.toLocaleString()} {supportUnit}{n === 1 ? "" : "s"}</>}
                    {n > 0 && hover.strength_tier && " · "}
                    {hover.strength_tier && <>support {hover.strength_tier}</>}
                    {(n > 0 || hover.strength_tier) && " · "}
                    <span style={{ color: "var(--accent)" }}>click for the source sentence</span>
                  </div>
                </>
              );
            }
            return (
              <div style={{ display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
                {kicker}
                <span>
                  {/*
 The class is NOT repeated in the body — the kicker carries it, and repeating
                    * it was what made this card two lines.
*/}
                  <strong>{displayName?.(hover.id) ?? hover.id}</strong>
                  <span className="dim"> · degree {hover.degree}</span>
                  {hover.grounding && <span className="mono dim"> · {hover.grounding}</span>}
                </span>
              </div>
            );
          })()}
        </div>
        );
      })()}
    </div>
  );
}
