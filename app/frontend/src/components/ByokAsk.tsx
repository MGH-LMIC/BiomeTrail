import { useEffect, useState } from "react";
import { api } from "../lib/api";
import type { NlAnswer, PublicQuota } from "../lib/api";
import { get as getAskSession, subscribe as subscribeAskSession } from "../lib/askSession";
import { forgetByokKey, loadByokKey, looksLikeGeminiKey, maskKey, saveByokKey } from "../lib/byokKey";
import { Markdown } from "./Markdown";

interface AskRow {
  source: string; target: string; edge_type: string; model_systems?: string[];
  pmids?: string[]; sentences?: string[]; conditions?: (string | null)[];
  further_quoted_sentences?: number; withheld_citations?: number;
}

const MAX_QUESTION = 1000;

function QuotaLine({ quota }: { quota: PublicQuota | null }) {
  if (!quota) return <span className="dim">Allowance unavailable right now.</span>;
  const questions = (units: number) => Math.floor(units / Math.max(1, quota.ask_cost));
  return <span className="dim" data-testid="byok-quota">
    Each question uses {quota.ask_cost} units. Left: {quota.day.remaining} of {quota.day.limit} today
    ({questions(Math.min(quota.day.remaining, quota.hour.remaining))} questions available now; {quota.hour.remaining} of {quota.hour.limit} this hour).
  </span>;
}

