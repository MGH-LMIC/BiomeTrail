import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { INITIAL_BOUNDARY, publicBoundaryReducer } from "./PublicBoundary";
import { CitationAttribution, EvidenceQuote } from "./components/EvidenceDrawer";
import { safePublicUrl } from "./lib/publicLinks";
import type { PublicReceipt } from "./lib/api";

const excerpt = '<img src=x onerror="alert(1)"> & source words.';
const citation: PublicReceipt = {
  pmid: "123", title: "Source <script>alert(1)</script>", authors: ["A. Author"], year: 2024,
  source_url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/", license: "CC BY 4.0",
  license_url: "https://creativecommons.org/licenses/by/4.0/", copyright: "© Author",
  change_note: "Verbatim excerpt; source terms retained.",
  permission_status: "permitted_quote", permission_reason: "Explicit source license verified",
};

describe("shared citation presentation", () => {
  it("preserves literal source words without interpreting HTML", () => {
    const quote = renderToStaticMarkup(<EvidenceQuote text={excerpt} />);
    expect(quote).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt; &amp; source words.");
    expect(quote).not.toContain("<img");
  });
  it("renders complete licensed attribution in the shared evidence drawer", () => {
    const html = renderToStaticMarkup(<CitationAttribution citation={citation} />);
    expect(html).not.toContain("<script>");
    for (const text of ["A. Author", "CC BY 4.0", citation.copyright!, citation.change_note!]) expect(html).toContain(text);
    expect(html).toContain("noopener noreferrer");
  });
  it.each([
    "javascript:alert(1)", "data:text/html,boom", "http://pmc.ncbi.nlm.nih.gov/a",
    "https://pmc.ncbi.nlm.nih.gov.evil.test/a", "https://evil.test/a",
    "https://user:secret@pmc.ncbi.nlm.nih.gov/a", "https://pmc.ncbi.nlm.nih.gov:8443/a",
    "//pmc.ncbi.nlm.nih.gov/a",
  ])("refuses an unapproved citation link: %s", (url) => { expect(safePublicUrl(url)).toBeNull(); });
  it("allows reviewed source and license URLs", () => {
    expect(safePublicUrl(citation.source_url)).toBe(citation.source_url);
    expect(safePublicUrl(citation.license_url!)).toBe(citation.license_url);
  });
});

describe("shared App public boundary", () => {
  it("requires a health check before the shared App can mount", () => {
    expect(INITIAL_BOUNDARY.phase).toBe("checking");
    expect(publicBoundaryReducer(INITIAL_BOUNDARY, { type: "ready", generation: 0 }).phase).toBe("ready");
  });
  it("invalidates a late healthy response when shutdown has unmounted the app", () => {
    const off = publicBoundaryReducer({ ...INITIAL_BOUNDARY, phase: "ready" }, { type: "off", generation: 0, message: "Paused" });
    expect(off.phase).toBe("off");
    expect(publicBoundaryReducer(off, { type: "ready", generation: 0 })).toBe(off);
  });
  it("keeps an old session's failure from disabling a fresh retry", () => {
    const next = publicBoundaryReducer(INITIAL_BOUNDARY, { type: "retry" });
    expect(next.phase).toBe("checking");
    expect(next.generation).toBe(1);
    expect(publicBoundaryReducer(next, { type: "off", generation: 0, message: "Old failure" })).toBe(next);
  });
});
