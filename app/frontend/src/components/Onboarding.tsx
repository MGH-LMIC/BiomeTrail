import { useEffect, useRef } from "react";
import { WALKTHROUGH_TITLE } from "../lib/roseburiaWalkthrough";

/*
 * First-visit guide. Opens once (flag in `lib/onboarding`), reopens from the header "?" button.
 * The guide statements are claims about the product, so each says only what the release supports:
 * condition-aware labelling applies to custom-question answers, not to the map; the quoted share is
 * computed from the release's own permission counts (`quoted`), never typed here.

*/
export function Onboarding({ quoted, askLabel, onClose, onExplorePath, onAsk, onWalkthrough }: {
  /*
* Fraction of source sentences quoted verbatim, or null when the counts are unavailable.
*/
  quoted: number | null;
  askLabel: string;
  onClose: () => void;
  onExplorePath: () => void;
  onAsk?: () => void;
  onWalkthrough?: () => void;
}) {
  const start = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLElement>(null);
  //  The parent re-renders while the graph loads, so `onClose` changes identity; read it through a
  //  ref so focus is placed ONCE on open rather than pulled back on every render.
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    start.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") { close.current(); return; }
      if (e.key !== "Tab" || !dialog.current) return;
      //  Keep Tab inside the dialog.
      const items = [...dialog.current.querySelectorAll<HTMLElement>("button, [href], input, select, textarea")];
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("keydown", key); opener?.focus?.(); };
  }, []);

  const points: [string, string][] = [
    ["Mechanistic causal paths",
     "Connected routes from microbes through metabolites, receptors and pathways to disease. Each hop is a typed, cited relationship; mechanism and association hops are drawn differently."],
    ...(onAsk ? [["Condition-aware context",
     "Answers to custom questions separate human evidence from animal, livestock and cell-culture findings, and keep each finding's stated conditions."] as [string, string]] : []),
    ["Literature provenance",
     "Every relationship cites its PMID and source sentence"
     + (quoted == null ? "." : `; ${(quoted * 100).toFixed(1)}% of the cited sentences in this release are quoted verbatim, the rest cited where the licence withholds the text.`)],
  ];

  return (
    <div role="presentation" onClick={onClose} style={{
      position: "fixed", inset: 0, zIndex: 60, display: "grid", placeItems: "center",
      padding: "var(--s4)", background: "rgba(4, 10, 20, .42)",
    }}>
      <section ref={dialog} role="dialog" aria-modal="true" aria-labelledby="guide-title" data-surface="glass"
               onClick={(e) => e.stopPropagation()}
               style={{ width: "min(560px, 100%)", maxHeight: "calc(100vh - 32px)", overflowY: "auto",
                        padding: "var(--s5) var(--s5) var(--s4)" }}>
        <div className="ed-kicker">BiomeTrail · evidence graph</div>
        <h2 id="guide-title" className="ed-title" style={{ marginTop: 4 }}>Welcome to BiomeTrail</h2>
        <p className="ed-lede" style={{ margin: "var(--s2) 0 0" }}>
          A Mechanistic, Condition-Aware Microbiome Knowledge Graph</p>
        <hr className="ed-rule" style={{ margin: "var(--s4) 0" }} />
        <ol style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: "var(--s3)" }}>
          {points.map(([title, body], i) => (
            <li key={title} style={{ display: "grid", gridTemplateColumns: "28px 1fr", gap: "var(--s2)" }}>
              <span className="mono dim" style={{ fontSize: "var(--fs-xs)", paddingTop: 2 }}>
                {String(i + 1).padStart(2, "0")}</span>
              <div>
                <div style={{ fontWeight: 600 }}>{title}</div>
                <div className="dim" style={{ fontSize: "var(--fs-sm)", lineHeight: 1.5 }}>{body}</div>
              </div>
            </li>
          ))}
        </ol>
        <hr className="ed-rule" style={{ margin: "var(--s4) 0" }} />
        <div className="ed-kicker" style={{ marginBottom: "var(--s2)" }}>Start from an example</div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: "var(--s2)" }}>
          {onWalkthrough && <button className="btn" onClick={onWalkthrough}
            style={{ gridColumn: "1 / -1", justifyContent: "flex-start", textAlign: "left", padding: "var(--s2) var(--s3)" }}>
            <span><strong>{WALKTHROUGH_TITLE}</strong><br />
              <span className="dim">Follow the evidence in 60–90 seconds</span></span>
          </button>}
          <button className="btn" onClick={onExplorePath} style={{ justifyContent: "flex-start", textAlign: "left", padding: "var(--s2) var(--s3)" }}>
            <span><strong>Butyrate → colitis</strong><br />
              <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>Trace the connecting routes in the causal path view</span></span>
          </button>
          {onAsk && <button className="btn" onClick={onAsk} style={{ justifyContent: "flex-start", textAlign: "left", padding: "var(--s2) var(--s3)" }}>
            <span><strong>Probiotics &amp; metabolic health</strong><br />
              <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>{askLabel}</span></span>
          </button>}
        </div>
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: "var(--s4)" }}>
          <button ref={start} className="btn" onClick={onClose}
                  style={{ background: "var(--accent)", color: "var(--accent-ink)", borderColor: "var(--accent)" }}>Start exploring</button>
        </div>
      </section>
    </div>
  );
}
