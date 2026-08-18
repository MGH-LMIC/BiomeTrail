/**
 * ABOUT — what SanoMap is, for someone who has never heard of it.
 *  Every claim on this page is constrained by `the project documentation` §0, and the constraint is not stylistic.
 * Per-edge verbatim provenance is NOT ours and never was: MINERVA grounds every relationship in a
 * source sentence, SemMedDB ships a `SENTENCE` column across ~130M predications, GNBR ships a
 * tokenized sentence field, INDRA hashes evidence text, and `biolink:supporting_text` is a
 * STANDARD FIELD for exactly this. A content hash over evidence is INDRA's idea. "Standards cannot
 * express this" is false.
 * So the words "first", "unique", "only", and "nobody else" must never appear here about
 * provenance. What survives scrutiny is a SCOPE claim plus an ENFORCEMENT claim:
 *   SCOPE       — that provenance model applied to the receptor-typed microbe→host interface,
 *                 a layer no existing microbiome KG types. MINERVA has zero metabolite/receptor/
 *                 pathway nodes; GNBR has no microbes; BioMedGraphica carries 2.6M microbiota nodes
 *                 and no microbe→metabolite edge at all.
 *   ENFORCEMENT — `validate_edge` RAISES unless the condition span is verbatim in the cited
 *                 sentence. Biolink DECLARES `supporting_text`; we fail the build. Rare, not first.
 * This page is the MARKETING surface, so plain language is correct here (per the tone rule that
 * reserves accessibility for the marketing tier). Plain does not mean loose: every number below is
 * one this project measured, and the limitations panel is not optional garnish — a page that sells
 * trustworthiness while hiding the error rate is the one thing this product cannot do.
 */

import { LAYER_ORDER } from "../lib/spine";

/**
 *  The numbers come from the same source the canvas uses, and that choice has one measured reason.
 * They were hardcoded ("16,509 / 162,159 / 8") and would have gone stale the next time the graph
 * was rebuilt — on a page whose entire argument is that this project does not assert things it
 * cannot show.
 *  The obvious fix was wrong. `/api/stats` is cheap and always available, so summing its label
 * counts looks like the right source — but measured 2026-08-17 it yields **16,525** non-Paper nodes
 * where the graph reports **16,509**. The 16-node gap is orphans: the layout only carries nodes
 * that appear in a link. Two surfaces computing "how big is this graph" by different routes and
 * disagreeing by 16 is precisely the `lane UNMEASURED` defect (`/api/evidence` read one table while
 * the dashboard joined another), and it would surface as an About page contradicting the header
 * chip three inches above it.
 * So About renders `full.meta` — the payload the canvas and the header already read — and renders
 * NOTHING when it is absent. A missing number is honest; a number from a second source that
 * disagrees with the one beside it is not.
 * The layer count is derived from `LAYER_ORDER`, the constant the renderer actually stacks by, so
 * adding a ninth plane updates this page for free.
 */
export type AboutMeta = { nodes: number; links: number };

function lanes(meta: AboutMeta | null): { n: string; label: string }[] {
  if (!meta) return [];
  return [
    { n: meta.nodes.toLocaleString(), label: "entities" },
    { n: meta.links.toLocaleString(), label: "cited relationships" },
    { n: String(LAYER_ORDER.length), label: "causal layers" },
  ];
}

function Card({ kicker, title, children }:
              { kicker: string; title: string; children: React.ReactNode }) {
  return (
    <section className="card" style={{ padding: "var(--s4)" }}>
      <div className="lbl" style={{ color: "var(--accent)" }}>{kicker}</div>
      <h3 style={{ margin: "var(--s1) 0 var(--s2)", fontSize: "var(--fs-lg)", fontWeight: 650,
                   letterSpacing: "-.01em" }}>{title}</h3>
      <div className="muted" style={{ fontSize: "var(--fs-sm)", lineHeight: 1.65 }}>{children}</div>
    </section>
  );
}

