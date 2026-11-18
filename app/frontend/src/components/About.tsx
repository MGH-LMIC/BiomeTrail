/*
 * ABOUT — what BiomeTrail is, for someone who has never heard of it.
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
 *  "0% CITATION FABRICATION" is not written on this page, and the omission is deliberate.
 * It was requested, it is arithmetically true of the evidence graph, and quoting it as a differentiator would
 * still mislead. `table1_generated.tex` records the V1 metric — cited PMIDs that do not resolve —
 * as `0.0%` for the evidence graph AND for all three comparators (`hhSMVone`, `hhLunaVone`, `hhSolVone`,
 * `hhTerraVone`). No model in that comparison invented an identifier, so citation EXISTENCE
 * discriminates nothing. The manuscript's §5 says so in as many words.
 * The result that does discriminate is the S3 stratum: pairs with zero co-occurrence anywhere in
 * PubMed. There the evidence graph answers `0/25` (`hhSMSthreekn`) and two general models answer `14/25` each
 * (`hhSolSthreekn`, `hhTerraSthreekn`). That is what Step 4 states, in those terms, because the
 * failure it describes is "cited a real paper that does not support the claim" — not fabrication.
 * Scrollytelling, and why it is hand-rolled. The step-to-visual binding is one `IntersectionObserver`
 * over four sections, ~40 lines. Reaching for a scroll-animation library here would add a dependency
 * to a bundle that already ships a 3D renderer, to do something the platform does natively. There is
 * no animation library, no scroll library, and no new package.json entry in this file.
 * Accessibility is not an afterthought on a scroll-driven page:
 *   · `prefers-reduced-motion` is honoured — every transition collapses to 0ms and the spine renders
 *     fully built rather than assembling.
 *   · The narrative is a plain document; the sticky panel is `aria-hidden` decoration. A screen
 *     reader gets the prose in order and never hears the visual state.
 *   · The Quick-summary view is a real toggle, not a print stylesheet: someone who wants the facts
 *     in twenty seconds should not have to scroll through a story to get them.

*/

import mghLogo from "../assets/mgh-logo.jpeg";
import { useEffect, useRef, useState } from "react";

import { CLASS_COLOR, LAYER_ORDER } from "../lib/spine";
import { IS_PUBLIC } from "../lib/audience";
import { api } from "../lib/api";

/*
 *  The numbers come from the same source the canvas uses, and that choice has one measured reason.
 * They were hardcoded ("16,509 / 162,159 / 8") and would have gone stale the next time the graph
 * was rebuilt — on a page whose entire argument is that this project does not assert things it
 * cannot show.
 *  The obvious fix was wrong. `/api/stats` is cheap and always available, so summing its label
 * counts looks like the right source — but measured 2026-08-17 it yields **16,525** non-Paper nodes
 * where the graph reports **16,509**. The 16-node gap is orphans: the layout only carries nodes
 * that appear in a link. Two surfaces computing "how big is this graph" by different routes and
 * disagreeing by 16 is precisely the `lane UNMEASURED` defect, and it would surface as an About
 * page contradicting the header chip three inches above it.
 * So About renders `full.meta` — the payload the canvas and the header already read — and renders
 * NOTHING when it is absent. A missing number is honest; a number from a second source that
 * disagrees with the one beside it is not.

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

/*
* One media query, read once and kept live. Everything animated below consults this.
*/
function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduced(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);
  return reduced;
}

/*
 * Which step is centred in the scroller.
 *  `root` is the panel, not the viewport. About renders inside `position:absolute; inset:0` and
 * scrolls an inner div, so an observer left on its default root would watch a viewport that never
 * scrolls and report step 0 for ever. This is the bug that makes hand-rolled scrollytelling look
 * broken, and it is invisible until the component is mounted inside a scrolling parent.

*/
function useActiveStep(count: number) {
  const [active, setActive] = useState(0);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stepRefs = useRef<(HTMLElement | null)[]>([]);

  useEffect(() => {
    const root = scrollRef.current;
    if (!root || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        //  The topmost intersecting step wins. Taking `entries[0]` instead would latch whichever
        //  element happened to fire last, which reads as the panel jumping backwards on fast scroll.
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (!visible.length) return;
        const idx = stepRefs.current.indexOf(visible[0].target as HTMLElement);
        if (idx >= 0) setActive(idx);
      },
      //  A band across the middle of the panel: a step becomes active when it reaches the centre,
      //  not when it first peeks in at the bottom.
      { root, rootMargin: "-45% 0px -45% 0px", threshold: 0 },
    );
    stepRefs.current.forEach((el) => el && io.observe(el));
    return () => io.disconnect();
  }, [count]);

  return { active, scrollRef, stepRefs };
}

