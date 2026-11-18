import { useEffect, useRef } from "react";
import {
  MACROPHAGES, PRODUCTION, T_CELL_ACTIVATION, TLR5_BINDING, WALKTHROUGH_HASH, WALKTHROUGH_TITLE,
  type WalkthroughSource, type WalkthroughStep,
} from "../lib/roseburiaWalkthrough";

const titles = ["Exploratory cohort association", "Two separate experiments", "Separate mouse-model result"];

export function RoseburiaWalkthrough({ step, compact, onStep, onEvidence, onExit }: {
  step: WalkthroughStep;
  compact: boolean;
  onStep: (step: WalkthroughStep) => void;
  onEvidence: (source: WalkthroughSource) => void;
  onExit: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const content = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (content.current) content.current.scrollTop = 0;
    heading.current?.focus({ preventScroll: true });
  }, [step]);

  return (
    <section aria-labelledby="roseburia-walkthrough" className="fade-in" style={{
      width: compact ? "100%" : "clamp(280px, 28vw, 370px)",
      height: compact ? "50dvh" : undefined, maxHeight: "100%", flex: "0 0 auto", minHeight: 0,
      display: "flex", flexDirection: "column", overflow: "hidden", background: "var(--bg)",
      borderInlineEnd: "1px solid var(--line-2)", borderBottom: "1px solid var(--line-2)",
      color: "var(--ink)", lineHeight: 1.48,
    }}>
      <div ref={content} style={{ minHeight: 0, overflowY: "auto", padding: "var(--s4)" }}>
        <div className="ed-kicker">Walkthrough · 60–90 seconds</div>
        <h2 id="roseburia-walkthrough" className="ed-title" style={{ fontSize: 22, margin: "4px 0 var(--s3)" }}>
          {WALKTHROUGH_TITLE}
        </h2>
        <div className="dim mono" style={{ fontSize: "var(--fs-xs)" }}>Step {step} of 3</div>
        <h3 tabIndex={-1} ref={heading} style={{ fontSize: 16, margin: "4px 0 var(--s2)" }}>{titles[step - 1]}</h3>
        {step === 1 && <>
          <p>In exploratory Japanese and Chinese colorectal cancer cohorts, cases had lower relative
            abundance of <i>Roseburia intestinalis</i> than controls.</p>
          <p className="muted">This association describes the species’ share of the sampled community.
            It does not establish a change in absolute abundance or a cause of colorectal cancer.</p>
          <span className="chip mono">NCBITaxon:166486</span>
          <p className="dim" style={{ fontSize: "var(--fs-xs)" }}>BiomeTrail preprint §5.1 and Figure 3A</p>
        </>}
        {step === 2 && <>
          <p><strong>Bacterial culture.</strong> Duncan and colleagues identified the species as a
            butyrate producer. The tested isolate showed no substantial lactate use under the study
            conditions. Lactate cross-feeding was shown in other isolates.</p>
          <button className="btn" onClick={() => onEvidence(PRODUCTION)}>{PRODUCTION.label}</button>
          <p><strong>Macrophages.</strong> The index contains the article title. In the study,
            butyrate reduced nitric oxide, IL-6 and IL-12 after LPS stimulation, while TNF-α and
            MCP-1 were unchanged. The experiments implicated histone deacetylase (HDAC) inhibition.</p>
          <button className="btn" onClick={() => onEvidence(MACROPHAGES)}>{MACROPHAGES.label}</button>
          <div style={{ borderInlineStart: "2px dashed var(--warn)", marginTop: "var(--s4)", paddingInlineStart: "var(--s3)" }}>
            <strong>Cross-study hypothesis · missing measurements</strong>
            <p>The cohorts did not measure butyrate exposure or HDAC-related activity. The two
              experiments suggest what to measure in people to test the link.</p>
          </div>
        </>}
        {step === 3 && <>
          <p>Kang and colleagues studied a different immune response. They reported butyrate binding
            to TLR5 on CD8+ T cells and activation of these cells. In mice bearing MSI-low CT26 tumors,
            <i> R. intestinalis</i> or butyrate improved the response to anti-PD-1.</p>
          <p className="muted">The treatment result is from a mouse model. The exploratory human
            comparison provides no measurement of this treatment response.</p>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s2)" }}>
            <button className="btn" onClick={() => onEvidence(TLR5_BINDING)}>{TLR5_BINDING.label}</button>
            <button className="btn" onClick={() => onEvidence(T_CELL_ACTIVATION)}>{T_CELL_ACTIVATION.label}</button>
          </div>
        </>}
      </div>
      <div style={{ flex: "0 0 auto", padding: "var(--s3) var(--s4)", borderTop: "1px solid var(--line-2)" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s2)" }}>
          {step !== 1 && <button className="btn" onClick={() => onStep(step === 3 ? 2 : 1)}>Previous step</button>}
          {step !== 3 && <button className="btn" onClick={() => onStep(step === 1 ? 2 : 3)}>Next step</button>}
        </div>
        <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: "var(--s2)", marginTop: "var(--s3)" }}>
          <button className="btn" onClick={onExit}>Return to free exploration</button>
          <a className="btn" href={location.pathname + WALKTHROUGH_HASH}>Shareable link</a>
        </div>
      </div>
    </section>
  );
}
