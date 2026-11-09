import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { Filters } from "./Sidebar";

const props = {
  nodes: [], links: [], totalNodes: 16523, totalLinks: 162155,
  filters: { tier: "all", lane: "all", ms: "all", minDeg: 1, minSupport: 1 } as Filters,
  setFilters: () => {}, onClose: () => {},
};
afterEach(() => { vi.unstubAllGlobals(); vi.resetModules(); });

describe("Breakdown without Ask-backed queries", () => {
  it("disables only the Ask-backed conflict tab in a browsing-only build", async () => {
    vi.stubGlobal("__PUBLIC_ASK_ENABLED__", false);
    vi.resetModules();
    const { Dashboard } = await import("./Dashboard");
    const html = renderToStaticMarkup(<Dashboard {...props} />);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Where studies disagree<\/button>/);
    expect(html).toContain("What&#x27;s in here");
    expect(html).toContain("Best covered");
    expect(html).toContain("Evidence &amp; trust");
    expect(html).toContain("Where this comes from");
    expect((html.match(/disabled=""/g) || []).length).toBe(1);
  });
  it("preserves the enabled conflict tab by default", async () => {
    const { Dashboard } = await import("./Dashboard");
    const html = renderToStaticMarkup(<Dashboard {...props} />);
    expect(html).toContain("Where studies disagree");
    expect(html).not.toContain('disabled=""');
  });
});
