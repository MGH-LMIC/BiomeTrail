import { describe, it, expect } from "vitest";
import { bandsFrom, mergeByName, subjectsOf } from "./KnowledgeChain";

/*
 * Regression tests for the chain extractor.
 * The bug these exist for was USER-REPORTED, not caught internally: the `outcome_edges` band of a
 * `metabolite_outcome` answer rendered three chips labelled `35752764`, `40626716`, `28077427`.
 * Those are PMIDs. The rows carry no name field at all, so the generic "first string value that
 * isn't obviously metadata" fallback reached `pmid` and displayed a citation as if it were an
 * entity — which makes the graph look like it stores numbers as entities.
 * The payload shapes below are copied from live `/api/ask/*` responses, not invented.

*/

//  exactly the row shape returned by /api/ask/metabolite_outcome (verified live 2026-08-15)
const METABOLITE_OUTCOME = {
  question: "metabolite_outcome",
  metabolite: "butyrate",
  outcome: "colorectal cancer",
  n_direct: 3,
  outcome_edges: [
    { edge_type: "NEGATIVELY_ASSOCIATED_WITH", support: 130, strength_tier: "high",
      pmid: "22517765", sentence: "Butyrate ... protective effects", n_pmids: 130,
      conditions: [], b_pmids: ["22517765"], b_sentences: ["Butyrate ... protective effects"] },
    { edge_type: "ASSOCIATED_WITH", support: 2, strength_tier: "low",
      pmid: "35752764", sentence: "…", n_pmids: 2, conditions: [],
      b_pmids: ["35752764"], b_sentences: ["…"] },
  ],
  producers: [
    { microbe: "roseburia", microbe_id: "NCBITaxon:841", edge_type: "PRODUCES", support: 1045 },
  ],
  receptors: [
    { receptor: "ffar2", receptor_id: "UniProtKB:O15552", edge_type: "ACTIVATES", support: 166 },
  ],
};

const band = (bs: ReturnType<typeof bandsFrom>, label: string) =>
  bs.find((b) => b.label === label);

describe("bandsFrom — naming", () => {
  it("never renders a PMID as an entity name", () => {
    const bands = bandsFrom(METABOLITE_OUTCOME);
    const names = bands.flatMap((b) => b.nodes.map((n) => n.name));
    expect(names.length).toBeGreaterThan(0);
    for (const n of names) {
      expect(n).not.toMatch(/^\d{6,9}$/);   //  a bare PMID
    }
  });

  it("names nameless edge rows after the payload subject the band is about", () => {
    const b = band(bandsFrom(METABOLITE_OUTCOME), "outcome edges");
    expect(b).toBeDefined();
    //   One, not two, since 2026-08-17. Both rows are nameless and both are named after the same
    //  subject ("colorectal cancer"), differing only in predicate — which is exactly the duplication

    //  predicates. The assertion moved with the behaviour rather than the behaviour being reverted.
    expect(b!.nodes.length).toBe(1);
    for (const n of b!.nodes) expect(n.name).toBe("colorectal cancer");
  });

  it("still reads real name fields when the row has one", () => {
    const bands = bandsFrom(METABOLITE_OUTCOME);
    expect(band(bands, "producers")!.nodes[0].name).toBe("roseburia");
    expect(band(bands, "receptors")!.nodes[0].name).toBe("ffar2");
  });

  it("keeps the evidence attached so a hop can be opened", () => {
    const b = band(bandsFrom(METABOLITE_OUTCOME), "outcome edges")!;
    expect(b.nodes[0].pmids).toContain("22517765");
    expect(b.nodes[0].sentences.length).toBeGreaterThan(0);
  });

  it("carries edge_type and support through to the chip", () => {
    const b = band(bandsFrom(METABOLITE_OUTCOME), "outcome edges")!;
    //  `edgeType` is the FIRST predicate seen; `edgeTypes` carries all of them, and `support` is now
    //  the entity's total across predicates (130 + 2) rather than one predicate's count.
    expect(b.nodes[0].edgeType).toBe("NEGATIVELY_ASSOCIATED_WITH");
    expect(b.nodes[0].edgeTypes).toEqual([
      { type: "NEGATIVELY_ASSOCIATED_WITH", support: 130 },
      { type: "ASSOCIATED_WITH", support: 2 },
    ]);
    expect(b.nodes[0].support).toBe(132);
  });
});

