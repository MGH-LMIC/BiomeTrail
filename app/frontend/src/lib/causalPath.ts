/*
 * CAUSAL PATH — the connecting routes between two entities, found in the browser.
 *  Client-side, over the payload already loaded, and that is a correctness argument rather than a
 * PERFORMANCE ONE. The whole graph is already in memory (one 6.7 MB fetch, then cached), and the
 * thing being highlighted is the thing on screen. A server-side path query would answer a question
 * about the DATABASE, while the canvas is showing a FILTERED view — so a returned path could
 * include hops the user has filtered out, and they would be told "here is the route" while the
 * route was invisible. Searching the rendered set means the answer and the picture cannot disagree.
 *  Undirected by choice, and the choice is the user's question, not the schema's. Edges carry a
 * direction and the spine is causal, but a researcher asking "what connects this microbe to this
 * disease" is not asserting which way the arrow points — and a strictly directed search silently
 * returns nothing whenever the literature happens to state a relation the other way round
 * (`Enzyme→Metabolite` 818 edges exist alongside `Metabolite→Enzyme` 1,681, for exactly this
 * reason). Each hop's own direction is preserved in the returned edges, so the picture stays honest
 * about which way each individual claim runs.

*/

export interface PathEdge { source: string; target: string; edge_type?: string | null }

export interface PathResult {
  /*
* Every node on any route found, including both endpoints. Drives the highlight.
*/
  nodes: Set<string>;
  /*
* How many hops the shortest route takes. 0 when no route exists within the bound.
*/
  hops: number;
  /*
* How many distinct routes were found at that hop count.
*/
  routes: number;
  /*
* True when the search hit `maxHops` without reaching the target.
*/
  unreachable: boolean;
  /*
* True when a direct edge was dropped to force an indirect route — so the UI can say so.
*/
  skippedDirect: boolean;
}

/*
 * Adjacency over the rendered links. Built once per filtered set by the caller and reused across
 * searches, because rebuilding it per keystroke on 162,159 links is the one part of this that is
 * genuinely expensive.

*/
export function buildAdjacency(links: PathEdge[]): Map<string, Set<string>> {
  const adj = new Map<string, Set<string>>();
  const add = (a: string, b: string) => {
    let s = adj.get(a);
    if (!s) { s = new Set(); adj.set(a, s); }
    s.add(b);
  };
  for (const l of links) {
    const a = endName(l.source), b = endName(l.target);
    if (!a || !b) continue;
    add(a, b);
    add(b, a);
  }
  return adj;
}

/*
* react-force-graph mutates endpoints from ids into node OBJECTS after the first render, so every
 *  reader of a link endpoint has to tolerate both shapes. Getting this wrong yields an adjacency
 *  keyed by `[object Object]` and a path search that always returns unreachable.
*/
function endName(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "object") return String((v as { id?: unknown }).id ?? "");
  return String(v);
}

