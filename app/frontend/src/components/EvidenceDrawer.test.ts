import { describe, it, expect } from "vitest";
import { rowsClickedFirst } from "./EvidenceDrawer";

/*
 * The drill-down's first receipt must belong to the relation the reader clicked.
 * The shapes below are trimmed from a live `/api/evidence?src=acetate&dst=colitis` response
 *, including its actual row order: `ASSOCIATED_WITH` (support 3) came back first,
 * while the link a reader clicks on the graph is `NEGATIVELY_ASSOCIATED_WITH` (support 40).
 * That is the mismatch these tests lock shut.

*/
const ACETATE_COLITIS = [
  { edge_type: "ASSOCIATED_WITH", support: 3 },
  { edge_type: "POSITIVELY_ASSOCIATED_WITH", support: 7 },
  { edge_type: "NEGATIVELY_ASSOCIATED_WITH", support: 40 },
];

describe("rowsClickedFirst", () => {
  it("lifts the clicked relation to the top", () => {
    const out = rowsClickedFirst(ACETATE_COLITIS, "NEGATIVELY_ASSOCIATED_WITH");
    expect(out[0]).toEqual({ edge_type: "NEGATIVELY_ASSOCIATED_WITH", support: 40 });
  });

  it("keeps every other row, in the order the API sent them", () => {
    const out = rowsClickedFirst(ACETATE_COLITIS, "NEGATIVELY_ASSOCIATED_WITH");
    expect(out).toHaveLength(ACETATE_COLITIS.length);
    expect(out.slice(1).map((e) => e.edge_type))
      .toEqual(["ASSOCIATED_WITH", "POSITIVELY_ASSOCIATED_WITH"]);
  });

  it("drops nothing and invents nothing — it is a permutation", () => {
    const out = rowsClickedFirst(ACETATE_COLITIS, "POSITIVELY_ASSOCIATED_WITH");
    expect([...out].sort((a, b) => a.support - b.support))
      .toEqual([...ACETATE_COLITIS].sort((a, b) => a.support - b.support));
  });

  it("is a no-op when the clicked relation is already first", () => {
    const out = rowsClickedFirst(ACETATE_COLITIS, "ASSOCIATED_WITH");
    expect(out).toEqual(ACETATE_COLITIS);
  });

  it("is a no-op when the pair carries only one relation", () => {
    const one = [{ edge_type: "PRODUCES", support: 40 }];
    expect(rowsClickedFirst(one, "PRODUCES")).toEqual(one);
  });

  it("leaves the order alone when the clicked type is absent or unknown", () => {
    //  An edge_type the payload does not carry must not silently reorder anything, and must not
    //  drop a row: the reader still needs to see what the pair DOES have.
    expect(rowsClickedFirst(ACETATE_COLITIS, "INHIBITS")).toEqual(ACETATE_COLITIS);
    expect(rowsClickedFirst(ACETATE_COLITIS, undefined)).toEqual(ACETATE_COLITIS);
  });

  it("does not mutate the array it was given", () => {
    const input = [...ACETATE_COLITIS];
    rowsClickedFirst(input, "NEGATIVELY_ASSOCIATED_WITH");
    expect(input.map((e) => e.edge_type))
      .toEqual(["ASSOCIATED_WITH", "POSITIVELY_ASSOCIATED_WITH", "NEGATIVELY_ASSOCIATED_WITH"]);
  });

  it("handles an empty payload", () => {
    expect(rowsClickedFirst([], "PRODUCES")).toEqual([]);
  });
});