/*
   STEP VISUALS. Each is a pure function of `on` (is this step active) and `reduced`.
   All four are plain divs and inline SVG — no canvas, no library, no images except the crest.
*/

const ease = (reduced: boolean, ms: number, delay = 0) =>
  reduced ? "none" : `all ${ms}ms cubic-bezier(.22,.7,.3,1) ${delay}ms`;

/*
* Step 1 — the two ends of a chain, and the unreadable gap between them.
*/
function VisualBlackBox({ on, reduced }: { on: boolean; reduced: boolean }) {
  const dash = { flex: 1, height: 2, background:
    "repeating-linear-gradient(90deg,var(--line-2) 0 6px,transparent 6px 12px)" } as const;
  return (
    <div style={{ display: "grid", gap: "var(--s4)", justifyItems: "center" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, width: "100%" }}>
        <Chip label="Microbe" color={CLASS_COLOR.Microbe} />
        <div style={dash} />
        <div style={dash} />
        <Chip label="Outcome" color={CLASS_COLOR.Outcome} />
      </div>
      <div
        style={{
          position: "relative", width: "100%", height: 96, borderRadius: 12,
          border: "1px dashed var(--line-2)",
          //  Hatching, not a flat fill: an empty grey box reads as "a box"; hatching reads as
          //  "deliberately not filled in", which is the actual claim.
          background:
            "repeating-linear-gradient(45deg,var(--panel-2) 0 8px,transparent 8px 16px)",
          display: "grid", placeItems: "center", gap: 2,
          opacity: on ? 1 : 0.4,
          transform: on ? "scale(1)" : "scale(.97)",
          transition: ease(reduced, 500),
        }}
      >
        <div style={{ fontSize: 40, fontWeight: 300, color: "var(--ink-3)", lineHeight: 1 }}>?</div>
        <div className="dim" style={{ fontSize: 10, letterSpacing: ".14em", textTransform: "uppercase" }}>
          the part nobody modelled
        </div>
      </div>
    </div>
  );
}

/*
* Step 2 — the eight planes, threaded onto a rail that carries the class colours in order.
*/
function VisualSpine({ on, reduced }: { on: boolean; reduced: boolean }) {
  const shown = on || reduced;
  const rail = LAYER_ORDER.map((c, i) =>
    `${CLASS_COLOR[c]} ${(i / (LAYER_ORDER.length - 1)) * 100}%`).join(",");
  return (
    <div style={{ position: "relative", display: "grid", gap: 6, width: "100%", maxWidth: 250,
                  margin: "0 auto", paddingLeft: 20 }}>
      {/*
 The rail IS the spine: one gradient carrying all eight hues in biological order, so the
          colour key and the ordering claim are the same object rather than two things to reconcile.
*/}
      <div
        style={{
          position: "absolute", left: 6, top: 6, bottom: 6, width: 3, borderRadius: 3,
          background: `linear-gradient(180deg,${rail})`,
          transformOrigin: "top",
          transform: shown ? "scaleY(1)" : "scaleY(0)",
          transition: ease(reduced, 700),
        }}
      />
      {LAYER_ORDER.map((c, i) => (
        <div
          key={c}
          style={{
            position: "relative", display: "flex", alignItems: "center", gap: "var(--s2)",
            padding: "6px 10px", borderRadius: 8,
            background: "var(--panel-2)",
            border: "1px solid var(--line)",
            fontSize: 12, fontWeight: 550, color: "var(--ink)",
            opacity: shown ? 1 : 0,
            transform: shown ? "translateX(0)" : "translateX(-14px)",
            transition: ease(reduced, 420, reduced ? 0 : 90 + i * 70),
          }}
        >
          <span style={{
            position: "absolute", left: -17, width: 9, height: 9, borderRadius: 99,
            background: CLASS_COLOR[c], boxShadow: `0 0 0 3px var(--panel)`,
          }} />
          {c}
        </div>
      ))}
    </div>
  );
}

