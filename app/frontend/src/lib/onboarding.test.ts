import { describe, expect, it } from "vitest";
import { GUIDE_KEY, guideSeen, markGuideSeen, quotedShare } from "./onboarding";

function memory() { const m = new Map<string, string>(); return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) }; }
const throwing = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };

describe("first-visit guide flag", () => {
  it("is unseen until marked, under the agreed key", () => {
    const s = memory();
    expect(guideSeen(s)).toBe(false);
    markGuideSeen(s);
    expect(guideSeen(s)).toBe(true) ; expect(s.getItem(GUIDE_KEY)).toBe("1");
  });
  it("never throws when storage is blocked or absent", () => {
    expect(guideSeen(throwing)).toBe(false); expect(() => markGuideSeen(throwing)).not.toThrow();
    expect(guideSeen(null)).toBe(false);
  });
  it("computes the quoted share from the release's own counts", () => {
    expect(quotedShare({ permitted_quotes: 369249, citation_only: 31398 })).toBeCloseTo(0.9216, 4);
    expect(quotedShare(null)).toBeNull(); expect(quotedShare({ permitted_quotes: 0, citation_only: 0 })).toBeNull();
  });
});
