import { describe, expect, it } from "vitest";
import { receiptItems } from "./EvidenceDrawer";
import type { PublicReceipt } from "../lib/api";

const MISSING = "This stored quotation could not be matched to the licensed article's main prose.";
const COPYRIGHT = "This sentence is not in the PubMed abstract and no openly licensed full text covers it, so it is not reproduced.";
const r = (pmid: string, status: string, reason = ""): PublicReceipt =>
  ({ pmid, permission_status: status, permission_reason: reason } as unknown as PublicReceipt);

describe("receipt items", () => {
  it("folds withheld sentences of one paper and reason into one card and drops nothing", () => {
    const receipts = [r("1", "permitted_quote"), r("1", "citation_only", MISSING), r("2", "citation_only", COPYRIGHT),
                      r("1", "citation_only", MISSING), r("1", "citation_only", COPYRIGHT)];
    const items = receiptItems(receipts.length, receipts);
    expect(items.map((i) => i.index)).toEqual([0, 1, 2, 4]);
    expect(items[1]).toEqual({ index: 1, folded: [3], quotedFromPaper: 1 });
    expect(items[3]).toEqual({ index: 4, folded: [], quotedFromPaper: 1 });   //  different reason, own card
    expect(items.flatMap((i) => [i.index, ...i.folded]).sort()).toEqual([0, 1, 2, 3, 4]);
  });

  it("keeps every receipt separate without public receipts (protected site)", () => {
    expect(receiptItems(3).map((i) => i.index)).toEqual([0, 1, 2]);
  });
});