/*
* Step 3 — the receipt. A torn edge and a stamp, because that is what it is.
*/
function VisualReceipt({ on, reduced }: { on: boolean; reduced: boolean }) {
  return (
    <div
      style={{
        width: "100%", maxWidth: 290, margin: "0 auto", textAlign: "left",
        border: "1px solid var(--line-2)", borderRadius: "3px 3px 10px 10px", overflow: "hidden",
        background: "var(--panel-2)",
        boxShadow: "var(--shadow)",
        opacity: on ? 1 : 0.45, transform: on ? "translateY(0)" : "translateY(10px)",
        transition: ease(reduced, 500),
      }}
    >
      {/*
 torn top edge
*/}
      <div aria-hidden="true" style={{
        height: 7,
        background: "repeating-linear-gradient(-45deg,var(--line-2) 0 5px,transparent 5px 10px)",
      }} />
      <div style={{ padding: "9px 11px", borderBottom: "1px solid var(--line)",
                    display: "flex", gap: 7, alignItems: "center" }}>
        <Chip label="acetate" color={CLASS_COLOR.Metabolite} small />
        <span className="dim" style={{ fontSize: 12 }}>→</span>
        <Chip label="FFAR2" color={CLASS_COLOR.Receptor} small />
      </div>
      <div style={{ padding: "10px 11px", display: "grid", gap: 8 }}>
        <ReceiptRow k="illustration · receipt structure" v="A cited paper identifier" />
        <ReceiptRow k="the sentence itself" v="The original source words, when redistribution is permitted" />
        <ReceiptRow k="fingerprint" v="Computed from the stored sentence" />
      </div>
      <div
        style={{
          margin: "0 11px 11px", padding: "6px 9px", borderRadius: 7,
          border: "1px solid var(--pos)", color: "var(--pos)",
          fontSize: 10.5, letterSpacing: ".04em", textAlign: "center",
          opacity: on ? 1 : 0,
          transform: on ? "rotate(-1.2deg) scale(1)" : "rotate(-1.2deg) scale(.9)",
          transition: ease(reduced, 420, reduced ? 0 : 320),
        }}
      >
        SOURCE-MATCH STATUS APPEARS WITH THE EVIDENCE
      </div>
    </div>
  );
}

/*
* Step 4 — question in, cited rows out, and the refusal that proves the gate.
*/
function VisualAsk({ on, reduced }: { on: boolean; reduced: boolean }) {
  const rows = [
    { t: "you type", v: "how does butyrate affect colorectal cancer?", tone: "var(--ink)" },
    { t: "it picks a query", v: "butyrate → colorectal cancer", tone: "var(--accent)" },
    { t: "you get", v: "3 linked steps, each with its own paper", tone: "var(--pos)" },
    { t: "and when there is nothing", v: "“this map holds no evidence for that.”", tone: "var(--warn)" },
  ];
  return (
    <div style={{ width: "100%", maxWidth: 290, margin: "0 auto", display: "grid", gap: 0 }}>
      {rows.map((r, i) => (
        <div key={r.t}>
          <div
            style={{
              border: "1px solid var(--line)",
              borderLeft: `3px solid ${r.tone}`,
              borderRadius: 8, padding: "8px 10px",
              background: "var(--panel-2)", textAlign: "left",
              opacity: on ? 1 : 0, transform: on ? "translateX(0)" : "translateX(-10px)",
              transition: ease(reduced, 380, reduced ? 0 : i * 110),
            }}
          >
            <div className="dim" style={{ fontSize: 9.5, letterSpacing: ".1em",
                                          textTransform: "uppercase" }}>{r.t}</div>
            <div style={{ fontSize: 12, color: r.tone, lineHeight: 1.45, marginTop: 1 }}>{r.v}</div>
          </div>
          {i < rows.length - 1 && (
            <div aria-hidden="true" style={{
              width: 2, height: 12, margin: "0 auto",
              background: "var(--line-2)",
              opacity: on ? 1 : 0, transition: ease(reduced, 380, reduced ? 0 : i * 110 + 60),
            }} />
          )}
        </div>
      ))}
    </div>
  );
}

