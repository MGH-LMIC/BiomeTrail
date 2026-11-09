import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { Onboarding } from "./Onboarding";

const noop = () => {};
describe("first-visit guide", () => {
  it("states the three points, both quick starts and a live quoted share", () => {
    const html = renderToStaticMarkup(<Onboarding quoted={0.92162} askLabel="Custom question" onClose={noop} onExplorePath={noop} onAsk={noop} />);
    for (const text of ["Welcome to BiomeTrail", "A Mechanistic, Condition-Aware Microbiome Knowledge Graph",
                        "Mechanistic causal paths", "Condition-aware context", "Literature provenance",
                        "92.2% of the cited sentences in this release are quoted verbatim", "Butyrate → colitis", "Probiotics &amp; metabolic health", "Start exploring"])
      expect(html).toContain(text);
    expect(html).toContain('role="dialog"'); expect(html).toContain('aria-modal="true"');
  });
  it("omits the percentage rather than inventing one when counts are unavailable", () => {
    const html = renderToStaticMarkup(<Onboarding quoted={null} askLabel="x" onClose={noop} onExplorePath={noop} onAsk={noop} />);
    expect(html).toContain("Every relationship cites its PMID and source sentence.");
    expect(html).not.toMatch(/\d% of the cited/);
  });
  it("keeps exploration and receipt context when Ask is unavailable", () => {
    const html = renderToStaticMarkup(<Onboarding quoted={0.9} askLabel="Custom question" onClose={noop} onExplorePath={noop} />);
    expect(html).toContain("Butyrate → colitis");
    expect(html).toContain("Literature provenance");
    expect(html).toContain("Start exploring");
    expect(html).not.toContain("Probiotics &amp; metabolic health");
    expect(html).not.toContain("Custom question");
    expect(html).not.toContain("Answers to custom questions");
  });
});
