import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import { IS_PUBLIC } from "./lib/audience";
import { ASK_ENABLED, readPanel } from "./lib/publicFeatures";
import type { Panel } from "./lib/publicFeatures";
import { EvidenceDrawer } from "./components/EvidenceDrawer";
import { RoseburiaWalkthrough } from "./components/RoseburiaWalkthrough";
import { ROSEBURIA, WALKTHROUGH_HASH, WALKTHROUGH_TITLE, type WalkthroughSource, type WalkthroughStep } from "./lib/roseburiaWalkthrough";
import { EntityCard } from "./components/EntityCard";
import { FullGraph } from "./components/FullGraph";
import type { FullRenderNode } from "./components/FullGraph";
const Dashboard = lazy(() => import("./components/Dashboard").then((module) => ({ default: module.Dashboard })));
import { About } from "./components/About";
import { Onboarding } from "./components/Onboarding";
import { guideSeen, markGuideSeen, quotedShare } from "./lib/onboarding";
import { patch as patchAskSession } from "./lib/askSession";
const AuthButton = IS_PUBLIC ? null : lazy(() => import("./components/AuthButton").then((module) => ({ default: module.AuthButton })));
const SignInGate = IS_PUBLIC ? null : lazy(() => import("./components/SignInGate").then((module) => ({ default: module.SignInGate })));
import type { AuthMe } from "./lib/api";
const QueryPanel = ASK_ENABLED ? lazy(() => import("./components/QueryPanel").then((module) => ({ default: module.QueryPanel }))) : null;
import { SearchBox } from "./components/SearchBox";
import { Sidebar } from "./components/Sidebar";
import type { Filters, ViewMode } from "./components/Sidebar";
import { buildAdjacency, buildPathSubgraph, findCausalPath } from "./lib/causalPath";
import type { PathResult } from "./lib/causalPath";
import { api, dedupeLinks } from "./lib/api";
import type { EgoPayload, FullLink, FullNode, GraphPayload, RawLink, Traversal } from "./lib/api";

/*
 * SHELL. Three regions and nothing else:
 *   left    persistent collapsible sidebar — every control lives here
 *   centre  the canvas, holding only the graph
 *   right   the evidence drawer on edge click (unchanged — it works)
 * The header carries identity, a compact stat strip and the theme toggle. It explains nothing:
 * chrome that explains the product is debug output, and the explanation moved behind the
 * sidebar's "About this graph".

*/

const HERO = "four_hop";
const THEME_KEY = "evidence_graph.theme";

/*
 * DEEP LINK. Mode + filters + focused entity live in the URL so a finding is SHAREABLE — the
 * difference between "look at this edge" and "open the app, switch to full graph, set tier to
 * association, filter lane to Receptor->Outcome, then search TLR4".
 * Read once on mount; written with replaceState so the back button is not filled with noise.

*/
/*
* The full-bleed overlays over the canvas. A second one made this a KIND, not a boolean flag.
*/
export type { Panel } from "./lib/publicFeatures";

/*
 * ── the canvas notice ────────────────────────────────────────────────────────────────────────
 *  `ttl` is the fix, and it exists because one channel was carrying two kinds of message.
 * This was a bare `err: string | null` rendered as a card with no dismiss control and no lifetime.
 * Three producers wrote to it, and they do not mean the same thing:
 *   · a rejected `/api/traversals` or `/api/graph` fetch is a **state** — the view is broken and
 *     stays broken until something refetches
 *   · "none of this answer's entities are in the loaded view" is an **event** — a one-shot reply to
 *     a click, already over by the time it is read
 * The event inherited the state's lifetime because the channel only had one, and the single
 * `setErr(null)` that could clear it lives inside the TRAVERSAL fetch effect — which does not run in
 * Overview or Entity Focus. So raising that notice in Overview pinned it to the corner of the canvas
 * for the rest of the session, with no control anywhere to remove it. Operator-reported.
 * `ttl` (ms) marks a message as an event and gives it an expiry; every notice, expiring or not, now
 * carries a close button. `tone` keeps a transient warning from being painted in the same alarm red
 * as a dead fetch.

*/
type Notice = { text: string; tone: "error" | "warn"; ttl?: number };
/*
* Long enough to read two lines without hurrying, short enough not to sit over the graph.
*/
const NOTICE_TTL = 7000;

const P = new URLSearchParams(window.location.search);
/*
 * Bound on every /api/graph traversal query. WAS a sidebar number input ("path limit"); removed
 * from the UI 2026-08-15 (operator) and raised 1,200 -> 5,000.
 *  It is still a bound, and deleting it would be a real risk, not a tidy-up. It is the ONLY
 * bound on four of the seven traversals — `microbe_outcome` alone is 63,402 edges — and an
 * unbounded aggregate over this graph is exactly what OOM'd Neo4j earlier today and surfaced as
 * HTTP 200 with an empty graph rather than an error. Measured at 5,000: `four_hop` 23.4 s (itself
 * already capped lower by `_FOUR_HOP_PER_METABOLITE`, so raising this further does nothing for
 * it), everything else under 9 s.
 * Overridable with `?plimit=` so removing the knob costs no capability — the constraint stays
 * visible and movable rather than becoming a hidden one.

*/
const TRAVERSAL_LIMIT = Math.max(50, Math.min(20000, Number(P.get("plimit")) || 5000));
const _mode = P.get("mode");
const walkthroughDeepLink = IS_PUBLIC && location.hash === WALKTHROUGH_HASH;
const initial = {
  mode: (_mode === "traversal" || _mode === "ego" ? _mode : "full") as ViewMode,
  traversal: P.get("chain") || HERO,
  /*
* Ego seeds travel in the URL so an expanded neighbourhood is shareable, which is the whole
   *  point of having built the deep link — "look at what butyrate touches" is exactly the kind of
   *  finding someone wants to send.
*/
  egoSeeds: (P.get("seeds") || "").split(",").map((s) => s.trim()).filter(Boolean),
  egoDepth: Math.max(1, Math.min(2, Number(P.get("edepth")) || 1)),
  tier: (["all", "mechanistic", "association"].includes(P.get("tier") || "")
    ? P.get("tier") : "mechanistic") as "all" | "mechanistic" | "association",
  lane: P.get("lane") || "all",
  ms: P.get("ms") || "all",
  minDeg: Math.max(1, Number(P.get("deg")) || 1),
  /*
   * shipped 2026-08-15.**
   * The measurement that motivated `2` still stands and is not in dispute: 108,264 of 162,159
   * served edges (66.8%) rest on a SINGLE paper, and rendering all of them puts ~16.5k nodes and
   * 162k edges on one canvas at mean degree 19.6. What was overruled is the CONCLUSION, not the
   * number — a default that hides two thirds of the graph makes the app quietly answer a narrower
   * to make, not the renderer's.
   *  The filter is unchanged and still one click away — `minimum corroboration (papers)` in the
   * sidebar, and `?sup=2` on any shared link. Only the STARTING value moved.
   * The header chip still fires whenever this is >1, because the reason for it was never the
   * specific value: a filter that removes most of the data without saying so is indistinguishable
   * from missing data. That stays true whether it is on by default or turned on by hand.

*/
  minSupport: Math.max(1, Number(P.get("sup")) || 1),
  focus: P.get("focus") || null,
  //  `?ask=1` is still READ so links shared before the dashboard existed keep working; only
  //  `?panel=` is written. Dropping it would silently open the wrong view on an old link.
  pathStart: P.get("from") || "",
  pathEnd: P.get("to") || "",
  panel: readPanel(P),
};