function Chip({ label, color, small }: { label: string; color: string; small?: boolean }) {
  return (
    <span
      style={{
        display: "inline-flex", alignItems: "center", gap: 5,
        padding: small ? "2px 7px" : "5px 10px", borderRadius: 7,
        border: `1px solid ${color}`, background: "var(--panel-2)",
        fontSize: small ? 10.5 : 12, color: "var(--ink)", whiteSpace: "nowrap",
      }}
    >
      <span style={{ width: 6, height: 6, borderRadius: 99, background: color }} />
      {label}
    </span>
  );
}

function ReceiptRow({ k, v, mono }: { k: string; v: string; mono?: boolean }) {
  return (
    <div>
      <div className="dim" style={{ fontSize: 9.5, letterSpacing: ".09em", textTransform: "uppercase" }}>
        {k}
      </div>
      <div
        style={{
          fontSize: 11, color: "var(--ink-2)", lineHeight: 1.45,
          fontFamily: mono ? "ui-monospace, SFMono-Regular, Menlo, monospace" : undefined,
        }}
      >
        {v}
      </div>
    </div>
  );
}

/*

*/

const STEPS = [
  {
    kicker: "step 1 · the clinical dilemma",
    title: "Microbe–disease associations are black boxes",
    body: (
      <>
        The literature is full of statements of the form <em>this organism is associated with that
        disease</em>. They are real findings, and on their own they are almost impossible to act on:
        they do not say through which molecule, onto which human receptor, or along which pathway.
        The association is the two ends of a chain with the middle left out — and the middle is
        where an intervention would have to go.
      </>
    ),
    Visual: VisualBlackBox,
  },
  {
    kicker: "step 2 · the causal spine",
    title: "Put the missing middle back, one typed plane at a time",
    body: (
      <>
        BiomeTrail models that interior explicitly. Every entity sits on one of{" "}
        {LAYER_ORDER.length} planes, ordered the way the biology runs — a microbe makes a molecule,
        the molecule crosses a membrane or binds a sensor, the sensor drives signalling, and
        signalling ends in an outcome. Height on the graph is meaning, not layout. Because the
        planes are typed, a question like <em>which receptor does this organism reach, and through
        what molecule?</em> becomes answerable instead of unanswerable.
      </>
    ),
    Visual: VisualSpine,
  },
  {
    kicker: "step 3 · the receipt",
    title: "Follow each relationship to its sources",
    body: (
      <>
        Open a relationship to see its source citations. Public receipts show excerpts when the
        recorded permissions allow them. Some records show an article title as a citation, and
        withheld text is represented by a citation and a source link.{" "}
        <strong>The gate runs at build time, not on trust:</strong> when an edge records the
        conditions a finding held under, that span has to appear verbatim in the cited sentence, or
        the build fails and the edge never exists.
      </>
    ),
    Visual: VisualReceipt,
  },
  {
    kicker: "step 4 · asking it questions",
    title: "Plain language in, cited rows out — and a refusal when there is nothing",
    body: (
      <>
        Ask in ordinary English. A language model chooses which of the graph's own queries to run
        and writes the answer <em>only</em> from the rows that query returned, so every claim comes
        back attached to its citation. What it will not do is fill a gap. On a pre-registered set of
        25 entity pairs that never co-occur anywhere in PubMed, BiomeTrail returned a cited answer for{" "}
        <strong>none of them</strong>; two general-purpose models returned confident, citation-bearing
        answers for <strong>14 each</strong>. Refusal is a feature of the interface, not a failure of it.
      </>
    ),
    Visual: VisualAsk,
  },
];

/*

*/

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