export function ByokAsk({ available }: { available: boolean }) {
  const initial = loadByokKey();
  const [key, setKey] = useState(initial.key);
  const [remember, setRemember] = useState(initial.remembered);
  const [draft, setDraft] = useState("");
  //  Seeded from the shared Ask session so an entry point (the first-visit guide) can propose a question.
  const [question, setQuestion] = useState(() => getAskSession().nlQ);
  //  An entry point that proposes a question while this panel is already open replaces the draft.
  useEffect(() => {
    let last = getAskSession().nlQ;
    return subscribeAskSession(() => { const next = getAskSession().nlQ; if (next !== last) { last = next; setQuestion(next); } });
  }, []);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<NlAnswer | null>(null);
  const [quota, setQuota] = useState<PublicQuota | null>(null);

  useEffect(() => { let live = true; api.quota().then((q) => { if (live) setQuota(q); }); return () => { live = false; }; }, []);

  if (!available) {
    return <p role="note" className="muted" style={{ margin: "var(--s3) var(--s4)" }}>
      Custom questions are not available on this release. The worked examples remain available.</p>;
  }

  function useKey() {
    if (!looksLikeGeminiKey(draft)) return;
    const value = draft.trim();
    saveByokKey(value, remember); setKey(value); setDraft("");
  }
  function toggleRemember(next: boolean) {
    setRemember(next);
    if (key) saveByokKey(key, next);
  }
  async function ask() {
    if (!key || busy || question.trim().length < 3) return;
    setBusy(true); setResult(null);
    try {
      setResult(await api.askNl(question, 25, key));
    } catch {
      setResult({ ok: false, reason: "The answer could not be read. Try again, or ask a narrower question." });
    } finally {
      setBusy(false);
      setQuota(await api.quota());
    }
  }

  const rows = (result?.rows as AskRow[] | undefined) ?? [];
  const anchors = result?.reference_anchors;
  const knownRecords = anchors ? new Set([...anchors.food.map((r) => `FooDB:${r.foodb_compound}`),
                                          ...anchors.drug.map((r) => `DrugCentral:${r.drugcentral_struct_id}`)]) : undefined;
  const check = result?.citation_check;
  const unknownCitations = check ? [...check.pmid.unknown.map((p) => `PMID ${p}`), ...check.foodb.unknown.map((i) => `FooDB ${i}`),
                                    ...check.drugcentral.unknown.map((i) => `DrugCentral ${i}`)] : [];
  const findings = result?.citation_integrity?.reference_separation ?? [];
  const ignoresRows = findings.some((f) => f.finding === "main_answer_cites_no_row");
  const separation = [...new Set(findings.filter((f) => f.finding !== "missing_reference_section"
    && f.finding !== "main_answer_cites_no_row").map((f) => f.finding.replace(/_/g, " ")))];
  //  Scrolls on its own: the Ask panel is a fixed-height flex column.
  return <div style={{ padding: "var(--s3) var(--s4)", flex: 1, minHeight: 0, overflowY: "auto" }} data-testid="byok-ask">
    <p className="muted" style={{ marginTop: 0, lineHeight: 1.55 }}>
      Ask your own question in plain language. Your Google AI Studio key pays for the model; this site routes the
      question to the graph and returns the cited rows. The answer is written <strong>only</strong> from those rows,
      and every citation links to its source. Your question and the public evidence rows go to Google under your key.
      The key travels over HTTPS through Cloudflare and this site's server to Google for each question; it is not
      stored or logged here. Avoid putting personal health details in the question.{" "}
      <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener noreferrer">Get a free key →</a>
    </p>

    <div className="lbl">Gemini API key</div>
    {key ? (
      <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center", flexWrap: "wrap", margin: "var(--s1) 0 var(--s2)" }}>
        <span className="chip mono" data-testid="byok-key-chip">key {maskKey(key)}</span>
        <button className="btn" onClick={() => { forgetByokKey(); setKey(""); setRemember(false); }}>Forget key</button>
      </div>
    ) : (
      <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center", margin: "var(--s1) 0 var(--s2)" }}>
        <input className="field" type="password" autoComplete="off" spellCheck={false} style={{ flex: 1, minWidth: 160 }}
               placeholder="Paste your Google AI Studio key" value={draft} aria-label="Your Google AI Studio API key"
               data-testid="byok-key-input" onChange={(e) => setDraft(e.target.value)}
               onKeyDown={(e) => { if (e.key === "Enter") useKey(); }} />
        <button className="btn" disabled={!looksLikeGeminiKey(draft)} onClick={useKey}>Use key</button>
      </div>
    )}
    <label style={{ display: "flex", gap: 6, alignItems: "center", fontSize: "var(--fs-sm)" }}>
      <input type="checkbox" checked={remember} onChange={(e) => toggleRemember(e.target.checked)} data-testid="byok-remember" />
      Remember key on this device
      <span className="dim">(otherwise it is cleared when this window closes)</span>
    </label>

    <div className="lbl" style={{ marginTop: "var(--s3)" }}>Your question</div>
    <textarea className="field" rows={5} maxLength={MAX_QUESTION} value={question} data-testid="byok-question"
              style={{ width: "100%", boxSizing: "border-box", resize: "vertical", marginTop: "var(--s1)" }}
              placeholder="e.g. Are the strains in this probiotic (Lactobacillus acidophilus, Bifidobacterium longum, …) linked to health outcomes?"
              onChange={(e) => setQuestion(e.target.value)} aria-label="Your question" />
    <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", marginTop: "var(--s2)" }}>
      <QuotaLine quota={quota} />
      <span className="dim">{question.length}/{MAX_QUESTION}</span>
      <button className="btn" data-testid="byok-ask-button" disabled={!key || busy || question.trim().length < 3} onClick={ask}>
        {busy ? "Asking…" : "Ask"}
      </button>
    </div>

    {result && !result.ok && <div className="card" role="status" style={{ marginTop: "var(--s3)", padding: "var(--s3)" }} data-testid="byok-refusal">
      {result.reason || "The question could not be answered from this graph."}
      {!!result.unresolved?.length && <p className="dim">Not in this graph: {result.unresolved.join(", ")}</p>}
    </div>}

    {result?.ok && <div style={{ marginTop: "var(--s3)" }}>
      <div className="card" style={{ padding: "var(--s3)" }}>
        {result.answer ? <div data-testid="byok-answer"><Markdown text={result.answer} knownRecords={knownRecords} /></div> : <p>No answer text was returned.</p>}
        <p className="dim" style={{ marginBottom: 0, fontSize: "var(--fs-xs)" }}>
          Graph query: {result.tool} · model {result.model} · written only from the rows below.
        </p>
      </div>
      {(["food", "drug"] as const).some((kind) => result.reference_anchors?.status[kind] === "anchored") &&
        <p className="dim" style={{ fontSize: "var(--fs-xs)" }} data-testid="byok-reference-licence">
          Reference sections are dataset records, not literature sentences.
          {result.reference_anchors?.status.food === "anchored" && <> Food: where HMDB reports the compound itself, not intake amounts or fermentation substrates; HMDB and FooDB (CC BY-NC 4.0, non-commercial research use), ChEBI (CC BY 4.0).</>}
          {result.reference_anchors?.status.drug === "anchored" && <> Drugs: listed by target, not by disease; adapted from DrugCentral (CC BY-SA 4.0), US marketing status from the FDA Orange Book.</>}
        </p>}
      {(!!result.unresolved?.length || Object.keys(result.resolved_as ?? {}).length > 0) && <p className="dim">
        {!!result.unresolved?.length && <>Not in this graph: {result.unresolved.join(", ")}. </>}
        {Object.entries(result.resolved_as ?? {}).map(([asked, found]) => `${asked} → ${found}`).join("; ")}
      </p>}
      {(!!result.unsupported_mentions?.length || !!result.miscited_claims?.length || !!unknownCitations.length
        || !!separation.length || ignoresRows) && <div className="card" role="note"
           style={{ padding: "var(--s3)", borderColor: "var(--warn)", color: "var(--warn)" }} data-testid="byok-guard">
        Citation check: some statements in this answer are not supported by what they cite
        {result.miscited_claims?.length ? ` (${result.miscited_claims.map((m) => `"${m.entity_absent_from_cited_sentence ?? m.entity_absent_from_cited_record}"`).join(", ")})` : ""}
        {result.unsupported_mentions?.length ? `; names not found in the evidence: ${result.unsupported_mentions.join(", ")}` : ""}
        {unknownCitations.length ? `; cites sources it was not given: ${unknownCitations.join(", ")}` : ""}
        {separation.length ? `; reference records and literature citations are mixed or overstated (${separation.join(", ")})` : ""}
        {ignoresRows ? "; the main answer cites none of the evidence rows" : ""}.
        Read those against the rows below.
      </div>}
      <details style={{ marginTop: "var(--s3)" }} open>
        <summary className="lbl" style={{ cursor: "pointer" }}>Evidence rows ({rows.length})</summary>
        {rows.map((row, i) => <div key={i} className="card" style={{ padding: "var(--s2) var(--s3)", margin: "var(--s2) 0" }}>
          <div><strong>{row.source}</strong> <span className="chip mono">{row.edge_type}</span> <strong>{row.target}</strong>
            {(row.model_systems ?? []).map((m) => <span key={m} className="chip" style={{ marginLeft: 4 }}>{m}</span>)}</div>
          {(row.sentences ?? []).map((sentence, j) => <blockquote key={j} style={{ margin: "var(--s1) 0", overflowWrap: "anywhere" }}>
            “{sentence}”{row.conditions?.[j] ? <span className="dim"> · condition: {row.conditions[j]}</span> : null}{" "}
            {row.pmids?.[j] && <a href={`https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(row.pmids[j])}/`} target="_blank" rel="noopener noreferrer">PMID {row.pmids[j]}</a>}
          </blockquote>)}
          {(row.further_quoted_sentences ?? 0) + (row.withheld_citations ?? 0) > 0 && <div className="dim" style={{ fontSize: "var(--fs-xs)" }}>
            {row.further_quoted_sentences ? `${row.further_quoted_sentences} further quoted sentences` : ""}
            {row.further_quoted_sentences && row.withheld_citations ? " · " : ""}
            {row.withheld_citations ? `${row.withheld_citations} citations whose text cannot be shown` : ""}
          </div>}
        </div>)}
      </details>
    </div>}
  </div>;
}
