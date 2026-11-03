/*
 * The renderer is only useful if it handles what the WRITER actually emits — so these fixtures are
 * lifted verbatim from a live `/api/ask/nl` answer, not invented.
 *  The case that matters most is the citation group. A cited answer whose citations are inert
 * text still makes the reader do the lookup by hand, which is the whole thing this graph exists to
 * remove. `(PMID 36042372)` must become a real PubMed anchor, and a MULTI-pmid group
 * `(PMID 36387258, 26100814, 35832644)` must become one anchor PER pmid — the format the model
 * chooses, not the one the author imagined (the same lesson that cost `_CITE_RE` a silent failure
 * server-side).

*/
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { Markdown } from "./Markdown";

const html = (t: string) => renderToStaticMarkup(React.createElement(Markdown, { text: t }));

describe("Markdown", () => {
  it("linkifies a single PMID to PubMed", () => {
    const h = html("CRC is a malignancy (PMID 40340623).");
    expect(h).toContain('href="https://pubmed.ncbi.nlm.nih.gov/40340623/"');
    expect(h).toContain("40340623");
  });

  it("emits one anchor per PMID in a multi-pmid group", () => {
    const h = html("TMAO is associated (PMID 36387258, 26100814, 35832644).");
    for (const p of ["36387258", "26100814", "35832644"]) {
      expect(h).toContain(`https://pubmed.ncbi.nlm.nih.gov/${p}/`);
    }
    expect((h.match(/<a /g) || []).length).toBe(3);
  });

  it("never links a record token when the answer was given no records", () => {
    expect(html("Obeticholic acid [DrugCentral: 5155].")).not.toContain("drugcard");
  });

  it("links dataset-record tokens to their own source, not to PubMed", () => {
    const h = renderToStaticMarkup(React.createElement(Markdown, {
      text: "- HMDB reports butyrate in cocoa [FooDB: FDB031031]. Obeticholic acid [DrugCentral: 5155].",
      knownRecords: new Set(["FooDB:FDB031031", "DrugCentral:5155"]) }));
    expect(h).toContain('href="https://foodb.ca/compounds/FDB031031"');
    expect(h).toContain('href="https://drugcentral.org/drugcard/5155"');
    expect(h).not.toContain("pubmed.ncbi.nlm.nih.gov/FDB031031");
  });

  it("does not link a record id the answer was not given", () => {
    const h = renderToStaticMarkup(React.createElement(Markdown, {
      text: "Obeticholic acid [DrugCentral: 5155]. Invented [DrugCentral: 9999].",
      knownRecords: new Set(["DrugCentral:5155"]) }));
    expect(h).toContain('href="https://drugcentral.org/drugcard/5155"');
    expect(h).not.toContain("drugcard/9999");
    expect(h).toContain("DrugCentral: 9999 — unverified");
  });

  it("renders bold section heads and italic binomials", () => {
    const h = html("**Causes** — *Fusobacterium nucleatum* is enriched.");
    expect(h).toContain("<strong>Causes</strong>");
    expect(h).toContain("<em>Fusobacterium nucleatum</em>");
  });

  it("does not read **bold** as two empty italics", () => {
    const h = html("**Butyrate**");
    expect(h).toContain("<strong>Butyrate</strong>");
    expect(h).not.toContain("<em></em>");
  });

  it("builds a list from the writer's `*   ` bullets and nests on indent", () => {
    const h = html("*   **Butyrate:** protective.\n    *   Sub point here.");
    expect(h).toContain("<ul");
    expect((h.match(/<li/g) || []).length).toBe(2);
    expect(h).toContain("margin-left:16px");
  });

  it("never emits raw asterisks once parsed", () => {
    const h = html("*   **TMAO:** Positively associated with CRC (PMID 26100814).");
    expect(h).not.toContain("**");
  });

  it("keeps paragraphs separate and joins wrapped continuation lines", () => {
    const h = html("First para line one\ncontinues here.\n\n**Second**");
    expect(h).toContain("continues here.");
    expect((h.match(/<p /g) || []).length).toBe(2);
  });

  it("is inert on empty input rather than throwing", () => {
    expect(html("")).toContain("md");
  });
});
