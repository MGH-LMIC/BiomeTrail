import { describe, expect, it } from "vitest";
import {
  classStats, edgeTypeStats, endId, entityCoverage, hedgedCount, laneStats, modelSystemStats,
  provenanceSplit, supportHistogram, topEntitiesByLane,
} from "./eda";
import type { FullLink, FullNode } from "./api";

const N = (id: string, cls: string, degree = 1): FullNode =>
  ({ id, node_class: cls, degree, grounding: `X:${id}` });

const L = (source: unknown, target: unknown, over: Partial<FullLink> = {}): FullLink => ({
  source, target, edge_type: "PRODUCES", lane: "Microbe->Metabolite",
  tier: "mechanistic", support: 1, provenance: "primary", model_systems: [],
  ...over,
} as unknown as FullLink);

describe("endId — the renderer mutates link endpoints in place", () => {
  it("passes a string id through", () => expect(endId("acetate")).toBe("acetate"));

  it("unwraps a node OBJECT, which is what react-force-graph leaves behind", () => {
    expect(endId({ id: "acetate", node_class: "Metabolite" })).toBe("acetate");
  });

  it("returns an empty string for a nullish endpoint rather than throwing", () => {
    expect(endId(null)).toBe("");
    expect(endId(undefined)).toBe("");
  });
});

/*
 *  The silent-zero case.
 * react-force-graph MUTATES the link objects it is handed: after the first render `link.source` is
 * no longer the string id, it is the NODE OBJECT (FullGraph.tsx:90-95 — d3-force-3d resolves an
 * endpoint only when it is not already an object). An aggregation keyed on the raw value therefore
 * produces OBJECT keys on every re-filter and counts nothing — while the chart still renders, just
 * empty. A screenshot cannot catch that, so it is pinned here.

*/
describe("aggregation survives object endpoints", () => {
  const nodes = [N("bacteroides", "Microbe"), N("acetate", "Metabolite")];
  const mutated = [L(nodes[0], nodes[1]), L(nodes[0], nodes[1], { support: 3 })];

  it("counts lanes on mutated links", () => {
    expect(laneStats(mutated)).toEqual([
      { lane: "Microbe->Metabolite", n: 2, tier: "mechanistic" },
    ]);
  });

  it("ranks top entities on mutated links", () => {
    const top = topEntitiesByLane(mutated, nodes, 5);
    expect(top).toHaveLength(1);
    expect(top[0].lane).toBe("Microbe->Metabolite");
    expect(top[0].entities.map((e) => e.id).sort()).toEqual(["acetate", "bacteroides"]);
    expect(top[0].entities.every((e) => e.n === 2)).toBe(true);
  });

  it("carries the node class and grounding through to the ranked rows", () => {
    const [{ entities }] = topEntitiesByLane(mutated, nodes, 5);
    const acetate = entities.find((e) => e.id === "acetate")!;
    expect(acetate.cls).toBe("Metabolite");
    expect(acetate.grounding).toBe("X:acetate");
  });
});

describe("topEntitiesByLane counts degree WITHIN the lane", () => {
  //  `acetate` has degree 3 overall but only 1 inside Metabolite->Outcome. A hub of the whole graph
  //  is not a hub of a lane — the same reasoning FullGraph.tsx:87-89 applies to node sizing.
  const nodes = [N("acetate", "Metabolite"), N("bacteroides", "Microbe"),
                 N("colitis", "Outcome"), N("ffar2", "Receptor")];
  const links = [
    L("bacteroides", "acetate", { lane: "Microbe->Metabolite", tier: "mechanistic" }),
    L("acetate", "ffar2", { lane: "Metabolite->Receptor", tier: "mechanistic" }),
    L("acetate", "colitis", { lane: "Metabolite->Outcome", tier: "association" }),
  ];

  it("gives acetate n=1 inside Metabolite->Outcome, not its global degree of 3", () => {
    const lane = topEntitiesByLane(links, nodes, 5)
      .find((l) => l.lane === "Metabolite->Outcome")!;
    expect(lane.entities.find((e) => e.id === "acetate")!.n).toBe(1);
  });

  it("returns one group per lane present", () => {
    expect(topEntitiesByLane(links, nodes, 5).map((l) => l.lane).sort())
      .toEqual(["Metabolite->Outcome", "Metabolite->Receptor", "Microbe->Metabolite"]);
  });

  it("respects topN", () => {
    const lane = topEntitiesByLane(links, nodes, 1)
      .find((l) => l.lane === "Microbe->Metabolite")!;
    expect(lane.entities).toHaveLength(1);
  });
});

