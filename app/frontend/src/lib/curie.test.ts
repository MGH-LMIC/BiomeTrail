import { describe, expect, it } from "vitest";
import { identifiersUrl, normaliseCurie, openCurie } from "./curie";

/*
 * The prefix map is Measured, not guessed — see `curie.ts` for the resolver transcript.
 * These tests pin the measurement so a future "tidy-up" cannot silently reintroduce the 45.9%
 * 404 rate by normalising prefixes that were already correct.

*/

describe("normaliseCurie — the two prefixes measured to 400 on identifiers.org", () => {
  it("rewrites NCBITaxon to taxonomy (3,092 nodes, 36.0% of the graph)", () => {
    expect(normaliseCurie("NCBITaxon:1265")).toBe("taxonomy:1265");
  });

  it("rewrites UniProtKB to uniprot (853 nodes, 9.9%)", () => {
    expect(normaliseCurie("UniProtKB:O14843")).toBe("uniprot:O14843");
  });

  //  Enzyme groundings entered the graph only when the lane was restored on 2026-08-07. `EC:` was
  //  NOT in the population when the first ten prefixes were measured, so it went untested — and it
  //  400s. Without this, every one of ~1,876 enzyme node clicks would have failed.
  it("rewrites EC to ec-code (the restored Enzyme lane)", () => {
    expect(normaliseCurie("EC:3.5.1.98")).toBe("ec-code:3.5.1.98");
    expect(normaliseCurie("EC:3.5.1.24")).toBe("ec-code:3.5.1.24");
    expect(identifiersUrl("EC:3.5.1.98")).toBe("https://identifiers.org/ec-code:3.5.1.98");
  });

  it.each([
    "CHEBI:30089", "GO:0042310", "MONDO:0005148", "HP:0001250",
    "DOID:9452", "Reactome:R-HSA-109582", "WikiPathways:WP100", "UniProt:P05231",
  ])("leaves %s unchanged — measured 200 as-is", (c) => {
    expect(normaliseCurie(c)).toBe(c);
  });

  it("rewrites ONLY the leading prefix, never the accession", () => {
    expect(normaliseCurie("NCBITaxon:NCBITaxon:9")).toBe("taxonomy:NCBITaxon:9");
  });

  it("leaves a value with no delimiter alone", () => {
    expect(normaliseCurie("acetate")).toBe("acetate");
  });
});

describe("identifiersUrl", () => {
  it("builds a resolver URL from a normalised CURIE", () => {
    expect(identifiersUrl("NCBITaxon:1265")).toBe("https://identifiers.org/taxonomy:1265");
  });

  it("passes an already-correct prefix through", () => {
    expect(identifiersUrl("CHEBI:30089")).toBe("https://identifiers.org/CHEBI:30089");
  });

  //  Grounding contract is exact-match-or-null: a surface with no mirror entry mints no node, and
  //  by the same rule it mints no link. Never guess an id.
  it.each([null, undefined, "", "   "])("returns null for %p rather than guessing", (v) => {
    expect(identifiersUrl(v as string | null)).toBeNull();
  });

  it("returns null for a bare display name carrying no prefix", () => {
    expect(identifiersUrl("acetate")).toBeNull();
  });

  it("returns null when the delimiter is leading (no prefix to map)", () => {
    expect(identifiersUrl(":1265")).toBeNull();
  });
});

describe("openCurie", () => {
  it("reports false and opens nothing when the node carries no identifier", () => {
    const calls: unknown[][] = [];
    const orig = globalThis.window;
    // @ts-expect-error — minimal window stub for this assertion
    globalThis.window = { open: (...a: unknown[]) => { calls.push(a); return null; } };
    expect(openCurie(null)).toBe(false);
    expect(calls).toHaveLength(0);
    globalThis.window = orig;
  });

  it("opens the resolver with noopener,noreferrer", () => {
    const calls: unknown[][] = [];
    const orig = globalThis.window;
    // @ts-expect-error — minimal window stub for this assertion
    globalThis.window = { open: (...a: unknown[]) => { calls.push(a); return null; } };
    expect(openCurie("UniProtKB:P05231")).toBe(true);
    expect(calls[0]).toEqual([
      "https://identifiers.org/uniprot:P05231", "_blank", "noopener,noreferrer",
    ]);
    globalThis.window = orig;
  });
});
