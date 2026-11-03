import { describe, expect, it } from "vitest";
import { assignSectors, detectCommunities, evidenceWeight } from "./communities";

/*
 *  The first implementation looked like it worked and was inert. Weighted label propagation put
 * 98% of one layer into a single community, so every node was pulled to the same angle and the
 * clustering visible on screen was coming from the link force instead. Nothing failed; the force
 * simply had nothing to say. These tests are therefore about the SHAPE of the grouping — that it
 * partitions rather than collapses — not merely that it returns a map.

*/
const N = (id: string, cls = "Microbe") => ({ id, cls });

describe("detectCommunities", () => {
  it("does not collapse a hub-connected graph into one group", () => {
    //  The failure mode, in miniature: two hubs, each with its own satellites, joined by one edge.
    //  Label propagation flooded exactly this shape; anchoring by strongest edge cannot.
    const nodes = [N("hubA", "Metabolite"), N("hubB", "Metabolite")];
    const links: any[] = [{ source: "hubA", target: "hubB", support: 1 }];
    for (let i = 0; i < 20; i++) {
      nodes.push(N(`a${i}`)); links.push({ source: `a${i}`, target: "hubA", support: 10 });
      nodes.push(N(`b${i}`)); links.push({ source: `b${i}`, target: "hubB", support: 10 });
    }
    const label = detectCommunities(nodes, links);
    const groups = new Set([...label.values()]);
    expect(groups.size).toBeGreaterThan(1);
    //  and the satellites must sort to their OWN hub
    expect(label.get("a3")).toBe("hubA");
    expect(label.get("b3")).toBe("hubB");
  });

  it("anchors a node to its best-supported edge, not its first or its busiest", () => {
    const nodes = [N("m"), N("weak", "Metabolite"), N("strong", "Metabolite")];
    const links: any[] = [
      { source: "m", target: "weak", support: 2 },
      { source: "m", target: "weak", support: 3 },
      { source: "m", target: "strong", support: 99 },
    ];
    expect(detectCommunities(nodes, links).get("m")).toBe("strong");
  });

  it("is deterministic — the same graph gives the same continents", () => {
    //  Two equally-supported anchors must not swap between runs, or a reader comparing screenshots
    //  is reading noise. Textbook label propagation randomises visit order and fails this.
    const nodes = [N("m"), N("p", "Metabolite"), N("q", "Metabolite")];
    const links: any[] = [
      { source: "m", target: "q", support: 5 },
      { source: "m", target: "p", support: 5 },
    ];
    const a = detectCommunities(nodes, links).get("m");
    const b = detectCommunities([...nodes].reverse(), [...links].reverse()).get("m");
    expect(a).toBe(b);
  });

  it("gives an isolated node its own group rather than someone else's", () => {
    const label = detectCommunities([N("lonely"), N("x"), N("y", "Metabolite")],
                                    [{ source: "x", target: "y", support: 1 }] as any);
    expect(label.get("lonely")).toBe("lonely");
  });
});

describe("assignSectors", () => {
  it("gives a bigger continent a wider wedge", () => {
    //  Equal wedges were measured unable to hold a large community no matter how the force was
    //  tuned: 413 nodes repelling at range 110 need more area than a 1/48 slice contains.
    const label = new Map<string, string>();
    for (let i = 0; i < 400; i++) label.set(`big${i}`, "BIG");
    for (let i = 0; i < 10; i++) label.set(`sml${i}`, "SMALL");
    const { widthOf } = assignSectors(label);
    expect(widthOf.get("BIG")!).toBeGreaterThan(widthOf.get("SMALL")!);
  });

  it("allocates on sqrt(size), so one giant does not eat the circle", () => {
    const label = new Map<string, string>();
    for (let i = 0; i < 1000; i++) label.set(`b${i}`, "BIG");
    for (let i = 0; i < 10; i++) label.set(`s${i}`, "SMALL");
    const { widthOf } = assignSectors(label);
    //  Raw-size proportioning would give BIG 99% of the circle; sqrt keeps SMALL visible.
    expect(widthOf.get("BIG")! / (Math.PI * 2)).toBeLessThan(0.95);
    expect(widthOf.get("SMALL")!).toBeGreaterThan(0.01);
  });

  it("covers the full circle exactly once", () => {
    const label = new Map<string, string>();
    for (let i = 0; i < 60; i++) label.set(`n${i}`, `g${i % 6}`);
    const { widthOf } = assignSectors(label);
    const total = [...widthOf.values()].reduce((a, b) => a + b, 0);
    expect(total).toBeCloseTo(Math.PI * 2, 6);
  });
});

describe("evidenceWeight", () => {
  it("uses the node's BEST edge, so a corroborated entity is not buried by its long tail", () => {
    const nodes = [N("hi"), N("lo"), N("t", "Outcome")];
    const links: any[] = [{ source: "hi", target: "t", support: 300 }];
    for (let i = 0; i < 40; i++) links.push({ source: "hi", target: "t", support: 1 });
    links.push({ source: "lo", target: "t", support: 1 });
    const w = evidenceWeight(nodes, links);
    expect(w.get("hi")!).toBeGreaterThan(w.get("lo")!);
    expect(w.get("lo")!).toBeCloseTo(0, 2);   //  single-paper only ⇒ no inward pull
    expect(w.get("hi")!).toBeLessThanOrEqual(1);
  });
});

describe("continent captions on the public map", () => {
  it("captions a named landmark anchor and leaves an opaque-token anchor uncaptioned", async () => {
    const { continentLabelPlacements } = await import("./communities");
    const members = (anchor: string) => Array.from({ length: 30 }, (_, i) => ({ id: `${anchor}-${i}`, cls: "Microbe", x: 1, y: 1, z: 1 }));
    const nodes = [{ id: "#1", cls: "Metabolite", name: "butyrate" }, { id: "#2", cls: "Metabolite" }, ...members("a"), ...members("b")];
    const label = new Map<string, string>([...members("a").map((n) => [n.id, "#1"] as [string, string]), ...members("b").map((n) => [n.id, "#2"] as [string, string])]);
    const placements = continentLabelPlacements(nodes, label, new Map([["#1", 0], ["#2", 1]]));
    expect(placements.map((p) => p.text)).toEqual(["SCFA Province / Butyrate"]);
  });
});