describe("distributions", () => {
  const links = [
    L("a", "b", { support: 1, provenance: "primary", hedged: false, model_systems: ["Human"] }),
    L("a", "c", { support: 2, provenance: "cited_proxy", hedged: true, model_systems: [] }),
    L("a", "d", { support: 7, provenance: "primary", hedged: false, model_systems: ["Human", "Mouse"] }),
    L("a", "e", { support: 40, provenance: "primary", hedged: false, model_systems: ["N/A"] }),
  ];

  it("buckets support into the documented ranges", () => {
    const h = Object.fromEntries(supportHistogram(links).map((b) => [b.bucket, b.n]));
    expect(h["1"]).toBe(1);
    expect(h["2"]).toBe(1);
    expect(h["5-9"]).toBe(1);
    expect(h["20+"]).toBe(1);
  });

  it("emits every bucket, including empty ones, so a gap reads as zero not as missing", () => {
    expect(supportHistogram(links).map((b) => b.bucket))
      .toEqual(["1", "2", "3", "4", "5-9", "10-19", "20+"]);
  });

  it("splits provenance", () => {
    expect(provenanceSplit(links)).toEqual({ primary: 3, cited_proxy: 1, other: 0 });
  });

  it("counts hedged", () => expect(hedgedCount(links)).toBe(1));

  it("ignores the N/A model-system placeholder and reports the tagged denominator", () => {
    const ms = modelSystemStats(links);
    expect(ms.taggedLinks).toBe(2);
    expect(Object.fromEntries(ms.tags.map((t) => [t.tag, t.n])))
      .toEqual({ Human: 2, Mouse: 1 });
  });

  it("counts classes and edge types, descending then alphabetical", () => {
    expect(classStats([N("m", "Microbe"), N("x", "Metabolite"), N("y", "Metabolite")]))
      .toEqual([{ cls: "Metabolite", n: 2 }, { cls: "Microbe", n: 1 }]);
    expect(edgeTypeStats(links)).toEqual([{ edge_type: "PRODUCES", n: 4 }]);
  });

  it("returns empty aggregates for an empty set rather than throwing", () => {
    expect(laneStats([])).toEqual([]);
    expect(classStats([])).toEqual([]);
    expect(provenanceSplit([])).toEqual({ primary: 0, cited_proxy: 0, other: 0 });
    expect(modelSystemStats([])).toEqual({ tags: [], taggedLinks: 0 });
  });
});

/*
 *  The case that motivates the function existing at all.
 * `topEntitiesByLane` ranks WITHIN a lane, so an entity that is moderately connected in many lanes
 * appears in the top-N of none of them and is structurally invisible. `bridge` below is exactly
 * that shape: it never leads a lane, and it spans three. If a future change makes `entityCoverage`
 * rank within lanes too, this test fails — which is the point.

*/
describe("entityCoverage — breadth, which per-lane ranking cannot represent", () => {
  const nodes = [
    N("hub", "Metabolite"), N("bridge", "Receptor"),
    N("a", "Microbe"), N("b", "Microbe"), N("c", "Outcome"), N("d", "Pathway"),
  ];
  const links = [
    //  `hub` is deep in ONE lane: five edges, all Microbe->Metabolite.
    ...Array.from({ length: 5 }, (_, i) =>
      L(`a`, "hub", { lane: "Microbe->Metabolite" })),
    //  `bridge` is shallow but WIDE: one edge in each of three different lanes.
    L("bridge", "c", { lane: "Receptor->Outcome" }),
    L("bridge", "d", { lane: "Receptor->Pathway" }),
    L("b", "bridge", { lane: "Metabolite->Receptor" }),
  ];

  const cov = entityCoverage(links, nodes);
  const by = Object.fromEntries(cov.map((c) => [c.id, c]));

  it("counts degree across every lane, not within one", () => {
    expect(by.hub.degree).toBe(5);
    expect(by.bridge.degree).toBe(3);
  });

  it("reports lane BREADTH, which is the axis per-lane ranking discards", () => {
    expect(by.hub.lanes).toBe(1);
    expect(by.bridge.lanes).toBe(3);
  });

  it("keeps the per-lane spread, count-descending then lane-ascending", () => {
    expect(by.hub.perLane).toEqual([{ lane: "Microbe->Metabolite", n: 5 }]);
    expect(by.bridge.perLane.map((p) => p.lane))
      .toEqual(["Metabolite->Receptor", "Receptor->Outcome", "Receptor->Pathway"]);
  });

  it("carries the node's class through, defaulting to Unknown for an unmapped id", () => {
    expect(by.bridge.cls).toBe("Receptor");
    expect(entityCoverage([L("ghost", "other")], [])[0].cls).toBe("Unknown");
  });

  it("orders by degree descending, ties broken alphabetically", () => {
    expect(cov.map((c) => c.id).slice(0, 2)).toEqual(["a", "hub"]);
    const tie = entityCoverage([L("z", "y")], []);
    expect(tie.map((t) => t.id)).toEqual(["y", "z"]);
  });

  it("survives the object endpoints react-force-graph leaves behind", () => {
    const mutated = [L(nodes[0], nodes[1], { lane: "Metabolite->Receptor" })];
    expect(entityCoverage(mutated, nodes).map((c) => c.id).sort())
      .toEqual(["bridge", "hub"]);
  });

  it("ignores a link carrying no lane rather than bucketing it under an empty key", () => {
    expect(entityCoverage([L("p", "q", { lane: "" })], [])).toEqual([]);
  });

  it("returns an empty array for an empty set rather than throwing", () => {
    expect(entityCoverage([], [])).toEqual([]);
  });
});

describe("studyModelSplit", () => {
  it("counts each edge once by its most human-proximal tag", async () => {
    const { studyModelSplit } = await import("./eda");
    const l = (model_systems: string[] | undefined) => ({ model_systems } as never);
    expect(studyModelSplit([l(["Animal", "Human"]), l(["Clinical Trial"]), l(["Mouse", "In vitro"]),
                            l(["In vitro"]), l(["N/A"]), l(undefined), l([])]))
      .toEqual({ human: 2, animal: 1, in_vitro: 1, not_indexed: 3 });
  });
});
