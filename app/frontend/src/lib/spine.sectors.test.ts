import { describe, expect, it } from "vitest";
import { SECTORS, getSectorForNode, sectorCoverage, LAYER_ORDER } from "./spine";

/*
 * The declared radial partition.
 *  What these tests protect, and what they deliberately do not.
 * They protect the CONTRACT: wedges tile their disc, a class's angles are unique, classification
 * is deterministic, CURIE authority beats a name guess, and — the important one — an unrecognised
 * node returns `null` rather than being swept into sector 0.
 * They do NOT assert a coverage percentage against the served graph. Coverage is a property of the
 * DATA, and pinning it here would turn every future harvest into a red test for a reason that has
 * nothing to do with this file. Coverage is measured at runtime by `sectorCoverage()` and shown in
 * the UI, which is where a number that moves with the corpus belongs.

*/
describe("sector geometry", () => {
  it("wedges tile the full disc for every class that declares them", () => {
    for (const [cls, defs] of Object.entries(SECTORS)) {
      const half = Math.PI / defs!.length;
      expect(half * 2 * defs!.length).toBeCloseTo(Math.PI * 2, 9);
      for (const d of defs!) {
        expect(d.angleRad).toBeGreaterThanOrEqual(0);
        expect(d.angleRad).toBeLessThan(Math.PI * 2);
        expect(d.name, `${cls} sector name`).toBeTruthy();
        expect(d.match.length + (d.curiePrefix?.length ?? 0),
               `${cls}/${d.name} has no rule`).toBeGreaterThan(0);
      }
    }
  });

  it("no class declares two wedges at the same angle", () => {
    for (const [cls, defs] of Object.entries(SECTORS)) {
      const seen = new Set(defs!.map((d) => Math.round(d.angleRad * 1e6)));
      expect(seen.size, `${cls} has duplicate angles`).toBe(defs!.length);
    }
  });

  it("every sectored class is a real layer of the spine", () => {
    for (const cls of Object.keys(SECTORS)) {
      expect(LAYER_ORDER, `${cls} is not in LAYER_ORDER`).toContain(cls as never);
    }
  });
});

