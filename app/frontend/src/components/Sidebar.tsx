import { useState } from "react";
import { IS_PUBLIC } from "../lib/audience";
import { CLASS_COLOR, LAYER_ORDER } from "../lib/spine";
import type { SpineClass } from "../lib/spine";
import type { Traversal } from "../lib/api";
import type { PathResult } from "../lib/causalPath";

/*
 * The single home for every control. Persistent, narrow, scrollable, collapsible.
 * The canvas holds nothing but the graph, and the header holds nothing but identity + counts.
 * Anything that explains the product lives behind an affordance here, not permanently in the
 * frame — chrome that explains itself is debug output.

*/

/*
 * The three views, and they answer three different questions — which is why ego is a MODE and not
 * a filter on the full graph:
 *   full       "what does the whole graph look like"  — 16,509 nodes, structure only
 *   traversal  "walk me down this named chain"        — a fixed itinerary we chose
 *   ego        "start HERE and show me what it touches, then what THAT touches"
 * Only the third is driven by where the user wants to start.

*/
export type ViewMode = "full" | "traversal" | "ego";

export interface Filters {
  tier: "all" | "mechanistic" | "association";
  lane: string;
  ms: string;
  minDeg: number;
  /*
* Minimum distinct-paper corroboration on an edge. 1 = no filter. See the control's comment for
   *  why this replaced minDeg as the primary knob (measured: minDeg cuts links 16%, support 66%).
*/
  minSupport?: number;
}

function Section({ title, children, defaultOpen = true }: {
  title: string; children: React.ReactNode; defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section style={{ borderBottom: "1px solid var(--line)" }}>
      <button onClick={() => setOpen(!open)}
              style={{
                width: "100%", display: "flex", alignItems: "center", gap: "var(--s2)",
                background: "none", border: 0, cursor: "pointer",
                padding: "var(--s3) var(--s4)", color: "var(--ink-3)",
                fontSize: "var(--fs-xs)", letterSpacing: ".07em", textTransform: "uppercase",
              }}>
        {/*
 CSS triangle, not a glyph — U+25B6 is Extended_Pictographic and counts as an emoji.
*/}
        <span aria-hidden="true" style={{
          display: "inline-block", width: 0, height: 0, flex: "0 0 auto",
          borderTop: "4px solid transparent", borderBottom: "4px solid transparent",
          borderLeft: "5px solid currentColor",
          transition: "transform var(--dur) var(--ease)",
          transform: open ? "rotate(90deg)" : "none",
        }} />
        {title}
      </button>
      {open && <div className="fade-in" style={{ padding: "0 var(--s4) var(--s4)" }}>{children}</div>}
    </section>
  );
}