/*
 * Authorship — the lab named first, the person credited quietly beneath it.
 *  The hierarchy is inverted on purpose. The first version led with the name at
 * 19px over its own institution, which reads as a résumé header bolted to a research tool. Here the
 * laboratory is the identity and the build credit is a single line under a rule — the person is
 * unmistakably there and is not competing with the institution for the eye. Humble is a layout
 * decision, not a smaller font.
 *  No personal email is rendered. Publishing an individual's address on a public site is a
 * decision that outlasts the deploy, and the only address available to this component's author was
 * a personal one. Swap in whichever address should actually receive mail.

*/
function Attribution() {
  return (
    <section
      className="card"
      style={{
        padding: "var(--s5)", display: "flex", gap: "var(--s5)",
        alignItems: "center", flexWrap: "wrap",
      }}
    >
      {/*
  The box must match the crest's aspect, not be square. The asset is 800x454 (1.76:1) —
          two crests side by side with their institution names set beneath them. An earlier version
          constrained it to 72x72 with `objectFit: contain`, which letterboxed it to ~41px tall, and
          at 41px the wordmarks under each crest stop resolving. Fixing the height and letting width
          follow is what makes them legible; the intrinsic width/height carry the true ratio so the
          row does not reflow while the image loads.
*/}
      <img
        src={mghLogo}
        alt="Harvard Medical School and Massachusetts General Hospital"
        width={148}
        height={84}
        style={{
          height: 84, width: "auto", borderRadius: 10,
          background: "#fff", padding: "3px 6px",
          display: "block", flex: "0 0 auto",
        }}
      />
      <div style={{ minWidth: 220, flex: "1 1 260px" }}>
        <div className="lbl" style={{ color: "var(--accent)", lineHeight: 1.45 }}>
          Laboratory of Medical Imaging &amp; Computation
        </div>
        <div className="muted" style={{ fontSize: "var(--fs-sm)", lineHeight: 1.65, marginTop: 5 }}>
          Department of Radiology, Massachusetts General Hospital<br />
          Harvard Medical School · Boston, MA<br />
          <span className="dim">Principal Investigator: Dr. Synho Do</span>
        </div>
        <div style={{ height: 1, background: "var(--line)", margin: "var(--s3) 0" }} />
        <div className="muted" style={{ fontSize: "var(--fs-sm)", lineHeight: 1.6 }}>
          Designed &amp; engineered by{" "}
          <a href="https://github.com/junjslee" target="_blank" rel="noopener noreferrer"
             style={{ color: "var(--ink)", fontWeight: 620, textDecoration: "underline" }}>Junseong Lee</a>
          <span className="dim"> · Lead Developer &amp; System Architect</span>
        </div>
      </div>
    </section>
  );
}