describe("bandsFrom — classes", () => {
  it("classes a transporter band as Transporter, not Receptor", () => {
    const bands = bandsFrom({
      metabolite: "butyrate",
      transporters: [{ transporter: "slc16a1", edge_type: "TRANSPORTED_BY", support: 4 }],
    });
    const b = band(bands, "transporters");
    expect(b).toBeDefined();
    expect(b!.nodes[0].name).toBe("slc16a1");
    expect(b!.nodes[0].cls).toBe("Transporter");
  });

  it("prefers an explicit node_class over the label guess", () => {
    const bands = bandsFrom({
      receptors: [{ entity: "il6", node_class: "Cytokine", edge_type: "INDUCES" }],
    });
    expect(band(bands, "receptors")!.nodes[0].cls).toBe("Cytokine");
  });

  it("drops rows that have neither a name nor a payload subject", () => {
    const bands = bandsFrom({ things: [{ support: 3 }, { support: 4 }] });
    expect(band(bands, "things")).toBeUndefined();
  });
});

//  ── merging one entity's predicates ───────────────────────────────────────────────
//  Operator-reported: a melanoma query returned `pd-1` three times — once per predicate — so a band
//  of 11 chips actually named four receptors. These assert the merge folds the chips WITHOUT losing
//  the predicate split, which is a conditional-truth signal the graph deliberately preserves.
describe("mergeByName", () => {
  const n = (name: string, edgeType: string, support: number,
             pmids: string[] = [], sentences: string[] = []) =>
    ({ name, cls: "Receptor" as const, edgeType, support, pmids, sentences });

  it("folds one entity's predicates into a single chip", () => {
    const out = mergeByName([
      n("pd-1", "ASSOCIATED_WITH", 244),
      n("pd-1", "NEGATIVELY_ASSOCIATED_WITH", 22),
      n("pd-1", "POSITIVELY_ASSOCIATED_WITH", 22),
      n("ctla-4", "ASSOCIATED_WITH", 74),
    ]);
    expect(out.map((x) => x.name)).toEqual(["pd-1", "ctla-4"]);
  });

  it(" KEEPS every predicate rather than collapsing to one", () => {
    //  A positive and a negative association on the same pair is conditional truth.
    //  Collapsing them would silently adjudicate a disagreement the graph refuses to resolve.
    const [pd1] = mergeByName([
      n("pd-1", "ASSOCIATED_WITH", 244),
      n("pd-1", "NEGATIVELY_ASSOCIATED_WITH", 22),
      n("pd-1", "POSITIVELY_ASSOCIATED_WITH", 22),
    ]);
    expect(pd1.edgeTypes?.map((e) => e.type).sort()).toEqual(
      ["ASSOCIATED_WITH", "NEGATIVELY_ASSOCIATED_WITH", "POSITIVELY_ASSOCIATED_WITH"]);
    expect(pd1.support).toBe(288);
  });

  it("sums support per predicate when a predicate repeats", () => {
    const [x] = mergeByName([n("a", "ASSOCIATED_WITH", 3), n("a", "ASSOCIATED_WITH", 4)]);
    expect(x.edgeTypes).toEqual([{ type: "ASSOCIATED_WITH", support: 7 }]);
  });

  it(" keeps pmids index-aligned with their sentences", () => {
    //  The detail panel reads `sentences[i]` for `pmids[i]`. A merge that appended the two arrays
    //  independently would attach the wrong sentence to a PMID — the one error this product cannot
    //  make, and invisible in the UI because both halves would still look plausible.
    const [x] = mergeByName([
      n("a", "ASSOCIATED_WITH", 1, ["111"], ["first"]),
      n("a", "POSITIVELY_ASSOCIATED_WITH", 1, ["222"], ["second"]),
    ]);
    expect(x.pmids).toEqual(["111", "222"]);
    expect(x.sentences).toEqual(["first", "second"]);
  });

  it("de-duplicates a pmid seen under two predicates", () => {
    const [x] = mergeByName([
      n("a", "ASSOCIATED_WITH", 1, ["111"], ["same"]),
      n("a", "NEGATIVELY_ASSOCIATED_WITH", 1, ["111"], ["same"]),
    ]);
    expect(x.pmids).toEqual(["111"]);
    expect(x.sentences).toEqual(["same"]);
  });

  it("orders the strongest entity first", () => {
    const out = mergeByName([n("weak", "ASSOCIATED_WITH", 2), n("strong", "ASSOCIATED_WITH", 90)]);
    expect(out[0].name).toBe("strong");
  });
});

describe("subjectsOf", () => {
  it("returns the entity a query was ABOUT, which is never a row", () => {
    //  `{outcome: "melanoma"}` is a scalar on the payload; a chain built from rows cannot contain it,
    //  which is why "Focus in 3D" lit everything except the thing the user asked about.
    expect(subjectsOf({ outcome: "melanoma", rows: [] })).toEqual(["melanoma"]);
  });

  it("ignores non-string and blank subjects", () => {
    expect(subjectsOf({ outcome: "", metabolite: null, receptor: 7 } as any)).toEqual([]);
  });
});