export function About({ onClose, onOpenAsk, meta }:
                      { onClose: () => void; onOpenAsk: () => void;
                        /** `full.meta` — null until the whole-graph payload has loaded, which is
                         *  the normal state in traversal/ego mode. The stat row is then omitted
                         *  rather than filled with placeholders. */
                        meta: AboutMeta | null }) {
  const stats = lanes(meta);
  return (
    <aside className="fade-in" style={{
      position: "absolute", inset: 0, zIndex: 25, background: "var(--bg)",
      display: "flex", flexDirection: "column",
    }}>
      <header style={{
        display: "flex", alignItems: "center", gap: "var(--s3)",
        padding: "var(--s3) var(--s4)", borderBottom: "1px solid var(--line)",
        background: "var(--panel)", flex: "0 0 auto",
      }}>
        <strong style={{ fontSize: "var(--fs-lg)" }}>About SanoMap</strong>
        <button className="btn" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
      </header>

      <div style={{ flex: 1, overflow: "auto", padding: "var(--s5)" }}>
        <div style={{ maxWidth: 760, margin: "0 auto", display: "grid", gap: "var(--s4)" }}>

          {/* The one-sentence answer. If a reader leaves after this paragraph, it has to have
              carried the whole idea. */}
          <div>
            <h2 style={{ margin: 0, fontSize: 26, fontWeight: 660, letterSpacing: "-.02em",
                         lineHeight: 1.25 }}>
              A map of how gut microbes reach human biology — where every link shows the sentence
              it came from.
            </h2>
            <p className="muted" style={{ marginTop: "var(--s3)", fontSize: 15, lineHeight: 1.7 }}>
              Microbes in the gut make molecules. Those molecules bind human receptors. Those
              receptors drive pathways that end in health outcomes. SanoMap lays that chain out as a
              graph you can walk — and behind every single arrow sits a published sentence, its
              PubMed ID, and the exact words that asserted it.
            </p>
            {stats.length > 0 && (
            <div style={{ display: "flex", gap: "var(--s4)", marginTop: "var(--s4)",
                          flexWrap: "wrap" }}>
              {stats.map((l) => (
                <div key={l.label}>
                  <div style={{ fontSize: 22, fontWeight: 660 }}>{l.n}</div>
                  <div className="dim" style={{ fontSize: "var(--fs-xs)",
                                                textTransform: "uppercase",
                                                letterSpacing: ".06em" }}>{l.label}</div>
                </div>
              ))}
            </div>
            )}
          </div>

          <Card kicker="the problem" title="Most biomedical graphs lose the evidence">
            A knowledge graph is usually built by merging existing databases. That is fast, and it
            costs you the reason: an edge arrives tagged with which database it came from, not with
            what anyone actually observed. When the graph says <em>butyrate protects against
            colorectal cancer</em>, you cannot see whether that rests on a mouse study, a
            correlation in 30 patients, or a sentence someone misread.
          </Card>

          <Card kicker="what we do differently" title="Relations are read out of sentences, and the sentence stays attached">
            Every edge here was extracted from a specific sentence in a specific paper, and that
            sentence travels with the edge into the graph. Click any relationship and you get the
            PubMed ID and the verbatim text — not a summary, not a paraphrase, the words themselves.
            {" "}
            <strong>The gate is enforced at build time, not promised:</strong> when an edge records
            the conditions a finding held under, that span has to appear verbatim in the cited
            sentence or the build fails. Nothing gets in on trust.
          </Card>

          {/* The honest novelty paragraph. Scope, not provenance. See the header note. */}
          <Card kicker="where this is new" title="The layer in between">
            Sentence-level provenance itself is not new — several resources keep source sentences,
            and the standards even have a field for it. What is thin on the ground is anyone
            applying it to the <strong>mechanistic interior</strong>: the metabolites, enzymes,
            transporters, receptors and cytokines that sit between a microbe and an outcome. Graphs
            that cover microbes tend to jump straight from organism to disease. SanoMap types that
            middle layer and cites it edge by edge, which is what makes a question like{" "}
            <em>which receptor does this organism reach, and through what molecule?</em> answerable
            at all.
          </Card>

          <Card kicker="how to use it" title="Three ways in">
            <strong>The graph</strong> — height is meaning. Each entity sits on its own causal
            layer, so the map reads top to bottom the way the biology runs.<br />
            <strong>Ask a question</strong> — type in plain language. The question is routed to one
            of the graph's own queries and the answer is written only from the rows that query
            returned, so every claim comes back with its citation, and anything the graph does not
            cover is declined instead of guessed.<br />
            <strong>Dashboard</strong> — profile whatever slice you have loaded: which lanes, which
            entity classes, where the evidence is thin.
          </Card>

          {/* Not a footnote. A product that sells verifiability and hides its error rate has
              undermined the only thing it was selling. */}
          <Card kicker="what it cannot do" title="Limits, stated up front">
            This is an extraction pipeline, so it makes extraction mistakes. Per-lane accuracy is
            measured and published inside the app — open any edge and it tells you how reliable its
            lane was found to be, from about 72% to 91% depending on the lane. The enzyme lane is
            the weakest: roughly one entity link in five there is mis-bound.
            <br /><br />
            It organises published biology; it does not discover new biology and it does not give
            clinical advice. Where studies disagree, both sides are kept and shown side by side —
            opposing findings in biology are often context-dependent truths, and quietly deleting
            one would destroy real mechanism. <strong>Read the sentence before relying on a
            row.</strong>
          </Card>

          <div style={{ display: "flex", gap: "var(--s3)", flexWrap: "wrap",
                        paddingTop: "var(--s2)" }}>
            <button className="btn" onClick={onOpenAsk}>Ask a question →</button>
            <button className="btn" onClick={onClose}>Explore the graph →</button>
          </div>
        </div>
      </div>
    </aside>
  );
}
