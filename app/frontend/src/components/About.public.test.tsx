import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
vi.mock("../lib/audience", () => ({ IS_PUBLIC: true }));
vi.mock("../lib/api", () => ({ api: { publicMetadata: () => null } }));
import { About } from "./About";

describe("public About preserves the shared narrative", () => {
  it("keeps every original story step, actual graph counts and implementation credit", () => {
    const html = renderToStaticMarkup(<About onClose={() => {}} onOpenAsk={() => {}} meta={{ nodes: 16523, links: 162155 }} />);
    expect(html).toContain("Microbe–disease associations are black boxes");
    expect(html).toContain("Put the missing middle back");
    expect(html).toContain("16,523"); expect(html).toContain("162,155");
    expect(html).toMatch(/<a[^>]+href="https:\/\/github\.com\/junjslee"[^>]*>Junseong Lee<\/a>/);
    expect(html).toContain("Lead Developer &amp; System Architect");
    expect(html).toContain("Citations and source terms");
  });
  it("keeps the complete About and notices without an Ask entry point", () => {
    const html = renderToStaticMarkup(<About onClose={() => {}} meta={{ nodes: 16523, links: 162155 }} />);
    expect(html).not.toContain("Ask a question →");
    expect(html).toContain("Explore the graph →");
    expect(html).toContain("Junseong Lee");
    expect(html).toContain("Citations and source terms");
    expect(html).toContain("Microbe–disease associations are black boxes");
  });
});