/*
 * Find the shortest routes from `start` to `end`, up to `maxHops`.
 *  Shortest-only, not all-paths. The number of ≤3-hop routes through a hub is combinatorial —
 * butyrate alone has 705 producers — so "every path" would return tens of thousands of nodes and
 * light up most of the graph, which is indistinguishable from no highlight at all. A BFS to the
 * shortest depth, then a collection of every node lying on a route OF THAT depth, keeps the answer
 * to "how are these two connected, most directly" and keeps the lit set small enough to read.
 * Bounded at `maxHops` (default 3) because a fourth hop from a hub is the whole graph again — the
 * same reason the ego view stops at depth 2.

*/
export function findCausalPath(
  adj: Map<string, Set<string>>, start: string, end: string, maxHops = 3,
  skipDirect = false,
): PathResult {
  const empty: PathResult = { nodes: new Set(), hops: 0, routes: 0, unreachable: true,
                              skippedDirect: false };
  if (!start || !end || start === end) return empty;
  if (!adj.has(start) || !adj.has(end)) return empty;

  /*
   *  `skipDirect` exists because a shortest-path search on this graph is almost always useless,
   * and that was measured rather than guessed. Sampling real pairs across the served payload —
   * `escherichia coli -> crc`, `butyrate -> crc`, `lactobacillus -> nafld`, `prevotella -> t2dm`,
   * `bifidobacterium -> obese` — EVERY ONE resolves in exactly 1 hop with 2 nodes lit. The reason
   * is structural: `Microbe->Outcome` alone is 63,402 direct association edges, so for most
   * questions a researcher would ask there IS a direct claim, and BFS correctly returns it and
   * shows them a picture they already knew.
   * The interesting question is the other one — "what lies BETWEEN these two" — and it is
   * unreachable while the one-hop shortcut dominates. Dropping the direct edge turns the same five
   * pairs into 2-hop routes lighting 43-374 intermediates.
   *  The opposite knob — "mechanistic edges only" — was measured and cannot be offered. It
   * returns NO ROUTE to any disease, for every pair tried, because 99.7% of mechanistic edges stay
   * in the graph's interior and never touch the Outcome plane. That is a true property of the
   * evidence, not a gap to work around, so the control would be a dropdown whose every setting
   * says "no route" — which reads as a broken product rather than as a finding.

*/
  const hadDirect = !!adj.get(start)?.has(end);
  if (skipDirect) {
    const pruned = new Map(adj);
    const a = new Set(adj.get(start) ?? []);
    const b = new Set(adj.get(end) ?? []);
    a.delete(end);
    b.delete(start);
    pruned.set(start, a);
    pruned.set(end, b);
    adj = pruned;
  }

  //  Forward BFS from `start`, recording the depth at which each node is first reached.
  const depth = new Map<string, number>([[start, 0]]);
  let frontier = [start];
  let found = -1;
  for (let d = 1; d <= maxHops && found < 0; d++) {
    const next: string[] = [];
    for (const u of frontier) {
      for (const v of adj.get(u) ?? []) {
        if (depth.has(v)) continue;
        depth.set(v, d);
        next.push(v);
        if (v === end) found = d;
      }
    }
    frontier = next;
    if (!frontier.length) break;
  }
  if (found < 0) return empty;

  //  Walk BACK from `end`, keeping only nodes whose depth is exactly one less — i.e. nodes that lie
  //  on a SHORTEST route. Without the strict `depth[v] === depth[u] - 1` test this collects the
  //  whole visited ball rather than the routes through it.
  const nodes = new Set<string>([end]);
  let layer = [end];
  for (let d = found; d > 0; d--) {
    const prev: string[] = [];
    for (const u of layer) {
      for (const v of adj.get(u) ?? []) {
        if (depth.get(v) !== d - 1) continue;
        if (!nodes.has(v)) { nodes.add(v); prev.push(v); }
      }
    }
    layer = prev;
  }
  nodes.add(start);

  //  "Routes" is the count of distinct shortest paths, computed by the standard BFS path-count
  //  recurrence. Reported rather than the raw node count because "7 routes of 3 hops" is a claim a
  //  reader can check, whereas "23 nodes lit" is not.
  const ways = new Map<string, number>([[start, 1]]);
  const byDepth: string[][] = Array.from({ length: found + 1 }, () => []);
  for (const id of nodes) {
    const d = depth.get(id);
    if (d !== undefined && d <= found) byDepth[d].push(id);
  }
  for (let d = 1; d <= found; d++) {
    for (const u of byDepth[d]) {
      let acc = 0;
      for (const v of adj.get(u) ?? []) {
        if (depth.get(v) === d - 1 && nodes.has(v)) acc += ways.get(v) ?? 0;
      }
      ways.set(u, acc);
    }
  }

  return { nodes, hops: found, routes: ways.get(end) ?? 0, unreachable: false,
           skippedDirect: skipDirect && hadDirect };
}

/*
 * The subgraph a path result is drawn on.
 *  Operator-reported, and it made the feature unusable: searching `akkermansia → colorectal
 * cancer` reported "2 hops · 24 entities lit" in the banner and then sat on "settling layout" with
 * an empty canvas. The route was found correctly; the RENDER was the problem. Causal Path was
 * drawing the whole graph — 16,509 nodes and 162,159 links — as dimmed context behind a 24-node
 * answer, and settling that layout takes minutes, which a user correctly reads as "it never
 * loaded".
 * The reasoning that put the full graph there was that dimming needs something to dim AGAINST. That
 * is true and it is still satisfied here: the context is the neighbourhood the route actually runs
 * through, which is the part that tells you where the route sits. What it does not include is the
 * 99% of the graph that has nothing to do with the question — and that portion was never legible at
 * 13% opacity anyway, so it cost minutes of settling to deliver a grey haze.
 *  The cap is disclosed, never silent. `truncated` is returned so the UI can say the context was
 * bounded. A view that quietly drops context reads as a complete picture of a small neighbourhood,
 * which is a different and false claim.

*/
export interface PathSubgraph<N, L> {
  nodes: N[];
  links: L[];
  /*
* True when the 1-hop context was cut short by `cap`. The ROUTE is never truncated.
*/
  truncated: boolean;
}

export function buildPathSubgraph<N extends { id: string }, L extends PathEdge>(
  nodes: N[], links: L[], core: Set<string>, cap = 2600,
): PathSubgraph<N, L> {
  //   The route is admitted first and whole. Context is what gets trimmed, never the answer —
  //  a capped route would be a wrong answer rendered confidently.
  const keep = new Set<string>(core);
  let truncated = false;

  //  One hop of context, added in the order the links appear so the result is deterministic across
  //  reloads and two screenshots stay comparable.
  for (const l of links) {
    if (keep.size >= cap) { truncated = true; break; }
    const a = endName(l.source), b = endName(l.target);
    if (core.has(a) && !keep.has(b)) keep.add(b);
    else if (core.has(b) && !keep.has(a)) keep.add(a);
  }

  const outNodes = nodes.filter((n) => keep.has(n.id));
  const outLinks = links.filter((l) => keep.has(endName(l.source)) && keep.has(endName(l.target)));
  return { nodes: outNodes, links: outLinks, truncated };
}
