import { describe, expect, it } from "vitest";
import { buildAdjacency, buildPathSubgraph, findCausalPath } from "./causalPath";

/*
 * The path search decides what gets LIT on the canvas. Every assertion here is one that can fail:
 * a search that quietly returns the whole visited ball, or the empty set, looks the same from
 * outside as a graph with no route — which is exactly the confusion the highlight exists to remove.

*/
const chain = [
  { source: "microbe", target: "metabolite" },
  { source: "metabolite", target: "receptor" },
  { source: "receptor", target: "outcome" },
  //  A second, equally short route through a different receptor.
  { source: "metabolite", target: "receptor2" },
  { source: "receptor2", target: "outcome" },
  //  A dead end hanging off the middle: reachable, but on no shortest route to `outcome`.
  { source: "metabolite", target: "deadend" },
  //  A far-away component, unreachable from the chain.
  { source: "island_a", target: "island_b" },
];

describe("buildAdjacency", () => {
  it("is undirected — a hop is traversable from either end", () => {
    const adj = buildAdjacency([{ source: "a", target: "b" }]);
    expect(adj.get("a")?.has("b")).toBe(true);
    expect(adj.get("b")?.has("a")).toBe(true);
  });

  it("reads endpoints that the renderer has mutated into node OBJECTS", () => {
    //  react-force-graph replaces the string id with the node object after the first render. If this
    //  is not handled the adjacency keys become "[object Object]" and every search says unreachable.
    const adj = buildAdjacency([{ source: { id: "a" } as any, target: { id: "b" } as any }]);
    expect(adj.get("a")?.has("b")).toBe(true);
  });
});

describe("findCausalPath", () => {
  const adj = buildAdjacency(chain);

  it("finds the shortest hop count between two entities", () => {
    const r = findCausalPath(adj, "microbe", "outcome");
    expect(r.unreachable).toBe(false);
    expect(r.hops).toBe(3);
  });

  it("counts every distinct shortest route, not just one", () => {
    //  Two receptors bridge metabolite→outcome, so there are exactly two 3-hop routes.
    expect(findCausalPath(adj, "microbe", "outcome").routes).toBe(2);
  });

  it("lights both routes' intermediates", () => {
    const r = findCausalPath(adj, "microbe", "outcome");
    expect([...r.nodes].sort())
      .toEqual(["metabolite", "microbe", "outcome", "receptor", "receptor2"]);
  });

  it(" EXCLUDES nodes that were visited but lie on no shortest route", () => {
    //  `deadend` is one hop from `metabolite` and therefore inside the BFS ball. A search that
    //  returned the visited set rather than the routes would include it, and the highlight would
    //  light branches that go nowhere near the target — the failure that makes a path highlight
    //  read as noise.
    expect(findCausalPath(adj, "microbe", "outcome").nodes.has("deadend")).toBe(false);
  });

  it("reports unreachable rather than returning a partial answer", () => {
    const r = findCausalPath(adj, "microbe", "island_b");
    expect(r.unreachable).toBe(true);
    expect(r.nodes.size).toBe(0);
  });

  it("respects the hop bound", () => {
    //  The route exists at 3 hops; capped at 2 it must report unreachable, not find it anyway.
    expect(findCausalPath(adj, "microbe", "outcome", 2).unreachable).toBe(true);
    expect(findCausalPath(adj, "microbe", "outcome", 3).unreachable).toBe(false);
  });

  it("handles a one-hop neighbour", () => {
    const r = findCausalPath(adj, "microbe", "metabolite");
    expect(r.hops).toBe(1);
    expect(r.routes).toBe(1);
    expect([...r.nodes].sort()).toEqual(["metabolite", "microbe"]);
  });

  it("returns empty for a self-search or an entity absent from the view", () => {
    expect(findCausalPath(adj, "microbe", "microbe").unreachable).toBe(true);
    expect(findCausalPath(adj, "microbe", "not-in-graph").unreachable).toBe(true);
    expect(findCausalPath(adj, "", "outcome").unreachable).toBe(true);
  });

  it(" skipDirect ignores the direct claim and finds what lies between", () => {
    //  Measured on the served graph: every real pair tried resolves in 1 hop, because
    //  Microbe->Outcome alone carries 63,402 direct association edges. Without this option the
    //  feature can only ever restate the direct claim the user already had.
    const g = buildAdjacency([
      { source: "microbe", target: "outcome" },          // the direct claim
      { source: "microbe", target: "metabolite" },       // the route through the mechanism
      { source: "metabolite", target: "outcome" },
    ]);
    const direct = findCausalPath(g, "microbe", "outcome", 3, false);
    expect(direct.hops).toBe(1);
    expect(direct.skippedDirect).toBe(false);

    const indirect = findCausalPath(g, "microbe", "outcome", 3, true);
    expect(indirect.hops).toBe(2);
    expect(indirect.skippedDirect).toBe(true);
    expect(indirect.nodes.has("metabolite")).toBe(true);
  });

  it("reports skippedDirect false when there was no direct edge to skip", () => {
    //  Otherwise the UI would claim it had set aside a claim that never existed.
    const g = buildAdjacency([
      { source: "a", target: "b" }, { source: "b", target: "c" },
    ]);
    expect(findCausalPath(g, "a", "c", 3, true).skippedDirect).toBe(false);
  });

  it("does not walk back through the start to inflate the route count", () => {
    //  A triangle: without the strict depth test, `c` could be reached via `b` AND counted again
    //  through the return edge to `a`, reporting more routes than exist.
    const tri = buildAdjacency([
      { source: "a", target: "b" }, { source: "b", target: "c" }, { source: "a", target: "c" },
    ]);
    const r = findCausalPath(tri, "a", "c");
    expect(r.hops).toBe(1);
    expect(r.routes).toBe(1);
  });
});

describe("buildPathSubgraph", () => {
  const nodes = ["a", "b", "c", "far", "unrelated"].map((id) => ({ id }));
  const links = [
    { source: "a", target: "b" },      // on the route
    { source: "b", target: "c" },      // on the route
    { source: "b", target: "far" },    // one hop of context off the route
    { source: "unrelated", target: "far" }, // two hops out — must NOT appear
  ];

  it("keeps the whole route plus one hop of context", () => {
    const g = buildPathSubgraph(nodes, links, new Set(["a", "b", "c"]));
    expect([...g.nodes.map((n) => n.id)].sort()).toEqual(["a", "b", "c", "far"]);
    expect(g.truncated).toBe(false);
  });

  it("excludes edges whose far endpoint is outside the kept set", () => {
    //  `unrelated -> far` has one endpoint in the set; drawing it would imply `unrelated` is here.
    const g = buildPathSubgraph(nodes, links, new Set(["a", "b", "c"]));
    expect(g.links.some((l) => l.source === "unrelated")).toBe(false);
  });

  it(" never truncates the ROUTE, only the context", () => {
    //  Cap below the route size: every route node must still be present, because a capped answer
    //  rendered confidently is worse than a bounded one rendered honestly.
    const g = buildPathSubgraph(nodes, links, new Set(["a", "b", "c"]), 1);
    for (const id of ["a", "b", "c"]) expect(g.nodes.some((n) => n.id === id)).toBe(true);
    expect(g.truncated).toBe(true);
  });

  it("reports truncation so the UI can disclose it", () => {
    expect(buildPathSubgraph(nodes, links, new Set(["a", "b", "c"]), 99).truncated).toBe(false);
    expect(buildPathSubgraph(nodes, links, new Set(["a", "b", "c"]), 1).truncated).toBe(true);
  });
});