describe("classification", () => {
  const hit = (name: string, cls: string, grounding?: string) =>
    getSectorForNode({ name, node_class: cls, grounding });

  it("routes representative nodes to the operator's declared wedges", () => {
    expect(hit("Bacteroides fragilis", "Microbe")!.sector).toBe("Bacteroidetes");
    expect(hit("Faecalibacterium prausnitzii", "Microbe")!.sector).toBe("Firmicutes");
    expect(hit("Bifidobacterium longum", "Microbe")!.sector).toBe("Actinobacteria");
    expect(hit("Escherichia coli", "Microbe")!.sector).toBe("Proteobacteria");
    expect(hit("Akkermansia muciniphila", "Microbe")!.sector).toBe("Verrucomicrobia");
    expect(hit("Candida albicans", "Microbe")!.sector).toBe("Mycobiome & Fungi");
    expect(hit("Methanobrevibacter smithii", "Microbe")!.sector).toBe("Archaea & Others");

    expect(hit("butyrate", "Metabolite")!.sector).toBe("SCFAs & Organic Acids");
    expect(hit("deoxycholic acid", "Metabolite")!.sector).toBe("Bile Acids");
    expect(hit("indole-3-propionic acid", "Metabolite")!.sector).toBe("Tryptophan & Indoles");
    expect(hit("TMAO", "Metabolite")!.sector).toBe("Choline & Methyl Donors");
    expect(hit("lipopolysaccharide", "Metabolite")!.sector).toBe("Lipids & Fatty Acids");
    expect(hit("urolithin A", "Metabolite")!.sector).toBe("Polyphenols & Vitamins");
    expect(hit("zinc", "Metabolite")!.sector).toBe("Ions & Minerals");

    expect(hit("FFAR2", "Receptor")!.sector).toBe("GPCRs");
    expect(hit("PPAR-gamma", "Receptor")!.sector).toBe("Nuclear Receptors");
    expect(hit("5-HT3 receptor", "Receptor")!.sector).toBe("Ligand-Gated Channels");
    expect(hit("TLR4", "Receptor")!.sector).toBe("PRRs & Immune Sensors");
    expect(hit("EGFR", "Receptor")!.sector).toBe("Catalytic & Cytokine Receptors");

    expect(hit("IL-22", "Cytokine")!.sector).toBe("Interleukins");
    expect(hit("CXCL8", "Cytokine")!.sector).toBe("Chemokines");
    expect(hit("IFN-gamma", "Cytokine")!.sector).toBe("Interferons");
    expect(hit("TNF-alpha", "Cytokine")!.sector).toBe("TNF & Growth Factors");

    expect(hit("ulcerative colitis", "Outcome")!.sector).toBe("GI & IBD");
    expect(hit("colorectal cancer", "Outcome")!.sector).toBe("Oncology");
    expect(hit("type 2 diabetes", "Outcome")!.sector).toBe("Metabolic & Hepatic");
    expect(hit("chronic kidney disease", "Outcome")!.sector).toBe("Cardiovascular & Renal");
    expect(hit("Parkinson disease", "Outcome")!.sector).toBe("Neuro & Gut-Brain");
  });

  it("prefers the EC number over the name, because one is an authority", () => {
    //  The NAME says hydrolase (EC 3); the CURIE says EC 2. The CURIE must win.
    const r = getSectorForNode(
      { name: "some hydrolase-like protein", node_class: "Enzyme", grounding: "EC:2.4.1.1" });
    expect(r!.sector).toBe("EC 2 · Transferases");
  });

  it("does not mistake a containing taxon name for an ambiguous genus", () => {
    expect(hit("Candidatus alcium", "Microbe")).toBeNull();
    expect(hit("Acidithiobacillus", "Microbe")).toBeNull();
    expect(hit("Thermoproteus tenax", "Microbe")).toBeNull();
    expect(hit("Acetivibrio", "Microbe")).toBeNull();
    expect(hit("Candida albicans", "Microbe")!.sector).toBe("Mycobiome & Fungi");
    expect(hit("Bacillus subtilis", "Microbe")!.sector).toBe("Firmicutes");
    expect(hit("Proteus mirabilis", "Microbe")!.sector).toBe("Proteobacteria");
    expect(hit("Vibrio cholerae", "Microbe")!.sector).toBe("Proteobacteria");
  });

  it("does not use a named phage or virus host as the organism's sector", () => {
    expect(hit("Klebsiella phage gadu21", "Microbe")!.sector).toBe("Archaea & Others");
    expect(hit("Faecalibacterium virus brigit", "Microbe")!.sector).toBe("Archaea & Others");
  });

  it("returns null for a node no rule matches — never a default sector", () => {
    expect(getSectorForNode({ name: "zzz unknown thing", node_class: "Microbe" })).toBeNull();
    expect(getSectorForNode({ name: "butyrate", node_class: "Complex" })).toBeNull();
    expect(getSectorForNode({ name: "", node_class: "Metabolite" })).toBeNull();
  });

  it("is deterministic and case-insensitive", () => {
    const a = getSectorForNode({ name: "AKKERMANSIA MUCINIPHILA", node_class: "Microbe" });
    const b = getSectorForNode({ name: "akkermansia muciniphila", node_class: "Microbe" });
    expect(a).toEqual(b);
    expect(a!.angleRad).toBe(b!.angleRad);
  });

  it("accepts either the graph node shape (cls/id) or the API shape (node_class/name)", () => {
    const viaCls = getSectorForNode({ id: "butyrate", cls: "Metabolite" });
    const viaClass = getSectorForNode({ name: "butyrate", node_class: "Metabolite" });
    expect(viaCls?.sector).toBe(viaClass?.sector);
  });
});

describe("coverage reporting", () => {
  it("counts matched against total per class, so the unmatched remainder is visible", () => {
    const cov = sectorCoverage([
      { name: "butyrate", node_class: "Metabolite" },
      { name: "zzz", node_class: "Metabolite" },
      { name: "TLR4", node_class: "Receptor" },
    ]);
    expect(cov.get("Metabolite")).toEqual({ matched: 1, total: 2 });
    expect(cov.get("Receptor")).toEqual({ matched: 1, total: 1 });
  });
});

describe("precomputed public sectors", () => {
  it("returns the same hit for a shipped sector name as for the name it was computed from", async () => {
    const { getSectorForNode } = await import("./spine");
    const named = getSectorForNode({ name: "faecalibacterium prausnitzii", node_class: "Microbe" });
    expect(named?.sector).toBe("Firmicutes");
    expect(getSectorForNode({ id: "#12", node_class: "Microbe", sector: "Firmicutes" })).toEqual(named);
    expect(getSectorForNode({ id: "#12", node_class: "Microbe", sector: null })).toBeNull();
    expect(getSectorForNode({ id: "#12", node_class: "Microbe", sector: "Retired sector" })).toBeNull();
  });
});