export function About({ onClose, onOpenAsk, meta }:
                      { onClose: () => void; onOpenAsk?: () => void;
                        /*
* `full.meta` — null until the whole-graph payload has loaded, which is
                         *  the normal state in traversal/ego mode. The stat row is then omitted
                         *  rather than filled with placeholders.
*/
                        meta: AboutMeta | null }) {
  const stats = lanes(meta);
  const reduced = useReducedMotion();
  const { active, scrollRef, stepRefs } = useActiveStep(STEPS.length);
  const ActiveVisual = STEPS[active]?.Visual;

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
        <strong style={{ fontSize: "var(--fs-lg)" }}>About BiomeTrail</strong>
        <button className="btn" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
      </header>

      <div ref={scrollRef} style={{ flex: 1, overflow: "auto", padding: "var(--s5)" }}>
        <div style={{ maxWidth: 980, margin: "0 auto", display: "grid", gap: "var(--s5)" }}>

          {/*
 The one-sentence answer. If a reader leaves after this paragraph, it has to have
              carried the whole idea. Shown in both modes — it is the thesis, not a story beat.
*/}
          <div style={{ maxWidth: 760 }}>
            <h2 style={{ margin: 0, fontSize: 28, fontWeight: 660, letterSpacing: "-.02em",
                         lineHeight: 1.22 }}>
              A map of how gut microbes reach human biology, with source citations for its relationships.
            </h2>
            <p className="muted" style={{ marginTop: "var(--s3)", fontSize: 15, lineHeight: 1.7 }}>
              Microbes in the gut make molecules. Those molecules bind human receptors. Those
              receptors drive pathways that end in health outcomes. BiomeTrail lays that chain out as a
              graph you can explore. The evidence drawer provides PubMed IDs, permitted excerpts,
              and citation-only records where text is withheld.
            </p>
            {stats.length > 0 && (
              <div style={{ display: "flex", gap: "var(--s5)", marginTop: "var(--s4)", flexWrap: "wrap" }}>
                {stats.map((l) => (
                  <div key={l.label}>
                    <div style={{ fontSize: 24, fontWeight: 680 }}>{l.n}</div>
                    <div className="dim" style={{ fontSize: "var(--fs-xs)", textTransform: "uppercase",
                                                  letterSpacing: ".06em" }}>{l.label}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

            {/*
 ── SCROLLYTELLING ────────────────────────────────────────────────────────────────
                Two columns: the narrative scrolls, the visual sticks. On a narrow panel the sticky
                column collapses to `position: static` via the flex-wrap below, so the visual simply
                appears above each step rather than pinning — no separate mobile code path.

                 The braces around this comment are load-bearing. A block comment is only a
                comment inside a JSX expression container; as a direct child of an element it is
                rendered as text. This block sat legally inside a ternary until that conditional was
                removed, at which point it became visible prose on the page.
*/}
            <div style={{ display: "flex", gap: "var(--s5)", alignItems: "flex-start", flexWrap: "wrap" }}>
              <div style={{ flex: "1 1 380px", minWidth: 300, display: "grid" }}>
                {STEPS.map((s, i) => (
                  <section
                    key={s.kicker}
                    ref={(el) => { stepRefs.current[i] = el; }}
                    style={{
                      minHeight: "58vh", display: "flex", flexDirection: "column",
                      justifyContent: "center", paddingBottom: "var(--s5)",
                      opacity: active === i || reduced ? 1 : 0.42,
                      transition: ease(reduced, 320),
                    }}
                  >
                    <div className="lbl" style={{ color: "var(--accent)" }}>{s.kicker}</div>
                    <h3 style={{ margin: "var(--s2) 0 var(--s3)", fontSize: 21, fontWeight: 660,
                                 letterSpacing: "-.015em", lineHeight: 1.3 }}>{s.title}</h3>
                    <p className="muted" style={{ margin: 0, fontSize: 14.5, lineHeight: 1.72 }}>
                      {s.body}
                    </p>
                  </section>
                ))}
              </div>

              <div
                aria-hidden="true"
                style={{
                  flex: "1 1 300px", minWidth: 280, position: "sticky", top: "var(--s5)",
                  border: "1px solid var(--line)", borderRadius: 14, background: "var(--panel)",
                  padding: "var(--s5)", minHeight: 300,
                  display: "flex", flexDirection: "column", justifyContent: "center",
                }}
              >
                {ActiveVisual && <ActiveVisual on reduced={reduced} />}
                <div style={{ display: "flex", gap: 5, justifyContent: "center", marginTop: "var(--s5)" }}>
                  {STEPS.map((s, i) => (
                    <span key={s.kicker} style={{
                      width: active === i ? 18 : 6, height: 6, borderRadius: 99,
                      background: active === i ? "var(--accent)" : "var(--line-2)",
                      transition: ease(reduced, 300),
                    }} />
                  ))}
                </div>
              </div>
            </div>

          {/*
 Not a footnote. A product that sells verifiability and hides its error rate has
              undermined the only thing it was selling. Cut to three lines 2026-08-20 — it was three
              paragraphs, and a limits panel nobody finishes reading is decoration. Nothing was
              softened; the numbers and the "read the sentence" instruction both survive.
*/}
          <div style={{ maxWidth: 760 }}>
            <Card kicker="what it cannot do" title="Limits, up front">
              <strong>It gets things wrong.</strong> Link accuracy runs about 72–91% depending on the
              lane, measured and shown on every edge. The enzyme lane is weakest — roughly one link
              in five there is mis-matched.<br /><br />
              <strong>It organises published work; it does not discover.</strong> No clinical advice.
              Where studies disagree, both sides stay — in biology a contradiction is usually a
              context, and deleting one side destroys it.<br /><br />
              <strong>Read the sentence before relying on a row.</strong>
            </Card>
          </div>

          <div style={{ maxWidth: 760 }}><Attribution /></div>

          <div style={{ display: "flex", gap: "var(--s3)", flexWrap: "wrap", paddingBottom: "var(--s5)" }}>
            {onOpenAsk && <button className="btn" onClick={onOpenAsk}>Ask a question →</button>}
            <button className="btn" onClick={onClose}>Explore the graph →</button>
          </div>
          {IS_PUBLIC && <Card kicker="source permissions" title="Citations and source terms">
            <p>Quotation text appears where its source licence and attribution have been verified. Other receipts retain the citation and original source link.</p>
            <p>{api.publicMetadata()?.permissions.notice}</p>
          </Card>}

        </div>
      </div>
    </aside>
  );
}
