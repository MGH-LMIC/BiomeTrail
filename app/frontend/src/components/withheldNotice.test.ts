import { describe, expect, it } from "vitest";
import { withheldNotice } from "./EvidenceDrawer";

describe("withheld quotation notice", () => {
  it("names the reason in three honest categories and never claims validation", () => {
    const copyright = withheldNotice("This sentence is not in the PubMed abstract and no openly licensed full text covers it, so it is not reproduced.");
    const missing = withheldNotice("This stored quotation could not be matched to the licensed article's main prose.");
    const capped = withheldNotice("This sentence is in the PubMed abstract, but excerpts already shown from this abstract reach the short-quotation limit.");
    expect(copyright.heading).toBe("Quote held back · publisher copyright");
    expect(missing.heading).toContain("not found in the open-access text");
    expect(capped.heading).toBe("Quote limit reached for this abstract");
    for (const notice of [copyright, missing, capped]) expect(`${notice.heading} ${notice.body}`).not.toMatch(/validated|verified from/i);
  });
});