export default function App() {
  /*
   *  The gate runs before anything else fetches.
   * server, which is a THIRD state and not "signed out" — rendering the sign-in screen during the
   * round trip would flash a login wall at an already-signed-in user on every reload.
   * Enforcement is server-side (`_require_sign_in` middleware). This only decides what to render.

*/
  const [me, setMe] = useState<AuthMe | null>(null);
  //  The whole config: `provider` decides WHICH gate to render, and inferring it from a null
  //  `client_id` is what produced a rendered app in which every API call 401s. See `AuthConfig`.
  const [authCfg, setAuthCfg] = useState<import("./lib/api").AuthConfig | null>(null);
  const clientId = authCfg?.provider === "google" ? authCfg.client_id : null;
  useEffect(() => {
    let dead = false;
    (async () => {
      try {
        const [cfg, who] = await Promise.all([api.authConfig(), api.authMe()]);
        if (dead) return;
        setAuthCfg(cfg);
        setMe(who);
      } catch {
        //  A backend predating auth (404) is treated as unconfigured, not as a failure: an older
        //  server is a valid deployment, and blocking on it would brick the app.
        if (!dead) setMe({ signed_in: false, user: null, configured: false });
      }
    })();
    return () => { dead = true; };
  }, []);

  const [traversals, setTraversals] = useState<Traversal[]>([]);
  const [traversal, setTraversal] = useState(initial.traversal);
  const [payload, setPayload] = useState<GraphPayload | null>(null);
  const [selected, setSelected] = useState<RawLink | null>(null);
  const [walkthroughStep, setWalkthroughStep] = useState<WalkthroughStep | null>(walkthroughDeepLink ? 1 : null);
  const walkthroughActive = walkthroughStep !== null;
  const [walkthroughSource, setWalkthroughSource] = useState<WalkthroughSource | null>(null);
  const walkthroughOpener = useRef<HTMLButtonElement>(null);
  /*
 The entity whose summary card is open. `curie` may be null — a node with no grounding still
     has a name, a class and a lane profile worth showing; only the external link is withheld.
*/
  const [picked, setPicked] = useState<{ name: string; curie: string | null } | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState<ViewMode>(walkthroughDeepLink ? "ego" : initial.mode);
  const [full, setFull] = useState<import("./lib/api").FullPayload | null>(null);
  const [fullErr, setFullErr] = useState<string | null>(null);
  const [ego, setEgo] = useState<EgoPayload | null>(null);
  const [egoErr, setEgoErr] = useState<string | null>(null);
  const [egoSeeds, setEgoSeeds] = useState<string[]>(walkthroughDeepLink ? [ROSEBURIA] : initial.egoSeeds);
  const [egoDepth, setEgoDepth] = useState<number>(walkthroughDeepLink ? 1 : initial.egoDepth);
  const [compactViewport, setCompactViewport] = useState(() => window.matchMedia("(max-width: 640px)").matches);
  const [sidebar, setSidebar] = useState(() => !window.matchMedia("(max-width: 640px)").matches);
  useEffect(() => {
    const query = window.matchMedia("(max-width: 640px)");
    const update = () => {
      setCompactViewport(query.matches);
      if (query.matches) setSidebar(false);
    };
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  const [panel, setPanel] = useState<Panel>(walkthroughDeepLink ? null : initial.panel);
  //  First-visit guide: opens once, unless the URL already names a view (a shared link should land
  //  on that view, not behind a modal); the header "?" reopens it.
  const [guide, setGuide] = useState(() => !walkthroughDeepLink && !guideSeen() && !location.search);
  const closeGuide = () => { markGuideSeen(); setGuide(false); };
  const [focusId, setFocusId] = useState<string | null>(walkthroughDeepLink ? ROSEBURIA : initial.focus);
  //  ── CAUSAL PATH + HIGHLIGHT ────────────────────────────────────────────────────────────────
  //  `highlight` is ONE channel written by three surfaces (Causal Path, Ask's Focus in 3D, the
  //  dashboard's entity drill-down). Keeping it single means a second selection REPLACES the first
  //  rather than compositing into a state nobody asked for — see FullGraph's `highlightIds` note.
  const [pathStart, setPathStart] = useState(initial.pathStart);
  const [pathEnd, setPathEnd] = useState(initial.pathEnd);
  const [pathHops, setPathHops] = useState(3);
  //  Defaults to TRUE, and that default is the measured one. With "shortest" every realistic pair
  //  resolves in one hop to a direct association claim, so the feature would open showing the user
  //  something they already knew. Opening on "what lies between" is what makes it answer a question.
  const [pathSkipDirect, setPathSkipDirect] = useState(true);
  const [highlight, setHighlight] = useState<Set<string> | null>(null);
  const resetGraphFocus = () => { setFocusId(null); setHighlight(null); };
  const [highlightNote, setHighlightNote] = useState<string | null>(null);

  function focusWalkthrough(seeds: string[]) {
    setMode("ego");
    setEgoDepth(1);
    setEgoSeeds(seeds);
    setFocusId(seeds[0]);
    setHighlight(null);
    setHighlightNote(null);
    setPicked(null);
    setSelected(null);
    setPanel(null);
  }

  function goToWalkthroughStep(step: WalkthroughStep) {
    setWalkthroughStep(step);
    setWalkthroughSource(null);
    setSelected(null);
  }

  function openWalkthrough() {
    closeGuide();
    goToWalkthroughStep(1);
    focusWalkthrough([ROSEBURIA]);
  }

  function leaveWalkthrough() {
    setBusy(false);
    setWalkthroughStep(null);
    setWalkthroughSource(null);
    setSelected(null);
    setPicked(null);
    setPanel(null);
    setEgoSeeds([]);
    resetGraphFocus();
    setMode("full");
    walkthroughOpener.current?.focus();
  }

  function openWalkthroughEvidence(source: WalkthroughSource) {
    focusWalkthrough([source.link.source, source.link.target]);
    setWalkthroughSource(source);
  }
  useEffect(() => {
    if (!IS_PUBLIC) return;
    function onHashChange() {
      if (location.hash === WALKTHROUGH_HASH && walkthroughStep === null) openWalkthrough();
      else if (location.hash !== WALKTHROUGH_HASH && walkthroughStep !== null) leaveWalkthrough();
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [walkthroughStep]);

  //  Dark by default — the graph reads better on it. The choice persists.
  const [dark, setDark] = useState(() => IS_PUBLIC || (localStorage.getItem(THEME_KEY) ?? "dark") === "dark");
  const [filters, setFilters] = useState<Filters>({
    //  mechanistic default, on two grounds that agree: fps tracks EDGE count (25,751 -> 7 fps;
    //  7,962 mechanistic -> 15), and mechanistic IS the differentiator tier. "all" is one click away.
    tier: initial.tier, lane: initial.lane, ms: initial.ms, minDeg: initial.minDeg,
    minSupport: initial.minSupport,
  });
  //  Carries the FILTERED arrays, not only their counts — the dashboard aggregates exactly what the
  //  canvas renders, so the two cannot disagree about what is loaded.
  const [shown, setShown] = useState<{ nodes: number; links: number; mechanistic: number;
                                       nodeList: FullRenderNode[]; linkList: FullLink[];
                                       byClass: Map<string, number>;
                                       byEdgeType: Map<string, number> } | null>(null);

  //  The canvas must be sized from its CONTAINER, not the window: react-force-graph defaults to
  //  window width, so with the sidebar open the scene rendered offset inside its own canvas.
  //  A ResizeObserver also makes the sidebar collapse and window resizes correct for free.
  const canvasRef = useRef<HTMLElement | null>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  //   `me` is in the deps, and it is load-bearing.

  //  With `[]` this ran exactly once, on mount — which is while the sign-in gate is still deciding
  //  and rendering a spinner, so `canvasRef.current` was null, the effect bailed, and it NEVER
  //  re-attached when the real layout appeared. `box.w` stayed 0, and `{box.w > 0 && <FullGraph/>}`
  //  meant the graph silently never mounted. The app looked like an empty canvas with a working
  //  header. Re-running when the gate resolves is what makes the observer find its element.

  //   AND `if (!el) return` still had no recovery path, which is the same failure one level down.
  //  Adding `me` to the deps fixes the case where the gate resolves and the layout appears in one
  //  step. It does NOT fix the case where this effect runs while `canvasRef.current` is momentarily
  //  null for any OTHER reason — a re-render ordering, a slow paint, a panel transition — because
  //  the effect simply returns and nothing ever re-runs it. `box.w` stays 0, `{box.w > 0 && ...}`
  //  renders nothing, and the result is indistinguishable from the bug above: a working header
  //  over an empty canvas.

  //  A short retry closes it. This is a WATCHDOG, not a poll: it stops the moment the element is
  //  found, and it is bounded so a genuinely absent element cannot spin forever. The direct
  //  `getBoundingClientRect()` read matters too — a ResizeObserver does not fire for an element
  //  that was already at its final size when observation began, so attaching late can otherwise
  //  mean never receiving a callback at all.
  useEffect(() => {
    let ro: ResizeObserver | null = null;
    let tries = 0;
    let timer = 0;
    const measure = (el: HTMLElement) => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        setBox({ w: Math.round(r.width), h: Math.round(r.height) });
      }
    };
    const attach = () => {
      const el = canvasRef.current;
      if (!el) {
        if (++tries < 40) timer = window.setTimeout(attach, 125);   //  ≤5 s, then give up quietly
        return;
      }
      measure(el);                                   //  seed immediately; do not wait for a callback
      ro = new ResizeObserver(([e]) => {
        const r = e.contentRect;
        setBox({ w: Math.round(r.width), h: Math.round(r.height) });
      });
      ro.observe(el);
    };
    attach();
    return () => { window.clearTimeout(timer); ro?.disconnect(); };
  }, [me]);

  /*
   * ── causal path search ─────────────────────────────────────────────────────────────────────
   *  The adjacency is built over the **UNFILTERED** GRAPH, and that is a deliberate split from
   * the highlight, which is drawn over the filtered canvas. The reason is that the two questions
   * differ: "is there a route" is a question about the evidence base, while "show me the route" is
   * a question about what is on screen. Searching only the filtered set would report NO ROUTE
   * whenever the user's tier filter happened to hide one hop — a false negative that reads as a
   * fact about biology and is really a fact about a dropdown. The sidebar's empty-state names the
   * filters for exactly this case.
   * Memoised on `full` alone: it is an O(E) pass over 162,159 links, far too expensive to redo on
   * every keystroke in the two typeahead fields, and it cannot change until the payload does.

*/
  const adjacency = useMemo(
    () => (full ? buildAdjacency(full.links as any) : new Map<string, Set<string>>()),
    [full],
  );
  /*
   * Names are not in the public map. Its nodes are opaque tokens; `api.viewId`/`api.knownName`
   * translate the names this session has learned (landmarks, search, cards, evidence), and
   * `resolved` re-runs the readers below when `api.locate` learns more. On the protected audience
   * all three are the identity and `resolved` never changes.

*/
  const [resolved, setResolved] = useState(0);
  const entityNames = useMemo(
    () => (full ? full.nodes.flatMap((n) => { const name = api.knownName(n.id); return name ? [name] : []; }).sort() : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [full, resolved],
  );
  const pathResult: PathResult | null = useMemo(() => {
    if (mode !== "traversal" || !pathStart || !pathEnd || !adjacency.size) return null;
    return findCausalPath(adjacency, api.viewId(pathStart), api.viewId(pathEnd), pathHops, pathSkipDirect);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adjacency, pathStart, pathEnd, pathHops, pathSkipDirect, mode, resolved]);
  //  Resolution spends a budgeted lookup per name, so it waits for the field to settle: one request
  //  per committed endpoint, never one per keystroke.
  useEffect(() => {
    if (!IS_PUBLIC || !full) return;
    const pending = [pathStart, pathEnd, mode === "ego" ? null : focusId]
      .filter((name): name is string => !!name && name.length >= 3 && !/^#\d+$/.test(name) && api.viewId(name) === name);
    if (!pending.length) return;
    let dead = false;
    const timer = window.setTimeout(() => {
      api.locate(pending).then(() => { if (!dead) setResolved((n) => n + 1); }).catch(() => {});
    }, 900);
    return () => { dead = true; window.clearTimeout(timer); };
  }, [full, pathStart, pathEnd, focusId, mode]);

  /*
   *  One predicate for "the path view is on screen", read by the render branch AND by the header
   * counts. They were derived separately for one revision and immediately disagreed: the canvas
   * rendered the whole 16,509-node graph with the route lit while the header still read
   * "512 nodes · 1,606 edges" from the traversal payload. A header that contradicts the canvas is
   * worse than a missing one — it is the app telling the user their eyes are wrong.

*/
  const pathActive = !!(pathResult && !pathResult.unreachable && full);

  /*
   *  One offset, two readers — the entity card and the evidence drawer.
   * Both float against the right edge; so do the Ask panel (`--ask-w`) and, since 2026-08-17, the
   * Dashboard (`--dash-w`). Operator-reported: opening either panel and then clicking a node or an
   * edge put the card and the drawer BEHIND it, so the click appeared to do nothing. The card
   * already offset itself for Ask and the drawer offset itself for nothing — two independent
   * derivations of one layout fact, which is why one of them was wrong.

*/
  const rightInset = panel === "ask" ? "calc(var(--ask-w) + var(--s4))"
                   : panel === "dashboard" ? "calc(var(--dash-w) + var(--s4))"
                   : "var(--s4)";

  /*
   * The payload Causal Path actually renders: the route plus one hop of context, not the whole
   * answer was being drawn behind 162,159 dimmed links and never finished settling.

*/
  const pathPayload = useMemo(() => {
    if (!pathActive || !full || !pathResult) return null;
    const g = buildPathSubgraph(full.nodes as any, full.links as any, pathResult.nodes);
    return {
      nodes: g.nodes,
      links: g.links,
      meta: { ...full.meta, nodes: g.nodes.length, links: g.links.length },
      truncated: g.truncated,
    } as any;
  }, [pathActive, full, pathResult]);

  /*
   * The search WRITES the highlight channel; it does not own it. When the path is cleared the
   * highlight is cleared with it — but only if the highlight came from the path, so that Ask's
   * "Focus in 3D" is not wiped by an unrelated re-render of an empty path form.

*/
  useEffect(() => {
    if (mode !== "traversal") return;
    if (!pathResult) { setHighlight(null); setHighlightNote(null); return; }
    if (pathResult.unreachable) { setHighlight(null); setHighlightNote(null); return; }
    setHighlight(pathResult.nodes);
    setHighlightNote(
      `${pathStart} → ${pathEnd} · ${pathResult.hops} hop${pathResult.hops > 1 ? "s" : ""}`);
  }, [pathResult, mode, pathStart, pathEnd]);

  //  Both audiences retain the same view and panel deep links.
  useEffect(() => {
    if (walkthroughStep !== null) {
      window.history.replaceState(window.history.state, "", window.location.pathname + WALKTHROUGH_HASH);
      return;
    }
    const p = new URLSearchParams(window.location.search);
    const hash = IS_PUBLIC && location.hash === WALKTHROUGH_HASH ? "" : location.hash;
    //  Rewrite only this component's keys; FullGraph owns `layout` and other deep links may coexist.
    for (const key of ["mode", "chain", "from", "to", "seeds", "edepth", "tier", "lane", "ms", "deg", "sup", "focus", "panel", "ask"]) p.delete(key);
    if (mode === "traversal") {
      p.set("mode", mode);
      p.set("chain", traversal);
      //  A path search is the whole point of a shared Causal Path link, so both endpoints travel.
      if (pathStart) p.set("from", pathStart);
      if (pathEnd) p.set("to", pathEnd);
    }
    if (mode === "ego") {
      p.set("mode", mode);
      if (egoSeeds.length) p.set("seeds", egoSeeds.join(","));
      if (egoDepth !== 1) p.set("edepth", String(egoDepth));
    }
    if (filters.tier !== "mechanistic") p.set("tier", filters.tier);
    if (filters.lane !== "all") p.set("lane", filters.lane);
    if (filters.ms !== "all") p.set("ms", filters.ms);
    if (filters.minDeg !== 1) p.set("deg", String(filters.minDeg));
    //  Written whenever it differs from the DEFAULT (2), not from 1 — otherwise a shared link to the
    //  deliberately-unfiltered view would silently re-apply the default on open.
    if ((filters.minSupport ?? 1) !== 1) p.set("sup", String(filters.minSupport ?? 1));
    const focusName = focusId && api.knownName(focusId);
    if (focusName) p.set("focus", focusName);
    if (panel) p.set("panel", panel);
    const qs = p.toString();
    window.history.replaceState(window.history.state, "", `${window.location.pathname}${qs ? `?${qs}` : ""}${hash}`);
  }, [mode, traversal, filters, focusId, panel, egoSeeds, egoDepth, pathStart, pathEnd, walkthroughStep]);

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    if (!IS_PUBLIC) localStorage.setItem(THEME_KEY, dark ? "dark" : "light");
  }, [dark]);

  /*
* Cleared to fetch: either sign-in is not configured, or we are signed in. `me === null` means
   *  the answer has not arrived yet, and firing requests then would just 401 into the error state.
*/
  const ready = !!me && (!me.configured || me.signed_in);

  //  Fetched ONCE and kept: ~6.7 MB, and the backend caches it in-process so a re-request is ~35 ms.

  //   Causal path needs it too, and that is why the guard is not `mode === "full"`. The path
  //  search runs over the whole graph in the browser, so in traversal mode with no payload the
  //  adjacency is empty, `findCausalPath` returns unreachable for every pair, and the feature reads
  //  as "these are never connected" — a confident wrong answer, which is worse than a slow one.
  //  Caught by driving the real UI: a path URL rendered the 512-node traversal payload and no
  //  highlight at all.

  //  Gated on the user actually typing an endpoint rather than loaded eagerly for the mode, so
  //  someone who only ever walks a named chain never pays the 6.7 MB.
  const needsFullForPath = mode === "traversal" && (!!pathStart || !!pathEnd);
  useEffect(() => {
    if (!ready || (mode !== "full" && !needsFullForPath) || full) return;
    let dead = false;
    api.full().then((d) => { if (!dead) setFull(d); })
             .catch((e) => { if (!dead) setFullErr(String(e)); });
    return () => { dead = true; };
  }, [mode, full, ready, needsFullForPath]);

  useEffect(() => {
    if (!ready) return;
    api.traversals().then((d) => setTraversals(d.traversals))
                    .catch((e) => setNotice({ text: String(e), tone: "error" }));
  }, [ready]);

  /*
   * A notice with a `ttl` EXPIRES ITSELF. The timer is keyed on the notice OBJECT, so raising a
   * second message cancels the first one's timer rather than letting a stale countdown dismiss the
   * new text mid-read. The identity re-check inside the callback is the same guard against a
   * timer that fired in the gap before its cleanup ran.

*/
  useEffect(() => {
    if (!notice?.ttl) return;
    const t = window.setTimeout(
      () => setNotice((cur) => (cur === notice ? null : cur)), notice.ttl);
    return () => window.clearTimeout(t);
  }, [notice]);

  /*
   * EGO FETCH. Re-runs on every seed or depth change, because that IS the expansion — clicking a
   * node appends a seed and the neighbourhood grows by one deliberate hop.
   *  `setEgo(null)` on an empty seed list is load-bearing. Without it, clearing the last seed
   * leaves the PREVIOUS neighbourhood on screen with an empty seed list beside it — a view that
   * contradicts its own controls, which reads as a broken filter rather than an empty selection.

*/
  const egoMinSupport = walkthroughStep === null ? filters.minSupport ?? 1 : 1;
  useEffect(() => {
    if (!ready || mode !== "ego") return;
    if (!egoSeeds.length) { setEgo(null); setEgoErr(null); return; }
    let dead = false;
    setBusy(true); setEgoErr(null);
    //  Ego INHERITS the graph filter so the two views cannot disagree about what "corroborated"
    //  means. Following the default down to 1 is safe: ego's protection against a hub like
    //  `lipopolysaccharide` (66,573 paths) was never min_support — it is `per_node` 60 and the
    //  1,500-edge cap, both still in force and both reported in `meta.bounds`.
    api.ego(egoSeeds, egoDepth, egoMinSupport)
      .then((d) => { if (!dead) setEgo(d); })
      .catch((e) => { if (!dead) { setEgo(null); setEgoErr(String(e)); } })
      .finally(() => { if (!dead) setBusy(false); });
    return () => { dead = true; };
  }, [ready, mode, egoSeeds, egoDepth, egoMinSupport]);

  //  The traversal query is bounded by `limit`; it is fetched ONLY in traversal mode. Fetching it
  //  in full mode was the old behaviour and it made `limit` look like it affected a view it cannot.
  useEffect(() => {
    if (!ready || mode !== "traversal") return;
    setBusy(true); setNotice(null); setSelected(null);
    api.graph(traversal, TRAVERSAL_LIMIT).then(setPayload)
       .catch((e) => setNotice({ text: String(e), tone: "error" }))
       .finally(() => setBusy(false));
  }, [mode, traversal, ready]);

  //  id → node, so the evidence drawer can colour its entity badges by class and offer the CURIE
  //  lookup. `RawLink.source`/`target` are bare display NAMES; the class and the CURIE live on the
  //  node, and the drawer has no other way to reach them.

  //   Every loaded payload, not just the overview. This read `full?.nodes`
  //  alone, so an edge clicked in ENTITY-FOCUS or CAUSAL-PATH mode resolved to nothing and the
  //  drawer rendered `UNKNOWN` over `no identifier` for BOTH endpoints — on the one panel whose
  //  entire job is to show what an entity is and which registry id it carries. The overview is not
  //  fetched in those modes, so the map it was built from was empty.

  //  Found by shooting the paper's evidence-receipt panel from the ego view: the screenshot said
  //  `butyrate · no identifier`, which is the opposite of what this application claims about
  //  itself. Overview LAST so its node wins a collision — it is the canonical, unbounded payload;
  //  the ego and path payloads are server-bounded projections of the same nodes.
  const nodeById = useMemo(() => {
    const m = new Map<string, FullNode>();
    for (const n of (ego?.nodes ?? []) as FullNode[]) m.set(n.id, n);
    for (const n of (pathPayload?.nodes ?? []) as FullNode[]) m.set(n.id, n);
    for (const n of full?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [full, ego, pathPayload]);

  /*
   * Per-class counts of the LOADED overview payload, so the legend can say what it is hiding.
   *  The legend was reporting a filtered slice under the heading "What's on the map".
   * The default tier is `mechanistic`, and Measured on this graph the Outcome-bearing lanes are
   * entirely associational — Pathway→Outcome 18,434 links / 0 mechanistic, Metabolite→Outcome
   * 12,986 / 0, Receptor→Outcome 10,457 / 0. So an Outcome node survives the default filter only
   * if it happens to carry a mechanistic edge, and almost none do: the sidebar read
   * **`Outcome 6`** while the served graph holds **3,475**.
   * A 579x understatement is bad on any class. On THIS one it is the worst possible: the outcome
   * is the thing a clinician came to look up, and "6" under a heading that reads as a description
   * of the graph is not a small imprecision, it is a false answer to the first question they ask.
   * Same failure the paper's figure caption already handles for its header chips — the app never
   * did.

*/
  const loadedClasses = useMemo(() => {
    const m = new Map<string, number>();
    for (const n of (mode === "ego" ? ego?.nodes : full?.nodes) ?? []) {
      const c = n.node_class;
      if (c) m.set(c, (m.get(c) ?? 0) + 1);
    }
    return m;
  }, [full, ego, mode]);

  const lanes = useMemo(() => full ? [...new Set(full.links.map((l) => l.lane))].sort() : [], [full]);
  //   Lane counts are computed under the current tier, and that is the whole point.

  //  The lane filter was reported as "not working". It works — selecting Microbe->Metabolite takes
  //  20,097 links to 11,295, exactly that lane's size. What actually happens is a SILENT COLLISION
  //  with the tier filter: 7 of 12 lanes contain ZERO mechanistic edges, so under the default
  //  tier=mechanistic they render an empty canvas that is indistinguishable from a broken control.
  //  Measured: Pathway->Outcome 18,434 links / 0 mechanistic · Metabolite->Outcome 12,986 / 0 ·
  //  Microbe->Enzyme 11,074 / 0 · Receptor->Outcome 10,457 / 0 · Cytokine->Outcome 7,891 / 0.

  //  Showing the count the CURRENT tier would yield makes the collision visible in the dropdown
  //  itself, before the click — the user sees "Pathway->Outcome (0 under mechanistic)" and changes
  //  tier, instead of concluding the app is broken.
  const laneCounts = useMemo(() => {
    const m = new Map<string, number>();
    if (!full) return m;
    for (const l of full.links) {
      if (filters.tier !== "all" && l.tier !== filters.tier) continue;
      m.set(l.lane, (m.get(l.lane) ?? 0) + 1);
    }
    return m;
  }, [full, filters.tier]);
  const msTags = useMemo(() => {
    if (!full) return [];
    const s = new Set<string>();
    for (const l of full.links) for (const t of l.model_systems ?? []) if (t && t !== "N/A") s.add(t);
    return [...s].sort();
  }, [full]);

  //  ids actually RENDERED, so search can say "not in this view" instead of focusing on nothing.
  const visibleIds = useMemo(() => {
    if (mode !== "full" || !full) return new Set<string>();
    const { tier, lane, ms, minDeg } = filters;
    const deg = new Map<string, number>();
    for (const l of full.links) {
      if (tier !== "all" && l.tier !== tier) continue;
      if (lane !== "all" && l.lane !== lane) continue;
      if (ms !== "all" && !(l.model_systems ?? []).includes(ms)) continue;
      const a = l.source as unknown as string, b = l.target as unknown as string;
      const sa = typeof a === "object" ? (a as any).id : a;
      const sb = typeof b === "object" ? (b as any).id : b;
      deg.set(sa, (deg.get(sa) ?? 0) + 1);
      deg.set(sb, (deg.get(sb) ?? 0) + 1);
    }
    const out = new Set<string>();
    for (const [id, dg] of deg) if (dg >= minDeg) out.add(id);
    return out;
  }, [full, filters, mode]);

  /*
* ids rendered in the ego view, so search can label a hit that is real but outside it.
*/
  const egoIds = useMemo(() => new Set((ego?.nodes ?? []).map((n) => n.id)), [ego]);

  /*
   *  Memoised, and that is a bug fix, not a tidy-up. "settling layout" NEVER FINISHED.
   * FullGraph does `useEffect(() => setSettled(false), [filters])` and rebuilds its render graph on
   * `[payload, filters]`. Passing `filters={{ ...filters, tier: "all", ... }}` INLINE minted a new
   * object identity on every render, so: render → new filters object → setSettled(false) →
   * re-render → new object → forever. The force simulation was restarted on every frame and
   * `onEngineStop` could never fire, so the chip span.
   * This is the ordinary React identity trap, and the reason it bit HERE is that both new views
   * (traversal and ego) needed the canvas defaults neutralised, which is exactly the situation that
   * tempts an inline literal. Both views share one object because they want the same thing:
   * the server already bounded the result, so the client must not filter it again.

*/
  const serverBoundedFilters = useMemo(
    () => ({
      ...filters,
      ...(walkthroughActive ? { lane: "all", ms: "all" } : {}),
      tier: "all" as const, minDeg: 1, minSupport: 1,
    }), [filters, walkthroughActive]);

  /*
   * TRAVERSAL → the full-graph renderer.
   *  Why this adapter exists rather than a second renderer. Traversal used `SpineGraph`
   * (react-force-graph-3d) while full and ego use `FullGraph` (instanced batched scene). Two
   * renderers meant two interaction models for no reason a user could see: in traversal a node
   * click did NOTHING — no entity card, no focus — because `SpineGraph` was only ever wired for
   * link selection. A traversal is a different QUESTION, not a different kind of graph, so it
   * gets the same canvas and only its CONTENT differs.
   * The backend now emits `node_class`, `degree`, `tier` and `lane` on this payload for exactly
   * this reason; before that it sent {id, grounding} and the client had to guess the class from
   * the CURIE prefix, which silently collapsed Cytokine and Transporter into Receptor.

*/
  const traversalPayload = useMemo(() => {
    if (!payload) return null;
    const links = dedupeLinks(payload.links) as unknown as FullLink[];
    const mech = links.filter((l) => l.tier === "mechanistic").length;
    return {
      nodes: payload.nodes as unknown as FullNode[],
      links,
      meta: {
        nodes: payload.nodes.length, links: links.length,
        mechanistic: mech, association: links.length - mech,
        papers_excluded: true,
        //  Kept truthful when the sidebar control was removed: this sentence used to say the path
        //  limit "is set in the sidebar", which stopped being true the moment TRAVERSAL_LIMIT became
        //  a constant. Prose that describes a control outlives the control unless it moves with it.
        note: payload.public_bounds?.note ?? `One bounded traversal, not the whole graph — the chain is chosen in the sidebar and `
            + `the query is capped at ${TRAVERSAL_LIMIT.toLocaleString()} paths (?plimit= to change).`,
      },
    };
  }, [payload]);

  const uniqLinks = payload ? dedupeLinks(payload.links).length : 0;
  const current = traversals.find((t) => t.id === traversal);
  const emptyReason =
    mode === "traversal" && !busy && payload && payload.nodes.length === 0
      ? current?.empty_reason ?? "This traversal returned no paths on the current served graph."
      : null;

  const statNodes = (mode === "full" || pathActive) ? (shown?.nodes ?? full?.meta.nodes)
                  : mode === "ego" ? ego?.meta.nodes
                  : payload?.nodes.length;
  const statLinks = (mode === "full" || pathActive) ? (shown?.links ?? full?.meta.links)
                  : mode === "ego" ? ego?.meta.links
                  : uniqLinks;

  //  ── THE GATE ─────────────────────────────────────────────────────────────────────────────────
  //  Three states, and the middle one matters: `me === null` is "still asking", not "signed out".
  //  Rendering the sign-in screen during that round trip would flash a login wall at an
  //  already-signed-in user on every single reload.
  if (me === null) {
    return (
      <div style={{ position: "fixed", inset: 0, display: "grid", placeItems: "center",
                    background: "var(--bg)" }}>
        <span className="spin" />
      </div>
    );
  }
  if (!IS_PUBLIC && me.configured && !me.signed_in && clientId && SignInGate) {
    return <Suspense fallback={<span className="spin" />}><SignInGate clientId={clientId} onSignedIn={setMe} /></Suspense>;
  }
  /*
   *  The cloudflare arm of the same gate, and without it this branch falls through.
   * Under Access there is no `clientId`, so the condition above is false and the app used to render
   * in full — while `_require_sign_in` 401s every `/api/` call behind it. The user sees a complete
   * UI, an empty canvas and a stream of failed requests, which reads as "the graph is broken"
   * rather than "you are not authenticated". That is the exact locked-out state that made
   * "just hide the Google button" the wrong fix.
   * There is deliberately NO sign-in control here — Access authenticates before this bundle is
   * served, so there is no credential this screen could collect.
   *  But the escape hatch is the edge logout, not a reload, and the prose here used to say the
   * OPPOSITE. It read "a reload re-challenges at the edge and is the only correct action". That is
   * false whenever the browser holds a `CF_Authorization` cookie the EDGE still accepts but this
   * ORIGIN rejects: the reload re-sends the same cookie, Access waves it through without a
   * challenge, `cf_access.verify()` returns None again, and the user is pinned on this screen with
   * the only button unable to move them. Cmd+Shift+R does not help either — a cache bypass does not
   * clear a cookie.
   * That state was REACHED, 2026-08-18, and named its own cause: every incognito window worked
   * `CF_ACCESS_AUD` unchanged, so a session minted before the rename still carries a valid
   * signature and a matching `aud` but the OLD `iss`, which `cf_access.py` compares by strict
   * equality. Access sessions last 24 h, so the whole warm-browser population was locked out of an
   * origin that was configured correctly.
   * `logout_url` clears the edge session, which is what forces a genuine re-challenge. It is the
   * same navigation `AuthButton.signOut` performs, and it was unreachable from here because that
   * button lives in the app header this early return never renders.

*/
  if (!IS_PUBLIC && me.configured && !me.signed_in && authCfg?.provider === "cloudflare") {
    return (
      <div style={{ position: "fixed", inset: 0, display: "grid", placeItems: "center",
                    background: "var(--bg)", color: "var(--ink)", padding: "var(--s5)" }}>
        <div className="card fade-in" style={{ maxWidth: 520, padding: "var(--s5)" }}>
          <div className="lbl" style={{ color: "var(--warn)" }}>No Cloudflare Access session</div>
          <p className="muted" style={{ marginTop: "var(--s2)" }}>
            This deployment verifies your identity at the edge, before the app loads — there is no
            separate sign-in here. No valid Access session was found on this request.
          </p>
          <p className="dim" style={{ fontSize: "var(--fs-sm)" }}>
            The session may have expired, or been issued before a change to the Access configuration,
            or this origin may have been reached without passing through Cloudflare. Signing out
            clears the edge session and forces a fresh challenge; a reload on its own re-sends the
            same session and lands back here.
          </p>
          <div style={{ display: "flex", gap: "var(--s2)", flexWrap: "wrap" }}>
            <button className="btn"
                    onClick={() => window.location.assign(
                      authCfg.logout_url || "/cdn-cgi/access/logout")}>
              Sign out and sign in again
            </button>
            <button className="btn" onClick={() => window.location.reload()}>Reload</button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div style={{ position: "fixed", inset: 0, display: "flex", flexDirection: "column",
                  background: "var(--bg)", color: "var(--ink)" }}>
      {/*
 ── header: identity, counts, theme. Nothing else. ───────────────────────────────
*/}
      {/*
  The row wraps rather than overlaps, and that is the deliberate failure mode.
        * With a focus chip present the header's content genuinely exceeds a 1280px viewport —
        * identity + three stat chips + search + chip + five nav controls — so SOMETHING has to
        * give. The options are: let a button's text wrap (the reported bug), let items overlap
        * (measured after the first fix: the search field drew on top of "Ask the map"), drop
        * controls at breakpoints (hides function silently), or wrap the row.
        * Wrapping is the only one that loses nothing. `rowGap` keeps the second line legible, and
        * `alignItems: center` still governs within each line. On a wide viewport this changes
        * nothing at all — the row simply never needed to wrap.
*/}
      <header className="app-header" style={{
        display: "flex", alignItems: "center", flexWrap: "wrap",
        gap: compactViewport ? "var(--s2)" : "var(--s4)", rowGap: "var(--s2)",
        padding: "var(--s2) var(--s4)", borderBottom: "1px solid var(--line)",
        background: "var(--panel)", flex: "0 0 auto",
      }}>
        <button className="btn" onClick={() => setSidebar(!sidebar)}
                aria-label={sidebar ? "Hide controls" : "Show controls"}
                title={sidebar ? "Hide controls" : "Show controls"}
                style={{ padding: "5px 9px" }}>
          {/*
 CSS chevron — an icon should be drawn, not borrowed from the maths block.
*/}
          <span aria-hidden="true" style={{
            display: "inline-block", width: 7, height: 7,
            borderLeft: "1.5px solid currentColor", borderBottom: "1.5px solid currentColor",
            transition: "transform var(--dur) var(--ease)",
            transform: sidebar ? "rotate(45deg)" : "rotate(-135deg)",
          }} />
        </button>
        <div style={{ fontSize: "var(--fs-lg)", fontWeight: 650, letterSpacing: "-.01em" }}>BiomeTrail</div>

        <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center", flexWrap: compactViewport ? "wrap" : "nowrap", minWidth: 0 }}>
          {/*
  These count what is drawn, and for two years they did not say so.
            * `/api/graph/full` returns the WHOLE spine — its own meta records
            * "there is no traversal and no limit" — so the loaded payload is 16,509 nodes and
            * 162,155 links. The default `tier=mechanistic` then draws 9,263 and 40,382 of them.
            * A bare "9,263 nodes" in the masthead is therefore read as the size of the graph,
            * and it is 44% of it. The manuscript's figure caption already has to spend two
            * sentences undoing this exact confusion; the application should not create it.
            * Rendered as `drawn / loaded` ONLY when they differ, so an unfiltered view stays
            * clean and the slash itself carries the signal that something is being withheld.
*/}
          <span className="chip" title={
            mode === "full" && statNodes != null && full && statNodes < full.meta.nodes
              ? `${statNodes.toLocaleString()} drawn of ${full.meta.nodes.toLocaleString()} in the `
                + `loaded graph — the rest are filtered out by the current view`
              : "entities currently drawn"}>
            {statNodes != null ? statNodes.toLocaleString() : "—"}
            {mode === "full" && statNodes != null && full && statNodes < full.meta.nodes && (
              <span style={{ opacity: 0.5 }}>{" / "}{full.meta.nodes.toLocaleString()}</span>
            )}{" "}nodes
          </span>
          <span className="chip" title={
            mode === "full" && statLinks != null && full && statLinks < full.meta.links
              ? `${statLinks.toLocaleString()} matching of ${full.meta.links.toLocaleString()} in the `
                + `loaded graph (${full.meta.mechanistic.toLocaleString()} mechanistic, `
                + `${full.meta.association.toLocaleString()} association)`
              : "relationships matching the current view and filters; Atlas connection controls determine which are drawn"}>
            {statLinks != null ? statLinks.toLocaleString() : "—"}
            {mode === "full" && statLinks != null && full && statLinks < full.meta.links && (
              <span style={{ opacity: 0.5 }}>{" / "}{full.meta.links.toLocaleString()}</span>
            )}{" "}edges
          </span>
          {/*
 Names the reason in one word, right where the ratio is, and reverses it in one click.
            * Without it the ratio states a fact and offers no way to act on it.
*/}
          {mode === "full" && filters.tier !== "all" && full && (
            <button className="chip fade-in" title="Draw every link, mechanism and association"
                    onClick={() => setFilters({ ...filters, tier: "all" })}
                    style={{ cursor: "pointer", borderColor: "var(--warn)", color: "var(--warn)" }}>
              show all
            </button>
          )}
          {busy && <span className="spin" />}
          {/*
  The support default must announce itself. It hides 66.8% of edges, so without this
              chip the view is indistinguishable from a graph that simply lacks that data. One
              click restores everything.
*/}
          {mode === "full" && (filters.minSupport ?? 1) > 1 && (
            <span className="chip fade-in" style={{ gap: "var(--s2)" }}
                  title={`Showing only edges corroborated by at least ${filters.minSupport} papers. `
                       + `66.8% of served edges rest on a single paper; hiding them is what makes `
                       + `the full graph readable. Click "all" to render every edge.`}>
              ≥{filters.minSupport} papers
              <button className="btn" style={{ padding: "0 6px", lineHeight: 1.2 }}
                      onClick={() => setFilters({ ...filters, minSupport: 1 })}>all</button>
            </span>
          )}
        </div>

        {(mode === "full" || mode === "ego") && (
          <div style={{ marginLeft: "var(--s3)", minWidth: 0, flexShrink: 2 }}>
            {/*
 The search field shrinks TWICE as readily as the focus chip (flexShrink 2 vs 1).
                It has a placeholder that degrades gracefully; the chip carries an entity name that
                is meaningless once truncated to nothing. Without this the chip collapsed to
                "focused: x" — technically not wrapping, and useless.
*/}
            {/*
 In ego mode the search box is the SEED PICKER, not a focus control — picking an
                entity starts a new neighbourhood rather than panning to a node that may not be
                rendered. Same component, different job, because "find me an entity" is the same
                user intent either way.
*/}
            <SearchBox
              visible={mode === "ego" ? egoIds : visibleIds}
              onPick={(id) => {
                setPanel(null);
                if (mode === "ego") { setEgoSeeds([id]); setFocusId(null); }
                else setFocusId(id);
              }} />
          </div>
        )}
        {focusId && (
          /*
  The focus chip must yield, not push (operator-reported).
           * It is the only header item whose width is DATA — an entity name can be
           * "peptostreptococcaceae bacterium oral taxon 113". With no shrink allowance it claimed
           * whatever width it wanted and the right-hand nav absorbed the deficit, so "Ask the map"
           * wrapped to three lines and the masthead grew to fit it.
           * `minWidth: 0` is the load-bearing part: a flex item's default `min-width: auto` refuses
           * to shrink below its content, which is why `overflow: hidden` alone does nothing here.
           * With it the chip truncates and everything else keeps its natural size.
*/
          <span className="chip fade-in" style={{
            gap: "var(--s2)", flexShrink: 1,
            /*
 A floor, because a chip that truncates to "focused: x" has yielded everything and
               communicated nothing. 168px shows roughly 18 characters of a name plus the control.
*/
            /*
 A FLOOR, and it must be `minWidth` — `flexBasis` does not create one, which the
               first attempt proved: the chip shrank to 28px at 1180px wide while still reporting
               its full text in the DOM. ~18 characters of a name plus the clear control.
*/
            minWidth: 152, maxWidth: "min(22vw, 250px)", overflow: "hidden", whiteSpace: "nowrap",
          }}>
            focused:{" "}
            <strong title={focusId} style={{ overflow: "hidden", textOverflow: "ellipsis",
                                             whiteSpace: "nowrap", minWidth: 0 }}>{api.displayName(focusId)}</strong>
            <button className="btn" style={{ padding: "0 6px", lineHeight: 1.2,
                                             flex: "0 0 auto" }}
                    onClick={() => setFocusId(null)} aria-label="Clear focus">×</button>
          </span>
        )}

        {/*
 Right-hand group. "Copy link" was removed 2026-08-07 — the view is still fully encoded
            in the URL by the effect above, so it is copied from the address bar, and this slot now
            belongs to sign-in.
*/}
        {/*
 Fixed chrome: these labels are constants, so they should never be the thing that gives
          * when something else grows. `flexShrink: 0` + `nowrap` makes the focus chip above the
          * only elastic item in the row, which is the correct place for the elasticity to live.
*/}
        <div className="header-actions" style={{ marginLeft: compactViewport ? 0 : "auto", display: "flex", alignItems: "center",
                      gap: "var(--s2)", flexShrink: compactViewport ? 1 : 0, whiteSpace: "nowrap",
                      flexWrap: compactViewport ? "wrap" : "nowrap", maxWidth: "100%" }}>
          {/*
              Both open a full-bleed overlay that REPLACES the canvas; nothing in the sidebar does
              that, every other control there narrows what is drawn. Living here also makes them
              reachable with the sidebar collapsed, which they were not before.
*/}
          {IS_PUBLIC && <button ref={walkthroughOpener} className="btn" title={WALKTHROUGH_TITLE}
                                onClick={openWalkthrough}>Walkthrough</button>}
          {ASK_ENABLED && <button className="btn" onClick={() => { setPanel("ask"); setPicked(null); setSelected(null); }}
                  aria-pressed={panel === "ask"}
                  title="Ask in plain language — every step comes back with the paper it came from">
            Ask the map
          </button>}
          <button className="btn" onClick={() => { setPanel("about"); setPicked(null); setSelected(null); }}
                  aria-pressed={panel === "about"}
                  title="What this is, how to read it, and what it cannot do">
            About
          </button>
          {<button className="btn" onClick={() => setPanel("dashboard")}
                  aria-pressed={panel === "dashboard"}
                  title="Profile whatever slice is loaded — follows the filters at left">
            Breakdown
          </button>}
          <span aria-hidden="true" style={{ width: 1, height: 18, background: "var(--line)" }} />
          {!IS_PUBLIC && AuthButton && <Suspense fallback={null}><AuthButton /></Suspense>}
          <button className="btn" onClick={() => setDark(!dark)}
                  title={dark ? "Switch to light" : "Switch to dark"}>
            {dark ? "Light" : "Dark"}
          </button>
          <button className="btn" onClick={() => setGuide(true)} aria-label="Open the guide"
                  title="What BiomeTrail is and where to start"
                  style={{ width: 28, height: 28, padding: 0, borderRadius: "50%", fontWeight: 650 }}>?</button>
        </div>
      </header>
      {guide && (
        <Onboarding
          quoted={IS_PUBLIC ? quotedShare(api.publicMetadata()?.permissions) : null}
          askLabel={IS_PUBLIC ? "Custom question with your own Gemini key" : "Ask the map in plain language"}
          onClose={closeGuide}
          onWalkthrough={IS_PUBLIC ? openWalkthrough : undefined}
          onExplorePath={() => {
            closeGuide(); setPanel(null); setPicked(null); setSelected(null);
            setMode("traversal"); setPathStart("butyrate"); setPathEnd("colitis");
          }}
          onAsk={ASK_ENABLED ? () => {
            closeGuide(); setPicked(null); setSelected(null);
            patchAskSession({ tab: "ask", nlQ: "Which probiotic strains in this graph are linked to metabolic health, through which metabolites, and under what conditions?" });
            setPanel("ask");
          } : undefined} />
      )}

      <div style={{ position: "relative", flex: 1, minHeight: 0, display: "flex",
                    flexDirection: walkthroughStep !== null && compactViewport ? "column" : "row" }}>
        {compactViewport && sidebar && walkthroughStep === null && <button aria-label="Close controls" className="sidebar-backdrop" onClick={() => setSidebar(false)} />}
        <Sidebar
          open={sidebar && walkthroughStep === null} overlay={compactViewport} mode={mode} setMode={setMode}
          onOpenAbout={() => setPanel("about")}
          traversals={traversals} traversal={traversal} setTraversal={setTraversal}
          filters={filters} setFilters={setFilters}
          lanes={lanes} laneCounts={laneCounts} msTags={msTags}
          counts={full ? { all: full.meta.links, mechanistic: full.meta.mechanistic,
                           association: full.meta.association } : null}
          presentClasses={shown?.byClass ?? new Map()}
          loadedClasses={loadedClasses}
          presentEdgeTypes={shown?.byEdgeType ?? new Map()}
          exportHref={IS_PUBLIC ? "" : api.exportUrl(filters.tier, filters.lane, filters.ms)}
          allowCausalPath maxSeeds={8} displayName={api.displayName}
          /*
  The ask button still clears the other two surfaces — it moved to the header, the
             exclusion did not move with it by itself. `picked` (entity card) and `selected`
             (relation drawer) each already clear the other, but neither was cleared by the Ask
             panel, and EntityCard sits at zIndex 30 against Ask's 20, so a card opened earlier
             floated ON TOP of the answer. Three surfaces competing for one canvas needs all three
             edges of the exclusion. See the header button.
*/
          pathStart={pathStart} pathEnd={pathEnd}
          setPathStart={setPathStart} setPathEnd={setPathEnd}
          pathHops={pathHops} setPathHops={setPathHops}
          pathSkipDirect={pathSkipDirect} setPathSkipDirect={setPathSkipDirect}
          pathResult={pathResult} entityNames={entityNames}
          egoSeeds={egoSeeds} setEgoSeeds={setEgoSeeds}
          egoDepth={egoDepth} setEgoDepth={setEgoDepth}
          egoMeta={ego ? { truncated: ego.meta.truncated, unresolved: ego.meta.unresolved,
                           bounds: ego.meta.bounds } : null}
        />

        {walkthroughStep !== null && (
          <RoseburiaWalkthrough step={walkthroughStep} compact={compactViewport}
            onStep={goToWalkthroughStep} onEvidence={openWalkthroughEvidence} onExit={leaveWalkthrough} />
        )}
        <main ref={canvasRef as any}
              style={{ position: "relative", flex: 1, minWidth: 0, minHeight: 0, background: "var(--canvas)" }}>
          {/*
 ── NOTICE ──────────────────────────────────────────────────────────────────────
            * Dismissible ALWAYS, self-expiring when it carries a `ttl` — see the `Notice` note at
            * the top of this file for the two-kinds-one-channel bug that forced both.
            * `aria-live="polite"` because a message that appears without focus moving is invisible
            * to a screen reader otherwise; `polite` rather than `assertive` since none of these
            * interrupt a task in progress.
*/}
          {notice && (
            <div className="card fade-in" role="status" aria-live="polite" style={{
              position: "absolute", zIndex: 30, left: "var(--s4)", top: "var(--s4)",
              maxWidth: 420, overflow: "hidden",
              display: "flex", alignItems: "flex-start", gap: "var(--s3)",
              padding: "var(--s2) var(--s3)",
              borderColor: notice.tone === "error" ? "var(--neg)" : "var(--warn)",
              color: notice.tone === "error" ? "var(--neg)" : "var(--warn)",
            }}>
              <span style={{ fontSize: "var(--fs-sm)", lineHeight: 1.5 }}>{notice.text}</span>
              <button className="btn" onClick={() => setNotice(null)}
                      aria-label="Dismiss this message" title="Dismiss"
                      style={{ marginLeft: "auto", padding: "0 7px", lineHeight: 1.4,
                               flex: "0 0 auto" }}>×</button>
              {/*
  The countdown is drawn, because a message that vanishes on its own with no
                * warning reads as a glitch — the user is left unsure whether they missed
                * something. A draining bar makes "this is leaving" a stated fact. Purely
                * decorative, so it is hidden from the accessibility tree; the text above is the
                * message.
*/}
              {notice.ttl && (
                <span aria-hidden="true" style={{
                  position: "absolute", left: 0, right: 0, bottom: 0, height: 2,
                  background: "currentColor", opacity: .55, transformOrigin: "left",
                  animation: `ttlbar ${notice.ttl}ms linear forwards`,
                }} />
              )}
            </div>
          )}

          {mode === "full"
            ? (fullErr
                ? <div style={{ padding: "var(--s5)", color: "var(--neg)" }}>Full-graph load failed: {fullErr}</div>
                : full
                  ? (box.w > 0
                      ? <FullGraph displayName={api.displayName} key="view:overview" payload={full} filters={filters} dark={dark}
                                   /*
 DEV-only handle: the verification harness re-requests the SAME
                                      evidence from the API and compares it byte-for-byte with what
                                      the drawer rendered. Without the picked endpoints it would
                                      have nothing to compare against. Stripped from prod builds.
*/
                                   onPickLink={(l) => {
                                     if ((import.meta as any).env?.DEV) (window as any).__lastPickedLink = l;
                                     setPicked(null);        //  see the mutual-exclusion note below
                                     setSelected(l);
                                   }}
                                   onStats={setShown}
                                   /*
 Clicking a node opens its SUMMARY CARD in-app; the registry
                                      link is rendered inside it. A node with no grounding still
                                      gets a card — only the link is withheld, exact-match-or-null.
*/
                                   /*
 `FullNode.id` IS the display name — the payload carries no
                                      separate `name` field (see lib/curie.ts: "id is a bare
                                      display name"). The card prefers `curie` when present, which
                                      is what disambiguates `vibrio cholerae` Microbe-vs-Outcome.
*/
                                   onPickNode={(n) => { setSelected(null); setPicked({ name: n.id, curie: n.grounding ?? null }); }}
                                   pickedId={picked?.name ?? (selected ? undefined : null)}
                                   width={box.w} height={box.h} onResetFocus={resetGraphFocus} focusId={focusId && api.viewId(focusId)}
                                   highlightIds={highlight} />
                      : null)
                  /*
 a loading state that is not a blank canvas
*/
                  : <div style={{ padding: "var(--s5)", maxWidth: 460 }}>
                      <div className="skel" style={{ height: 15, width: 210, marginBottom: "var(--s3)" }} />
                      <div className="skel" style={{ height: 210, marginBottom: "var(--s3)" }} />
                      <p className="dim" style={{ margin: 0, fontSize: "var(--fs-sm)" }}>
                        {IS_PUBLIC ? "Loading BiomeTrail…" : "Loading the whole graph — one fetch, about 6.7 MB, then cached."}
                      </p>
                    </div>)
            : mode === "ego"
              ? (egoErr
                  ? <div style={{ padding: "var(--s5)", color: "var(--neg)" }}>Ego load failed: {egoErr}</div>
                  : !egoSeeds.length
                    /*
 An empty ego view is a STATE, not a failure, and it says which control fills
                       it. A blank canvas with no explanation is the single most common way this
                       app has read as broken.
*/
                    ? <div style={{ display: "flex", alignItems: "center", justifyContent: "center",
                                    height: "100%", padding: "var(--s5)" }}>
                        <div className="card fade-in" style={{ maxWidth: 520, padding: "var(--s5)" }}>
                          <div className="lbl">Pick a starting entity</div>
                          <p className="muted" style={{ marginTop: "var(--s2)" }}>
                            An ego network starts somewhere. Search for an entity in the header —
                            <em> butyrate</em>, <em>lipopolysaccharide</em>, <em>toll-like receptor 4</em>
                            {" "}— and this view shows what it touches.
                          </p>
                          <p className="dim" style={{ marginBottom: 0, fontSize: "var(--fs-sm)" }}>
                            Then click a node to add it as a starting entity and explore its neighbours.
                          </p>
                        </div>
                      </div>
                    : ego
                      ? (box.w > 0
                          ? <FullGraph displayName={api.displayName}
                              key="view:entity-focus"
                              payload={ego}
                              /*
 Tier and degree are neutralised here on purpose: the SERVER already
                                 bounded this view by support, and re-applying the canvas defaults
                                 (tier=mechanistic, which drops every association edge) would hide
                                 most of a neighbourhood the user explicitly asked to see.
*/
                              filters={serverBoundedFilters}
                              dark={dark}
                              onPickLink={(l) => { setWalkthroughSource(null); setPicked(null); setSelected(l); }}
                              onStats={setShown}
                              /*
 THE EXPANSION. Clicking a node in ego mode appends it as a seed
                                 rather than opening its card — that is the interaction this view
                                 exists for. Re-clicking an existing seed is a no-op, not a
                                 duplicate.
*/
                              onPickNode={(n) => {
                                setWalkthroughSource(null);
                                setSelected(null);
                                setEgoSeeds(egoSeeds.includes(n.id) ? egoSeeds : [...egoSeeds, n.id].slice(-8));
                              }}
                              width={box.w} height={box.h} onResetFocus={resetGraphFocus} focusId={focusId}
                              /*
 Ask's "Focus in 3D" now lands HERE, so this canvas has to carry
                                 the highlight channel — otherwise the answer's entities would be
                                 seeded but never lit, and the button would look like it only
                                 changed the view.
*/
                              highlightIds={highlight} />
                          : null)
                      : <div style={{ padding: "var(--s5)", maxWidth: 460 }}>
                          <div className="skel" style={{ height: 15, width: 210, marginBottom: "var(--s3)" }} />
                          <div className="skel" style={{ height: 210 }} />
                        </div>)
            : (pathActive && pathPayload && box.w > 0)
              /*
  A live path renders the **WHOLE MAP**, not the traversal payload, and the reason
                 against something — highlighting a route inside a payload that contains nothing but
                 that route would dim an empty background and communicate nothing. Showing the
                 route lit inside all 162,159 edges is what makes "this bypasses the mechanism" or
                 "this goes through three layers" legible at a glance.
                 `serverBoundedFilters` (tier=all, no degree/support floor) is reused deliberately:
                 the search ran over the unfiltered graph, so the canvas must not be narrower than
                 the answer, or hops would be missing from a route we just said exists.
*/
              ? <FullGraph displayName={api.displayName}
                  /*
                   *  The key is the fix for a collapsed layout, and the mechanism is React
                   * reconciliation rather than anything in the renderer.
                   * This branch and the traversal branch below occupy the SAME position in the same
                   * conditional chain, so when a route resolves React does not mount a new
                   * component — it reuses the existing one and swaps `payload` from the 512-node
                   * traversal graph to the 16,509-node whole graph. `nodeCache`, `batchRef` and the
                   * running simulation all survive that swap, so the full graph inherits the tiny
                   * coordinates the traversal had settled into.
                   * Measured when it happened: every layer came back at p50 155 / max 254 against a
                   * PLANE_RADIUS of 2,700 — and IDENTICAL across layers, which is the tell, since
                   * the trap sizes each layer by sqrt(n) and could never produce one radius for
                   * all eight. The canvas rendered as a blank frame because the whole graph was a
                   * speck. Forces were confirmed applied (`__forceState.applied === true`), which
                   * is what ruled out the obvious suspect and pointed here.
                   * A distinct key per view kind makes the switch a real mount, with a fresh cache
                   * and a simulation seeded from scratch.

*/
                  key="view:causal-path"
                  payload={pathPayload ?? full}
                  filters={serverBoundedFilters}
                  dark={dark}
                  onPickLink={(l) => { setPicked(null); setSelected(l); }}
                  onStats={setShown}
                  onPickNode={(n) => { setSelected(null); setPicked({ name: n.id, curie: n.grounding ?? null }); }}
                  width={box.w} height={box.h} onResetFocus={resetGraphFocus} focusId={focusId && api.viewId(focusId)}
                  highlightIds={highlight} />
            : emptyReason
              ? <div style={{ display: "flex", alignItems: "center", justifyContent: "center",
                              height: "100%", padding: "var(--s5)" }}>
                  <div className="card fade-in" style={{ maxWidth: 560, padding: "var(--s5)" }}>
                    <div className="lbl" style={{ color: "var(--warn)" }}>
                      No edges — and that is the expected result
                    </div>
                    <p className="muted" style={{ marginTop: "var(--s2)" }}>{emptyReason}</p>
                    <p className="dim" style={{ marginBottom: 0, fontSize: "var(--fs-sm)" }}>
                      This is an empty lane, not a failed query. Switch to the full graph, or pick
                      the densest metabolite hubs to see populated lanes.
                    </p>
                  </div>
                </div>
              : traversalPayload && box.w > 0
                ? <FullGraph displayName={api.displayName}
                    key="view:named-chain"
                    payload={traversalPayload}
                    /*
 Neutralised for the same reason as ego: the traversal was already bounded
                       SERVER-side by its own Cypher, and re-applying the canvas defaults
                       (tier=mechanistic) would empty any association-only chain — microbe_outcome
                       is 100% association, so the default would render a blank canvas that reads
                       as a broken control. This is the "silent collision" the lane-count comment
                       above documents, and it is why the filters are scoped to the full view.
*/
                    filters={serverBoundedFilters}
                    dark={dark}
                    onPickLink={(l) => { setPicked(null); setSelected(l); }}
                    onStats={setShown}
                    onPickNode={(n) => { setSelected(null); setPicked({ name: n.id, curie: n.grounding ?? null }); }}
                    width={box.w} height={box.h} onResetFocus={resetGraphFocus} focusId={focusId} />
                : null}

          {/*
 ── HIGHLIGHT BANNER ────────────────────────────────────────────────────────────
            *  A dimmed graph must say why it is dimmed, and must be escapable from the canvas.
            * A user who lands on a shared link, or who clicks "Focus in 3D" and then scrolls the
            * sidebar away, sees 78% of the graph faded with no on-screen explanation and no
            * control — indistinguishable from a rendering fault. This is the one piece of chrome
            * that earns permanent space while a highlight is live, and it disappears with it.
            *  Centred on the visible canvas, not on the window (operator, 2026-08-23). The banner
            * was `left: 50%` + `translateX(-50%)`, which centres it on the FULL container — and the
            * container extends underneath the docked Ask and Dashboard panels. The banner therefore
            * slid under whichever panel was open and lost its right end, taking the "show all"
            * button with it: the escape hatch this element exists to provide was the first thing
            * clipped, and it got worse the wider the user dragged `--ask-w`. Spanning the strip the
            * user can actually see (`left: var(--s4)` → `right: rightInset`) and centring inside it
            * makes the position track the panel by construction rather than by a second constant.
            * `rightInset` is the SAME derivation the entity card and the evidence drawer read, so
            * the three cannot drift apart.
*/}
          {highlight && highlight.size > 0 && (
            <div style={{
              position: "absolute", zIndex: 12, top: "var(--s4)",
              left: "var(--s4)", right: rightInset,
              display: "flex", justifyContent: "center",
              /*
 The strip is a positioning frame spanning the whole canvas width; without this a
                 transparent band across the top would swallow camera drags meant for the graph.
                 The card re-enables pointer events for itself.
*/
              pointerEvents: "none",
              transition: "right var(--dur) var(--ease)",
            }}>
              <div className="card fade-in" style={{
                display: "flex", alignItems: "center", gap: "var(--s3)",
                padding: "var(--s2) var(--s3)", boxShadow: "var(--shadow)",
                pointerEvents: "auto", maxWidth: "100%", minWidth: 0,
              }}>
                <span style={{ width: 7, height: 7, borderRadius: 7, flex: "0 0 7px",
                               background: "var(--pos)" }} />
                {/*
 Truncate the PROSE, never the button. At a narrow inset something has to give,
                    and the sentence is recoverable by widening the canvas whereas a clipped
                    "show all" leaves the user stuck in a dimmed graph.
*/}
                <span style={{ fontSize: "var(--fs-sm)", minWidth: 0, overflow: "hidden",
                               textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {highlightNote ?? "Focused"}
                  <span className="dim"> · {highlight.size.toLocaleString()} entities lit</span>
                </span>
                <button className="btn" style={{ padding: "1px 8px", flex: "0 0 auto" }}
                        onClick={() => {
                          setHighlight(null);
                          setHighlightNote(null);
                          setPathStart(""); setPathEnd("");
                        }}>show all</button>
              </div>
            </div>
          )}

          <EvidenceDrawer key={walkthroughSource?.label ?? "explore"}
                          link={walkthroughSource?.link ?? selected} walkthroughSource={walkthroughSource}
                          onClose={() => { setWalkthroughSource(null); setSelected(null); }}
                          rightInset={rightInset}
                          lookup={(id) => nodeById.get(id)} />

          {/*
 Entity summary card — what a node IS, shown in the app.
            *  Mutually exclusive with the evidence drawer, and that is a layout FIX not a
            * preference: the drawer is `right/top/bottom, width 486` and this card is
            * `right/top, width 380`, so both open at once put the card ON TOP of the drawer and
            * EDGE's evidence versus a NODE's identity — so showing both is not even desirable.
            * Opening either now closes the other.
            * Clicking a node used to call `openCurie()` and nothing else, so the only way to learn
            * anything about an entity was to leave for identifiers.org. The registry link now lives
            * INSIDE the card instead of being the whole interaction.
*/}
          {picked && (
            /*
 When Ask is docked on the right, the card moves LEFT of it rather than over it.
               Clicking a graph node while reading an answer should add context beside the chain,
               not hide the thing you were reading.
*/
            <div style={{ position: "absolute",
                          right: rightInset,
                          top: "var(--s4)", width: 380, maxWidth: "calc(100% - var(--s4) * 2)",
                          maxHeight: "calc(100% - var(--s4) * 2)", overflow: "auto", zIndex: 30,
                          /*
 OPAQUE, not translucent. This card floats over a live 3D graph, so a
                             see-through panel put moving nodes behind the text and made a CURIE hard
                             to read at a glance. `--panel` is the solid surface token; the blur and
                             heavier shadow separate the card from the canvas without tinting it.
*/
                          background: "var(--panel)", border: "1px solid var(--line)",
                          backdropFilter: "blur(6px)",
                          borderRadius: 10, padding: "var(--s3)",
                          boxShadow: "0 10px 36px rgba(0,0,0,.45)" }}>
              <div style={{ display: "flex", justifyContent: "space-between",
                            alignItems: "center", marginBottom: "var(--s2)" }}>
                <span style={{ fontSize: 12, color: "var(--ink-2)" }}>entity</span>
                <button className="chip" onClick={() => setPicked(null)}>close</button>
              </div>
              <EntityCard name={picked.name} curie={picked.curie}
                          onPick={(n, c) => setPicked({ name: n, curie: c })} />
            </div>
          )}
          {ASK_ENABLED && panel === "ask" && QueryPanel && (
            <Suspense fallback={<span className="spin" />}><QueryPanel
              onClose={() => setPanel(null)}
              /*
               *  The names are resolved against the graph before they light anything, and the
               * unresolved ones are REPORTED rather than dropped. The ask layer's own contract is
               * that an unresolvable entity is a refusal and never a guess; a focus control that
               * quietly ignored the names it could not place would break that contract at the
               * presentation layer — the user would see 4 of 9 entities lit and have no way to know
               * the other 5 were not in the view rather than not in the answer.
               *  And it closes the panel, because it must. The ask panel is a full-height overlay
               * on the right of the canvas; lighting the graph behind it and leaving it open puts
               * the result where the user cannot see it, which reads as the button doing nothing.

*/
              onFocus3D={(names) => {
                //  The public map holds tokens, not names; the ego view this lands in is name-keyed
                //  and reports unresolved seeds itself, so every answer entity is passed through.
                const inGraph = new Set(full ? full.nodes.map((n) => n.id) : []);
                const hit = IS_PUBLIC ? names : names.filter((n) => inGraph.has(n));
                const missed = names.length - hit.length;
                if (!hit.length) {
                  setHighlightNote(null);
                  //  An EVENT, not a broken view: the click is already over, so it expires. This
                  //  branch returns BEFORE the `setPanel(null)` below — unchanged, and correct:
                  //  a refused focus should leave the answer the user is reading on screen.
                  setNotice({
                    text: "None of this answer's entities are in the loaded view — switch to "
                        + "Overview so the whole graph is loaded, then try again.",
                    tone: "warn", ttl: NOTICE_TTL,
                  });
                  return;
                }
                //   LANDS IN **ENTITY FOCUS**, not the overview (operator, 2026-08-17).
                //  Focusing into the whole 16,509-node map put the answer's handful of entities
                //  inside a graph that takes minutes to settle and is mostly irrelevant to the
                //  question. Entity Focus is the view that already means "start HERE and show what
                //  it touches" — it is server-bounded, it arrives quickly, and the answer's entities
                //  ARE the seeds. Seeding it with them makes the neighbourhood the answer's own.

                //   Seeds are capped at 8. `/api/graph/ego` bounds edges per seed, not seeds, so
                //  18 seeds at depth 1 fetches 18 neighbourhoods and lands back in hairball
                //  territory — the thing this change exists to escape. The cap is disclosed in the
                //  banner rather than applied silently.
                const seeds = hit.slice(0, 8);
                setMode("ego");
                setEgoSeeds(seeds);
                setEgoDepth(1);
                //   Ring and fly to the subject. `KnowledgeChain` puts the question's own entity
                //  first, so `hit[0]` is what the user asked about — at depth 1 the neighbourhood
                //  legitimately contains many other outcomes, and without a marked starting point
                //  the entity they came for is just one sphere among hundreds.
                setFocusId(hit[0] ?? null);
                setPanel(null);
                setPicked(null);
                setSelected(null);
                //  The tier still widens: the answer's relations are usually Metabolite->Outcome
                //  associations, and the mechanistic default would filter out the very edges the
                //  user asked to see. Measured before this line existed — the highlight batch came
                //  back with ZERO vertices, so not one cited edge was drawn.
                setFilters((f) => ({ ...f, tier: "all", lane: "all", minDeg: 1, minSupport: 1 }));
                setHighlight(new Set(hit));
                setHighlightNote(
                  `From your question · ${hit.length} entit${hit.length === 1 ? "y" : "ies"}`
                  + (hit.length > seeds.length ? `, expanded from ${seeds.length}` : "")
                  + (missed ? ` (${missed} not in this graph)` : ""));
              }}
            /></Suspense>
          )}
          {panel === "about" && (
            <About onClose={() => setPanel(null)} onOpenAsk={ASK_ENABLED ? () => setPanel("ask") : undefined}
                   /*
 The SAME payload the header chips and the canvas read, so About can
                      never contradict the numbers rendered three inches above it.
*/
                   meta={IS_PUBLIC ? api.publicMetadata()?.counts ?? null : full ? { nodes: full.meta.nodes, links: full.meta.links } : null} />
          )}
          {panel === "dashboard" && Dashboard && (
            <Suspense fallback={<span className="spin" />}><Dashboard
              /*
 The FILTERED arrays, exactly as rendered. Before the first settle `shown` is null,
                 so fall back to the unfiltered payload rather than rendering an empty dashboard
                 that would read as "this graph contains nothing".
*/
              nodes={shown?.nodeList ?? full?.nodes ?? []}
              links={shown?.linkList ?? full?.links ?? []}
              totalNodes={full?.meta.nodes ?? 0}
              totalLinks={full?.meta.links ?? 0}
              filters={filters}
              setFilters={setFilters}
              /*
               *  The entity and its direct neighbours are lit, not the entity alone. One sphere
               * among 16,509 is invisible even with the camera pointed at it — the "focus" would
               * land on a dot the user cannot pick out from the cloud around it. Lighting its
               * immediate neighbourhood makes the thing findable AND answers the question the
               * click actually asked, which is "what does this connect to".
               * `focusId` is set as well so the ring and the search-focus camera behaviour apply,
               * exactly as they do when the same entity is reached through the header search.

*/
              /*
               *  LANDS IN **ENTITY FOCUS**, not the overview (operator, 2026-08-17).
               * The first version dropped the user into the full map with the entity's whole
               * neighbourhood lit. For `acetate` that was 1,277 direct connections highlighted
               * across 162,159 links — measured, and it is both slow to settle and no longer a
               * "focus" in any useful sense. Entity Focus asks the server for exactly this
               * neighbourhood, bounded, and the entity becomes its seed.
               * `setHighlight` is deliberately NOT set here: in a view that already contains only
               * this entity's neighbourhood, dimming everything else would dim almost nothing and
               * only cost contrast. `focusId` still rings the node and flies the camera to it.

*/
              onFocusEntity={async (mapId) => {
                //  The Entity Focus view and its URL are name-keyed; a public map row carries an
                //  opaque token, so it is named first (one budgeted card lookup when not yet known).
                const id = api.knownName(mapId)
                  ?? (await api.entity(mapId).catch(() => null))?.cards?.[0]?.name;
                if (!id) return;
                const nbrs = adjacency.get(mapId);
                setPanel(null);
                setMode("ego");
                setEgoSeeds([id]);
                setEgoDepth(1);
                setPicked(null);
                setSelected(null);
                setFilters((f) => ({ ...f, tier: "all", lane: "all", minDeg: 1, minSupport: 1 }));
                setFocusId(id);
                setHighlight(null);
                setHighlightNote(null);
                void nbrs;
              }}
              onClose={() => setPanel(null)}
            /></Suspense>
          )}
        </main>
      </div>
    </div>
  );
}