export function Sidebar(props: {
  open: boolean;
  allowCausalPath?: boolean;
  maxSeeds?: number;
  displayName?: (id: string) => string;
  overlay?: boolean;
  /*
* Opens the About panel. The sidebar's own explanation moved there 2026-08-17; this keeps a
   *  route to it from where the old text used to be, so the knowledge is relocated, not deleted.
*/
  onOpenAbout: () => void;
  mode: ViewMode;
  setMode: (m: ViewMode) => void;
  traversals: Traversal[];
  traversal: string;
  setTraversal: (t: string) => void;
  filters: Filters;
  setFilters: (f: Filters) => void;
  /*
* Causal Path search. Owned by App so the URL and the canvas highlight read one source.
*/
  pathStart: string;
  pathEnd: string;
  setPathStart: (v: string) => void;
  setPathEnd: (v: string) => void;
  pathHops: number;
  setPathHops: (v: number) => void;
  pathSkipDirect: boolean;
  setPathSkipDirect: (v: boolean) => void;
  pathResult: PathResult | null;
  /*
* Names offered to the typeahead — the entities actually in the loaded graph, so a name that
   *  autocompletes is a name the search can resolve.
*/
  entityNames: string[];
  lanes: string[];
  /*
* links each lane would yield under the current tier — 0 means the combination is empty.
*/
  laneCounts: Map<string, number>;
  msTags: string[];
  counts: { all: number; mechanistic: number; association: number } | null;
  /*
* per-class counts of the LOADED payload, so the legend can disclose what the
   *  current filters are hiding rather than presenting a slice as the whole.
*/
  loadedClasses?: Map<string, number>;
  presentClasses: Map<string, number>;
  presentEdgeTypes: Map<string, number>;
  exportHref: string;
  /*
* Seeds currently expanded in ego mode, in click order.
*/
  egoSeeds: string[];
  setEgoSeeds: (s: string[]) => void;
  egoDepth: number;
  setEgoDepth: (n: number) => void;
  egoMeta: { truncated: boolean; unresolved: string[];
             bounds: { min_support: number; per_node: number; cap: number } } | null;
}) {
  const {
    open, allowCausalPath = true, maxSeeds = 8, displayName = (id) => id, overlay = false, mode, setMode, traversals, traversal, setTraversal,
    filters, setFilters, lanes, laneCounts, msTags, counts, presentClasses, loadedClasses,
    presentEdgeTypes,
    pathStart, pathEnd, setPathStart, setPathEnd, pathHops, setPathHops, pathResult, entityNames,
    pathSkipDirect, setPathSkipDirect,
    exportHref, egoSeeds, setEgoSeeds, egoDepth, setEgoDepth, egoMeta, onOpenAbout} = props;
  const set = <K extends keyof Filters>(k: K, v: Filters[K]) => setFilters({ ...filters, [k]: v });

  /*
   * Entity suggestions for one of the path inputs.
   * Substring rather than prefix: a reader looking for "colorectal cancer" may well type "cancer",
   * and the graph's own names are inconsistent about word order. Prefix matches are ranked first so
   * exact-start typing still behaves the way a datalist normally does.
   * Capped at 40 AFTER filtering — the cap trims a list the user narrowed, never the corpus.

*/
  const suggest = (q: string): string[] => {
    const s = q.trim().toLowerCase();
    if (s.length < 2) return [];
    const starts: string[] = [];
    const contains: string[] = [];
    for (const n of entityNames) {
      const l = n.toLowerCase();
      if (l.startsWith(s)) { if (starts.length < 40) starts.push(n); }
      else if (l.includes(s) && contains.length < 40) contains.push(n);
      if (starts.length >= 40) break;
    }
    return [...starts, ...contains].slice(0, 40);
  };

  return (
    <nav aria-label="Controls" aria-hidden={!open} style={{
      visibility: open ? "visible" : "hidden",
      position: overlay ? "absolute" : "relative", top: overlay ? 0 : undefined,
      bottom: overlay ? 0 : undefined, left: overlay ? 0 : undefined, zIndex: overlay ? 40 : undefined,
      width: open ? "var(--sidebar-w)" : 0,
      flex: `0 0 ${open ? "var(--sidebar-w)" : "0px"}`,
      borderRight: open ? "1px solid var(--line)" : "none",
      background: "var(--panel)", overflowY: "auto", overflowX: "hidden",
      transition: "flex-basis var(--dur) var(--ease), width var(--dur) var(--ease)",
    }}>
      <div style={{ width: "var(--sidebar-w)" }}>
        {/*
            They were miscategorised here: every other control in this panel NARROWS what the canvas
            shows, whereas those two open full-bleed overlays that REPLACE it. Housing them at the
            top of a filter panel made the panel two things at once, and — the concrete cost — made
            them unreachable whenever the sidebar was collapsed. The header already carries
            mode-independent state, which is what they are.
*/}
        {/*
 Section defaults, operator-set 2026-08-07: the two LEGENDS open, the two CONTROL groups
            closed. A legend answers "what am I looking at" on arrival; a control group is reached
            for deliberately.
*/}
        <Section title="View" defaultOpen={false}>
          {/*
  LABELS RENAMED 2026-08-17, values deliberately not. The buttons now read in the
              language of the question a researcher is asking — Overview / Causal Path / Entity
              Focus — while `ViewMode` stays `full | traversal | ego`. Those three strings are the
              `?mode=` URL contract, and every link anyone has shared carries them; renaming the
              values to match the labels would silently open the wrong view on an old link, which is
              a worse failure than an unfashionable identifier. The mapping is stated once here so
              nobody later "fixes" the inconsistency.
*/}
          <div style={{ display: "flex", gap: "var(--s2)" }}>
            <button className="btn" style={{ flex: 1 }} aria-pressed={mode === "full"}
                    title="The whole map — every entity and every edge"
                    onClick={() => setMode("full")}>Overview</button>
            {allowCausalPath && <button className="btn" style={{ flex: 1 }} aria-pressed={mode === "traversal"}
                    title="Trace the route between two entities"
                    onClick={() => setMode("traversal")}>Causal Path</button>}
            <button className="btn" style={{ flex: 1 }} aria-pressed={mode === "ego"}
                    title="Start at one entity and expand outward"
                    onClick={() => setMode("ego")}>Entity Focus</button>
          </div>

          {mode === "ego" && (
            <div className="fade-in" style={{ marginTop: "var(--s3)" }}>
              {egoSeeds.length === 0 ? (
                <p className="dim" style={{ margin: 0, fontSize: "var(--fs-xs)" }}>
                  No seed yet. Search for an entity in the header, or switch to the full graph and
                  click a node — either sets the starting point. {maxSeeds === 1 ? "Public exploration uses one seed at a time." : "Then click any node in the view to expand it, one deliberate hop at a time."}
                </p>
              ) : (
                <>
                  <span className="lbl">expanded from</span>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4, margin: "4px 0 0" }}>
                    {egoSeeds.map((s, i) => (
                      <span key={s} className="chip" style={{ gap: 4, fontSize: "var(--fs-xs)" }}>
                        <span className="dim mono">{i + 1}</span>{displayName(s)}
                        <button className="btn" style={{ padding: "0 5px", lineHeight: 1.2 }}
                                aria-label={`Remove ${displayName(s)}`}
                                onClick={() => setEgoSeeds(egoSeeds.filter((x) => x !== s))}>×</button>
                      </span>
                    ))}
                  </div>
                  <button className="btn" style={{ marginTop: "var(--s2)", padding: "2px 8px" }}
                          onClick={() => setEgoSeeds([])}>clear all</button>
                </>
              )}

              <label style={{ display: "block", marginTop: "var(--s3)" }}>
                <span className="lbl">depth (hops from each seed)</span>
                <select className="field" value={egoDepth}
                        onChange={(e) => setEgoDepth(Number(e.target.value))}>
                  <option value={1}>1 — direct neighbours</option>
                  <option value={2}>2 — neighbours of neighbours</option>
                </select>
              </label>
              {/*
 Depth stops at 2 on purpose: three hops from a hub is the whole graph again, which
                  is the thing this view exists to avoid.
*/}

              {egoMeta && (
                <p className="dim" style={{ margin: "var(--s3) 0 0", fontSize: "var(--fs-xs)" }}>
                  Bounded: edges need ≥{egoMeta.bounds.min_support} papers, at most{" "}
                  {egoMeta.bounds.per_node} best-supported edges per node, {egoMeta.bounds.cap} edges
                  total.
                </p>
              )}
              {/*
  Both of these must render. A capped ego network looks identical to a complete
                  one, and a seed the graph could not resolve looks identical to a seed with no
                  neighbours — silence in either case is the view lying by omission.
*/}
              {egoMeta?.truncated && (
                <p style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)",
                            color: "var(--warn)" }}>
                  Some neighbours are omitted by the traversal limits: {egoMeta.bounds.per_node} edges
                  per entity and {egoMeta.bounds.cap} edges overall. Search another entity to inspect its neighbourhood.
                </p>
              )}
              {!!egoMeta?.unresolved.length && (
                <p style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)",
                            color: "var(--neg)" }}>
                  Not in this graph: {egoMeta.unresolved.join(", ")}. Names are matched exactly —
                  no nearest match is guessed.
                </p>
              )}
            </div>
          )}

          {allowCausalPath && mode === "traversal" && (
            <div className="fade-in" style={{ marginTop: "var(--s3)" }}>
              {/*
 ── START → end path search ────────────────────────────────────────────────────
                * The named chains below answer "walk me down a route we chose". This answers the
                * question a researcher actually arrives with: "are these two connected, and how".
                * A datalist rather than a select: 16,509 entities will not fit in a dropdown, and
                * an exact-match text field with no suggestions is unusable when the names are
                * things like `ruminococcus flavefaciens`. Typeahead over the loaded names is the
                * only affordance that works at this cardinality.
*/}
              <div style={{ display: "grid", gap: "var(--s2)" }}>
                {/*
  Each input gets its own list, filtered by what is typed in it.
                  * The first version shared one `<datalist>` built from `entityNames.slice(0, 1200)`
                  * — the first 1,200 names ALPHABETICALLY out of 16,509. Operator-reported: typing
                  * "colorectal cancer" offered no suggestion, because the alphabetical slice ends
                  * somewhere in the b's and every name past it was invisible. The entity existed and
                  * the search found it on Enter; only the affordance was lying.
                  * A blind slice is the wrong shape for a 16,509-item list at any size — the browser
                  * filters a datalist by prefix, so a cap applied BEFORE the filter silently decides
                  * which entities are discoverable. Filtering first and capping second means the cap
                  * only ever trims a list the user has already narrowed.
*/}
                <label>
                  <span className="lbl">from</span>
                  <input className="field" list="evidence-graph-entities-from" value={pathStart}
                         placeholder="e.g. akkermansia"
                         onChange={(e) => setPathStart(e.target.value)} />
                </label>
                <datalist id="evidence-graph-entities-from">
                  {suggest(pathStart).map((n) => <option key={n} value={n} />)}
                </datalist>
                <label>
                  <span className="lbl">to</span>
                  <input className="field" list="evidence-graph-entities-to" value={pathEnd}
                         placeholder="e.g. colorectal cancer"
                         onChange={(e) => setPathEnd(e.target.value)} />
                </label>
                <datalist id="evidence-graph-entities-to">
                  {suggest(pathEnd).map((n) => <option key={n} value={n} />)}
                </datalist>
                <label>
                  <span className="lbl">route</span>
                  <select className="field" value={pathSkipDirect ? "indirect" : "shortest"}
                          onChange={(e) => setPathSkipDirect(e.target.value === "indirect")}>
                    <option value="shortest">shortest — take the direct claim if there is one</option>
                    <option value="indirect">what lies between — set the direct claim aside</option>
                  </select>
                </label>
                {/*
  This control is not a preference, it is the difference between the feature
                    Working and not. Measured on the served graph, every realistic pair
                    (e.coli→crc, butyrate→crc, lactobacillus→nafld, prevotella→t2dm,
                    bifidobacterium→obese) resolves in ONE hop, because Microbe→Outcome alone is
                    63,402 direct association edges. "Shortest" therefore restates the claim the
                    user already had; "what lies between" is where the mechanism becomes visible —
                    the same five pairs become 2-hop routes over 43–374 intermediates.
*/}
                <label>
                  <span className="lbl">max hops</span>
                  <select className="field" value={pathHops}
                          onChange={(e) => setPathHops(Number(e.target.value))}>
                    <option value={1}>1 — direct edge only</option>
                    <option value={2}>2 — one entity in between</option>
                    <option value={3}>3 — up to two in between</option>
                  </select>
                </label>
                {/*
 Bounded at 3 for the reason the ego view stops at 2: a fourth hop from a hub is
                    the whole graph again, and a highlight covering the whole graph is the same
                    picture as no highlight.
*/}
              </div>

              {/*
  Every outcome of the search renders, including the empty one. A path search
                * that silently does nothing when there is no route is indistinguishable from a
                * broken control — the single most common way this app has read as broken.
*/}
              {pathResult && (
                <div className="card fade-in" style={{ marginTop: "var(--s3)",
                                                       padding: "var(--s2) var(--s3)" }}>
                  {pathResult.unreachable ? (
                    <>
                      <div className="lbl" style={{ color: "var(--warn)" }}>No route</div>
                      <p className="dim" style={{ margin: "4px 0 0", fontSize: "var(--fs-xs)" }}>
                        Nothing connects these two within {pathHops} hop{pathHops > 1 ? "s" : ""} in
                        the current view. Raise the hop limit, or widen the edge filters — a lane
                        filter can hide the very hop that would connect them.
                      </p>
                    </>
                  ) : (
                    <>
                      <div className="lbl" style={{ color: "var(--pos)" }}>
                        {pathResult.hops} hop{pathResult.hops > 1 ? "s" : ""} ·{" "}
                        {pathResult.routes.toLocaleString()} route
                        {pathResult.routes === 1 ? "" : "s"}
                      </div>
                      <p className="dim" style={{ margin: "4px 0 0", fontSize: "var(--fs-xs)" }}>
                        {pathResult.nodes.size.toLocaleString()} entities lit on the shortest
                        routes. Click any lit edge for its source sentence — no single paper
                        asserts the whole route, so it is a hypothesis you check hop by hop.
                        {pathResult.skippedDirect &&
                          " A direct claim between these two also exists and was set aside to show"
                          + " this route."}
                      </p>
                    </>
                  )}
                  <button className="btn" style={{ marginTop: "var(--s2)", padding: "2px 8px" }}
                          onClick={() => { setPathStart(""); setPathEnd(""); }}>clear path</button>
                </div>
              )}

              <div style={{ height: 1, background: "var(--line)", margin: "var(--s4) 0" }} />

              <label>
                <span className="lbl">or walk a named chain</span>
                <select className="field" value={traversal} onChange={(e) => setTraversal(e.target.value)}>
                  {traversals.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </label>
              {/*
  "path limit" removed from the ui 2026-08-15 (operator). It is now the fixed
                  constant `TRAVERSAL_LIMIT` (5,000) in App.tsx, still overridable via `?plimit=` for
                  anyone who needs it, and still sent to the API — so this is one less knob, NOT a
                  hidden constraint (the bound is a named constant and the URL can move it).
                  It stays a bound rather than becoming unlimited because it is the ONLY bound on
                  four of the seven traversals: `microbe_outcome` alone is 63,402 edges, and an
                  unbounded aggregate is what OOM'd Neo4j earlier today and surfaced as HTTP 200
                  with an empty graph. Measured at 5,000: slowest traversal 23.4 s, rest under 9 s.
                   `four_hop` is already capped below this by `_FOUR_HOP_PER_METABOLITE`, so
                  raising the number further does nothing for it.
*/}
            </div>
          )}
        </Section>

        {mode === "full" && (
          <Section title="Filters" defaultOpen={false}>
            <label style={{ display: "block" }}>
              <span className="lbl">edge tier</span>
              <select className="field" value={filters.tier}
                      onChange={(e) => set("tier", e.target.value as Filters["tier"])}>
                <option value="all">all{counts ? ` (${counts.all.toLocaleString()})` : ""}</option>
                <option value="mechanistic">mechanistic{counts ? ` (${counts.mechanistic.toLocaleString()})` : ""}</option>
                <option value="association">association{counts ? ` (${counts.association.toLocaleString()})` : ""}</option>
              </select>
            </label>
            <label style={{ display: "block", marginTop: "var(--s3)" }}>
              <span className="lbl">lane</span>
              <select className="field" value={filters.lane} onChange={(e) => set("lane", e.target.value)}>
                <option value="all">all</option>
                {lanes.map((l) => {
                  const n = laneCounts.get(l) ?? 0;
                  return (
                    <option key={l} value={l}>
                      {l} {n === 0 ? `— 0 under "${filters.tier}"` : `(${n.toLocaleString()})`}
                    </option>
                  );
                })}
              </select>
              {filters.lane !== "all" && (laneCounts.get(filters.lane) ?? 0) === 0 && (
                <div className="fade-in" style={{ marginTop: "var(--s2)", fontSize: "var(--fs-xs)",
                                                  color: "var(--ink-2)" }}>
                  This lane has no <b>{filters.tier}</b> edges, so the canvas is empty — the lane is
                  not broken.{" "}
                  <button className="btn" style={{ padding: "2px 8px", marginTop: 4 }}
                          onClick={() => set("tier", "all")}>Show all edge tiers</button>
                </div>
              )}
            </label>
            <label style={{ display: "block", marginTop: "var(--s3)" }}>
              <span className="lbl">model system</span>
              <select className="field" value={filters.ms} onChange={(e) => set("ms", e.target.value)}>
                <option value="all">all</option>
                {msTags.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
            </label>
            {/*
  CORROBORATION REPLACED "minimum degree" as the primary knob, and the reason is
              * measured, not aesthetic. minDeg prunes NODES but barely touches LINKS, because the
              * hubs survive every threshold and carry most of the edges: at minDeg=5 the node count
              * falls 12,214 -> 4,010 (-67%) while links fall only 83,251 -> 69,555 (-16%). So it
              * looks like a strong filter and is not one.
              * Corroboration is a real lever in BOTH senses at once — 66% of links rest on a single
              * paper, so support>=2 cuts 83,251 -> 28,527 (-66%) — and unlike degree it means
              * something a reader can act on: "show me only what more than one paper says".
              * minDeg is kept below as a secondary control rather than deleted; it is still the
              * right tool for hiding leaf nodes.
*/}
            <label style={{ display: "block", marginTop: "var(--s3)" }}>
              <span className="lbl">minimum corroboration (papers)</span>
              <select className="field" value={filters.minSupport ?? 1}
                      onChange={(e) => set("minSupport", Number(e.target.value))}>
                <option value={1}>1 — everything ({(counts?.all ?? 0).toLocaleString()})</option>
                <option value={2}>2+ — corroborated only</option>
                <option value={3}>3+ — well corroborated</option>
                <option value={5}>5+ — strongly corroborated</option>
              </select>
            </label>
            <label style={{ display: "block", marginTop: "var(--s3)" }}>
              <span className="lbl">minimum degree <span className="dim">(hides leaf nodes)</span></span>
              <input className="field" type="number" min={1} max={50} value={filters.minDeg}
                     onChange={(e) => set("minDeg", Math.max(1, Number(e.target.value) || 1))} />
            </label>
          </Section>
        )}

        {/*
 A legend is a legend, not a headline: small, collapsible, at the bottom.
          *  The title says "DRAWN NOW" because that is what these numbers are. Under the default
          * mechanistic tier this section read `Outcome 6` against 3,475 served — the filter drops
          * every Outcome association edge, so the class all but vanishes from the canvas. Titled
          * "What's on the map" that is a false statement about the graph; titled "Drawn now", with
          * the hidden remainder shown beside it, the same numbers become an accurate statement
          * about the view.
*/}
        <Section title="Drawn now">
          {LAYER_ORDER.filter((c) => presentClasses.get(c) || loadedClasses?.get(c)).map((c) => {
            const drawn = presentClasses.get(c) ?? 0;
            const loaded = loadedClasses?.get(c) ?? 0;
            const hidden = Math.max(0, loaded - drawn);
            return (
            <div key={c} style={{ display: "flex", alignItems: "center", gap: "var(--s2)", margin: "3px 0" }}>
              <span style={{ width: 9, height: 9, borderRadius: 9, flex: "0 0 9px",
                             background: CLASS_COLOR[c as SpineClass],
                             opacity: drawn ? 1 : 0.28 }} />
              <span style={{ flex: 1, fontSize: "var(--fs-sm)", opacity: drawn ? 1 : 0.55 }}>{c}</span>
              <span className="dim mono" style={{ fontSize: "var(--fs-xs)" }}
                    title={hidden
                      ? `${drawn.toLocaleString()} drawn · ${hidden.toLocaleString()} hidden by the `
                        + `current filters · ${loaded.toLocaleString()} in the loaded view`
                      : `${drawn.toLocaleString()} drawn — nothing of this class is filtered out`}>
                {drawn.toLocaleString()}
                {hidden > 0 && (
                  <span style={{ opacity: 0.55 }}>{" / "}{loaded.toLocaleString()}</span>
                )}
              </span>
            </div>
          );})}
          <p className="dim" style={{ margin: "var(--s3) 0 0", fontSize: "var(--fs-xs)" }}>
            {/*
 Field names are for the schema, not the legend. A reader looking at a coloured edge
                needs to know what the colour MEANS; `strength_tier` tells them only where the value
                is stored, and its own footnote then has to explain that it does not mean what it
                sounds like. Say the meaning instead.

                 The sentence about edge colour was stale and is corrected. It read
                "Edge colour is how many papers back that link", which was true while the renderer
                coloured by `strength_tier` — the encoding this app's own README forbids reading as
                quality. Colour now carries the edge's ROUTE. A legend that describes a retired
                encoding is worse than no legend: it is believed.
*/}
            Node size reflects connectivity; organization follows the selected view.
          </p>
          {/*
 Naming the cause is what makes the number actionable. Without this the reader sees a
              small count and concludes the evidence is thin, when the evidence is merely filtered.
*/}
          {(() => {
            const hiddenTotal = LAYER_ORDER.reduce(
              (a, c) => a + Math.max(0, (loadedClasses?.get(c) ?? 0) - (presentClasses.get(c) ?? 0)), 0);
            if (!hiddenTotal) return null;
            return (
              <p className="dim" style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)" }}>
                <b>{hiddenTotal.toLocaleString()}</b> entities in this view are hidden by the current
                filters{filters.tier === "mechanistic"
                  ? " — the mechanistic tier draws no association edges, and outcomes are reached"
                    + " almost entirely by association."
                  : "."}
                {/*
  The action lives in the masthead, not here (operator, 2026-08-21).
                  * A "Show all links" control sat here as well as on the `mechanistic slice` chip
                  * beside the edge count. Two buttons doing one thing is two places for the
                  * asked for one.
                  * The masthead won on two grounds, not preference: it is adjacent to the RATIO it
                  * explains (`40,382 / 162,155 edges`), so the fact and the remedy are read
                  * together; and it survives the sidebar being collapsed, which this line does
                  * not. What stays here is the EXPLANATION — without it `Outcome 6 / 3,474` reads
                  * as missing evidence rather than an active filter, and that sentence is the only
                  * thing on either surface that says why.
*/}
              </p>
            );
          })()}
        </Section>

        {/*
 ── the edge-route legend ────────────────────────────────────────────────────────────
          * This is the one encoding a reader cannot guess, so it is open by default while the node
          * palette below it is a reference. The picture makes a claim — "this evidence went round
          * the mechanism rather than through it" — and a claim with no key is decoration.
*/}
        <Section title="How links are drawn">
          <div style={{ display: "flex", gap: "var(--s2)", alignItems: "flex-start",
                        margin: "0 0 var(--s3)" }}>
            <span style={{ width: 14, height: 3, marginTop: 6, flex: "0 0 14px", borderRadius: 2,
                           background: "linear-gradient(90deg,#2a9d8f,#e9c46a,#e76f51)" }} />
            <div style={{ fontSize: "var(--fs-sm)" }}>
              <b>Mechanism</b>
              <div className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: 2 }}>
                Drawn through the stack, coloured by the layer it leaves. These are the rungs —
                produces, converts, binds, activates.
              </div>
            </div>
          </div>
          <div style={{ display: "flex", gap: "var(--s2)", alignItems: "flex-start" }}>
            <span style={{ width: 14, height: 3, marginTop: 6, flex: "0 0 14px", borderRadius: 2,
                           background: "linear-gradient(90deg,#c98f6b,#6e7d92,#7d94c8)" }} />
            <div style={{ fontSize: "var(--fs-sm)" }}>
              <b>Association</b>
              <div className="dim" style={{ fontSize: "var(--fs-xs)", marginTop: 2 }}>
                Swept <i>outside</i> the stack onto the outcome plane. How far an arc reaches out is
                how many layers it skipped — a microbe→outcome claim bypasses the whole mechanism, a
                pathway→outcome one hugs it.
              </div>
            </div>
          </div>
          <p className="dim" style={{ margin: "var(--s3) 0 0", fontSize: "var(--fs-xs)" }}>
            Warm arcs read positively-associated, cool ones negatively; unsigned stays grey, because
            the source sentence stated no direction.
          </p>
          {!IS_PUBLIC && <p className="dim" style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)" }}>
            The separation is measured, not stylistic: 99.7% of mechanistic edges stay inside the
            stack and 89.9% of associations land directly on an outcome.
          </p>}
        </Section>

        <Section title="Kinds of link">
          {[...presentEdgeTypes.entries()].sort((a, b) => b[1] - a[1]).map(([et, n]) => (
            <div key={et} style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)",
                                   margin: "3px 0" }}>
              <span className="mono" style={{ flex: 1, fontSize: "var(--fs-xs)" }}>{et}</span>
              <span className="dim mono" style={{ fontSize: "var(--fs-xs)" }}>{n.toLocaleString()}</span>
            </div>
          ))}
          {presentEdgeTypes.size === 0 && <span className="dim">—</span>}
        </Section>

        {/*
 ── ABOUT ─────────────────────────────────────────────────────────────────────────
          *  REWRITTEN 2026-08-17 as three cards. It was three dense paragraphs written from the
          * inside of the pipeline — "production lanes", "the spine runs", "PMID" — which answer
          * "how was this built" to someone who already knows. The question a reader actually opens
          * this panel with is "what am I looking at and why should I trust it", and that has three
          * answers, so it gets three cards instead of prose they have to mine.
          *  The last card is a limitation, and it stays in. A value panel that lists only
          * strengths is marketing; this graph has a real, measured gap where a credibility axis
          * would go, and burying it while claiming trustworthiness is the one thing this product
          * cannot afford to do.
*/}
        <Section title="Reading the map" defaultOpen={false}>
          {/*
  SHORTENED 2026-08-17 — the explanation moved to the About tab in the header.
            * This block had grown to ~3,000 characters of product explanation inside a control
            * panel, which is the wrong surface for it twice over: someone opening the sidebar is
            * looking for a filter, and someone who wants to know what the evidence graph IS should not have to
            * find a collapsed accordion to be told. What stays here are the two caveats that are
            * about the CONTROLS above them and would be lost out of context.
*/}
          <p className="muted" style={{ margin: 0, fontSize: "var(--fs-sm)", lineHeight: 1.6 }}>
            The 3D view arranges entity classes in layers; Atlas separates them into class groups. Every edge was read out of a published sentence and
            carries that sentence and the paper it came from{!IS_PUBLIC && ", and how accurate that lane was measured to be"}.
          </p>
          <button className="btn" style={{ marginTop: "var(--s3)" }} onClick={onOpenAbout}>
            What is BiomeTrail? →
          </button>
          <p className="dim" style={{ margin: "var(--s3) 0 0", fontSize: "var(--fs-xs)",
                                      lineHeight: 1.5 }}>
            <strong>More papers is not better papers.</strong> The count tells you how many
            reported it, not how well{IS_PUBLIC ? ". Study quality must be evaluated from the source." : " — there is no quality score here, because the study-design field this build would need is empty and a filter over an empty field would imply a distinction we cannot make."}
          </p>
          <p className="dim" style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-xs)",
                                      lineHeight: 1.5 }}>
            <strong>A chain of links is a lead, not a result.</strong> No single paper claims a
            whole chain — each step is cited on its own, so read them one at a time.
          </p>
        </Section>
      </div>
    </nav>
  );
}
