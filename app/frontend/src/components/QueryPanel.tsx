import { useEffect, useState, useSyncExternalStore } from "react";
import { api } from "../lib/api";
import { IS_PUBLIC } from "../lib/audience";
import { ByokAsk } from "./ByokAsk";
import type { Hop } from "../lib/api";
import {
  append as appendHistory, load as loadHistory, remove as removeHistory, clear as clearHistory,
} from "../lib/askHistory";
import type { AskHistoryEntry } from "../lib/askHistory";
import { get as getSession, patch as patchSession, subscribe as subscribeSession } from "../lib/askSession";
import type { Preset } from "../lib/askSession";
import {
  clear as clearKey, load as loadKey, looksLikeKey, masked, save as saveKey,
} from "../lib/askKey";
import { Markdown } from "./Markdown";
import KnowledgeChain from "./KnowledgeChain";
import { CitationAttribution } from "./EvidenceDrawer";

/*
 * The query panel — what makes this an application rather than a graph browser.
 * Six worked examples of questions this graph answers and an association-only KG structurally
 * cannot, each returning the PMID + VERBATIM SENTENCE at every hop, inline. Worked examples rather
 * than a query builder: the point is to show the capability, not to make the user construct it.
 *  "Three" was wrong here for as long as there have been six — a count typed into prose beside
 * the list it counts. It is now derived language ("six") only because the list is directly below;
 * anything further away should read `PRESETS.length`.
 *  Every subject list is server-derived (`/api/ask/options`) from the live graph. A preset that
 * returns nothing is worse than no preset, so the UI can only offer subjects measured to have
 * coverage. Verified 2026-07-31: 49 receptors reachable Microbe→Metabolite→Receptor; 403,889
 * (microbe, outcome) pairs bridged by a metabolite; 405 Metabolite→Outcome + 202 Receptor→Outcome
 * contradicted pairs.
 *  `condition` is not on this graph — 0 of 25,751 served relationships carry it (it is on 59.9%
 * of bake rows and is dropped by the served-graph builder and the loader). So the conflicts view
 * shows the opposing evidence and explicitly does NOT claim the CONDITIONAL-vs-UNRESOLVED
 * classification: on this build that classification would return UNRESOLVED for every pair by
 * construction, which is a confident meaningless zero.

*/

/*
 *  The panel owns no durable state — it is a view over `lib/askSession`.
 * Everything a user would be angry to lose (the answer, the question, the chosen preset and its
 * subject) lives in that module store, because this component is CONDITIONALLY MOUNTED and React
 * destroys local state on unmount. "Focus in 3D" closes the panel by design and the Close button
 * closes it by request; with the answer in `useState` both of those charged the user another paid
 * model call to see something the app had already computed. See the store's header note.
 * What stays local is exactly what must NOT survive: `busy` and `err` belong to a preset fetch that
 * is cancelled on unmount, so persisting them would reopen the panel onto a spinner that no request
 * will ever clear.

*/

/*
 *  Rewritten to say what the reader gets, not what the pipeline does.
 * The previous copy explained these in build language: "needs the typed Microbe->Metabolite and
 * Metabolite->Receptor edges to be separate, separately-cited assertions", "the microbial ENZYME
 * lane, restored 2026-08-07", "every other preset names its lane in Cypher". All accurate, and all
 * written for someone maintaining the extractor rather than for someone holding a clinical
 * question. None of it told a reader what would appear on screen.
 * `gets` is the promise: what comes back, in what shape. `caveat` is what would make the answer
 * misleading if left unsaid, kept short and in consequences rather than confidence intervals — the
 * measured rates still live in the project documentation, which is where a number belongs. A user
 * deciding whether to trust a screen needs to know what could be wrong with it, not its CI.

*/
const PRESETS: { id: Preset; q: string; gets: string; caveat?: string }[] = [
  { id: "path", q: "How could this microbe be affecting this condition?",
    gets: "The chain in between \u2014 which metabolite bridges them, which receptor it engages \u2014 with the source sentence at every hop.",
    caveat: "No single paper asserts the whole chain. Each link is cited separately, so this is a hypothesis you can check link by link, not a finding." },
  { id: "conflicts", q: "Where do the studies disagree about this condition?",
    gets: "Entities with evidence pointing both ways, shown side by side with the paper behind each side.",
    caveat: "Nothing is resolved or voted on. Opposing reports in biology are frequently context-dependent truths, so both sides are kept." },
  { id: "binders", q: "What reaches this receptor, and which microbes make it?",
    gets: "The metabolites that bind or activate it, and the organisms attested to produce each one." },
  { id: "produces", q: "What does this microbe make, and what does it act on?",
    gets: "Its metabolites and the host receptors they engage \u2014 one walk from organism to the host interface." },
  { id: "enzyme", q: "Which enzymes does this microbe encode?",
    gets: "The enzymes it carries and the metabolites they catalyse.",
    caveat: "The least reliable lane served: roughly one entity link in five here is mis-bound. Read the sentence before relying on a row." },
  { id: "hotspots", q: "Which conditions is the literature most divided on?",
    gets: "Outcomes ranked by how many entities carry contradictory evidence.",
    caveat: "Ranked by how much disagreement exists, never by which side is right." },
];

function Pmid({ hop }: { hop: Hop }) {
  if (!hop.pmid) return <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>no citation stored</span>;
  return (
    <a href={`https://pubmed.ncbi.nlm.nih.gov/${hop.pmid}/`} target="_blank" rel="noreferrer"
       className="mono" style={{ color: "var(--accent)", textDecoration: "none", fontSize: "var(--fs-xs)" }}>
      PMID {hop.pmid}
    </a>
  );
}

/*
* One cited hop: the relation, its support, and the verbatim source sentence in full.
*/
function HopBlock({ hop, prefix }: { hop: Hop; prefix: string }) {
  return (
    <div style={{ marginTop: "var(--s2)" }}>
      <div style={{ display: "flex", alignItems: "center", gap: "var(--s2)", flexWrap: "wrap" }}>
        <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>{prefix}</span>
        <span className="mono" style={{ fontSize: "var(--fs-xs)", color: "var(--ink-2)" }}>{hop.edge_type}</span>
        <span className="chip">support {hop.support}</span>
        {hop.n_pmids > 1 && <span className="chip">{hop.n_pmids} {hop.n_pmids_scope === "retained" ? "retained citations" : "papers"}</span>}
        <Pmid hop={hop} />
      </div>
      {hop.sentence && (
        <blockquote style={{
          margin: "var(--s1) 0 0", paddingLeft: "var(--s3)",
          borderLeft: "2px solid var(--line-2)", color: "var(--ink-2)",
          fontSize: "var(--fs-sm)", lineHeight: 1.55,
        }}>{hop.sentence}</blockquote>
      )}
      {hop.public_receipt && <CitationAttribution citation={hop.public_receipt} />}
      {!!hop.conditions?.length && (
        <div style={{ marginTop: "var(--s1)", display: "flex", gap: "var(--s2)",
                      flexWrap: "wrap", alignItems: "baseline" }}>
          <span className="dim" style={{ fontSize: "var(--fs-xs)" }}>under</span>
          {hop.conditions.map((c) => (
            /*
 the span is VERBATIM from the sentence above — monospace marks it as quoted data
*/
            <span key={c} className="chip mono">{c}</span>
          ))}
        </div>
      )}
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="card fade-in" style={{ padding: "var(--s4)", color: "var(--ink-2)" }}>{children}</div>;
}

function Loading({ rows = 3 }: { rows?: number }) {
  return (
    <div style={{ display: "grid", gap: "var(--s3)" }}>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skel" style={{ height: 84, opacity: 1 - i * 0.22 }} />
      ))}
    </div>
  );
}

export function QueryPanel(
  { onClose, onFocus3D }:
  { onClose: () => void;
    /*
* Hands the answer's retrieved entities to the canvas. See KnowledgeChain's note on why the
     *  names come from the rows and never from the generated prose.
*/
    onFocus3D?: (names: string[]) => void }) {
  /*
   * ONE SUBSCRIPTION, and every durable field is read off it. `useSyncExternalStore` is the right
   * primitive rather than a copy into `useState`: a copy would be seeded once at mount and would
   * then MISS a write that lands while the panel is shut — which is precisely the case that made
   * closing the panel mid-question lose the answer.

*/
  const s = useSyncExternalStore(subscribeSession, getSession);
  //  Defaults to the FIRST entry in PRESETS, which is the mechanistic chain — the thing this
  //  product exists to show. It used to default to "binders" while the list opened on something
  //  else, so the highlighted tab and the loaded answer disagreed on first paint. The store holds
  //  `null` until the user picks, so this default lives beside the list that defines it.
  const preset: Preset = s.preset ?? PRESETS[0].id;
  const { opts, receptor, pairIdx, outcome, microbe, enzMicrobe,
          binders, path, conf, prod, hot, enz,
          tab, nlQ, nl, nlBusy, nlErr } = s;

  //  Local on purpose — see the component note. A preset fetch is cancelled by unmount, so a stored
  //  `busy` would reopen the panel onto a spinner nothing will ever clear.
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  //  History is loaded once from localStorage. See lib/askHistory.ts for why it is cleared on
  //  sign-out: an answer body carries verbatim provenance sentences from a gated graph.
  const [history, setHistory] = useState<AskHistoryEntry[]>(() => IS_PUBLIC ? [] : loadHistory());

  //  ── BYOK ─────────────────────────────────────────────────────────────────────────────────────
  //  The visitor's own AI Studio key. LOCAL, not in the session store: the session store is
  //  in-memory and dies with the tab, which is right for an answer and wrong for a credential the
  //  user should only have to paste once. See lib/askKey.ts.
  const [userKey, setUserKey] = useState<string>(() => IS_PUBLIC ? "" : loadKey());
  const [keyDraft, setKeyDraft] = useState("");
  /*
   * ── THE "?" is a hover **AND** CLICK POPOVER (2026-08-18, operator-reported) ─────────────────
   * "DOESN'T HAPPEN". A `title` tooltip is not a hover affordance in any useful sense: the browser
   * delays it ~1-2s, renders it in unstyled OS chrome, truncates long text, cannot be styled or
   * measured, and NEVER fires on touch. So the explanation was reachable only by clicking, which is
   * exactly the report.
   * Two states, not one, because hover and click mean different things. `hover` is a peek that
   * closes itself when the pointer leaves; `pinned` is a deliberate act that survives until it is
   * dismissed. Collapsing them into one boolean makes the panel either flicker shut while the user
   * is reading it, or stick open after an accidental brush.
   * The mouse handlers sit on a WRAPPER containing both the button and the popover, so moving the
   * pointer from one to the other does not cross a gap and close it — the classic hover-menu bug.

*/
  const [helpPinned, setHelpPinned] = useState(false);
  const [helpHover, setHelpHover] = useState(false);
  //   `undefined` means a backend predating BYOK — treat as "the server has a key", because
  //  assuming otherwise would prompt every user of an older deployment for one they do not need.
  const serverHasKey = opts?.server_key_present !== false;
  //  The ONLY state that blocks asking. Note what it is NOT gated on: the presets, the graph and
  //  every cited sentence work regardless, which is why this is a prompt and not a paywall.
  const needsKey = !IS_PUBLIC && !serverHasKey && !userKey;
  const helpOpen = helpPinned || helpHover || needsKey;
  /*
   *  The key section renders whether or not the server has a key (2026-08-18, operator).
   * It used to be `{!serverHasKey && …}`, so on a deployment carrying `GEMINI_API_KEY` the entire
   * block — including the aistudio.google.com link — was absent from the DOM. That is the second
   * because on their deployment there was structurally nothing to say.
   * It is now always present and only its EMPHASIS changes: expanded and load-bearing when a key is
   * required, collapsed and optional when the host supplies one. Someone who would rather spend
   * their own AI Studio quota than the host's can always find the control, and the link is visible
   * without expanding anything.

*/
  const [keyOpen, setKeyOpen] = useState(false);
  const keySectionOpen = keyOpen || !serverHasKey;

  /*
   *  Open the panel when the requirement becomes known — as an effect, not a render derivation.
   * `needsKey` cannot be true on the first paint: it depends on `opts.server_key_present`, and
   * `opts` is null until `/api/ask/options` resolves. Rendering the block from
   * `(helpOpen || needsKey)` alone therefore raced the fetch — measured 2026-08-17, the block stayed
   * shut on a keyless deployment through the initial load and only appeared after some LATER
   * unrelated re-render (switching tabs, clicking "?"). The store was propagating correctly; the
   * bug was expecting a value that arrives asynchronously to be reflected by a condition evaluated
   * once on mount.
   * Latching `helpOpen` on the transition is also the honest model of the intent: the panel opens
   * BECAUSE we learned a key is required. It never force-CLOSES — a user who dismissed it after
   * pasting a key should not have it reopened underneath them.

*/
  useEffect(() => {
    if (needsKey) setHelpPinned(true);
  }, [needsKey]);

  /*
* ESC closes a PINNED popover. A panel that opens on click and has no keyboard dismissal is a
   *  trap for anyone not using a mouse; `needsKey` still forces it open, because that is a
   *  requirement rather than a disclosure.
*/
  useEffect(() => {
    if (!helpPinned) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setHelpPinned(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [helpPinned]);

  /*
   *  Writes to the store, never to component state, and that is the whole point of the rewrite.
   * This function outlives its component: the user can close the panel two seconds into a 13-second
   * question. Writing through the store means the answer lands whether or not anything is mounted,
   * and `nlBusy` is cleared by the `finally` in the same way — so reopening shows the finished
   * answer instead of a request that vanished.
   * `history` is the one exception and it is safe: `appendHistory` persists to localStorage inside
   * the call, so the entry is recorded even when the `setHistory` that follows is a no-op on an
   * unmounted component.

*/
  async function runNl(q?: string) {
    if (IS_PUBLIC) {
      patchSession({ nlErr: "Model execution is disabled for public access. The worked examples use bounded graph queries and remain available." });
      return;
    }
    const question = (q ?? getSession().nlQ).trim();
    if (!question) return;
    patchSession({ nlQ: question, nlBusy: true, nlErr: "", nl: null });
    try {
      //  Read the key at CALL time rather than closing over it, so a key pasted while an earlier
      //  question was in flight is the one the next call uses.
      const res = await api.askNl(question, 25, loadKey());
      patchSession({ nl: res });
      //   Record refusals too. An `ok: false` answer ("'X' is not a Microbe in this graph") is the
      //  most useful thing in the history — it tells the user what this graph does not hold, which
      //  is a real answer and the one they are most likely to want to revisit.
      setHistory(appendHistory({
        ts: Date.now(),
        q: question,
        ok: Boolean(res?.ok),
        tool: (res as { tool?: string })?.tool,
        answer: (res as { answer?: string })?.answer ?? undefined,
        reason: (res as { reason?: string })?.reason ?? undefined,
        unsupported_mentions: (res as { unsupported_mentions?: string[] })?.unsupported_mentions,
        miscited_claims: (res as { miscited_claims?: AskHistoryEntry["miscited_claims"] })?.miscited_claims,
      }));
    } catch (e) {
      //   The server's own sentence is the useful part. `api.get` now forwards the `detail` from a
      //  failed response, and the ask layer writes actionable ones — `BYOK_REQUIRED: …` when the
      //  deployment carries no key, or the provider's rejection when a supplied key is bad. Replacing
      //  that with a generic string would throw away the only thing that tells the user what to do.
      const msg = String((e as Error)?.message || e);
      patchSession({ nlErr: msg.replace(/^BYOK_REQUIRED:\s*/, "") });
      //  A user who just hit this wall should not go hunting for the control that fixes it, so the
      //  popover is pinned AND the key section expanded — one is useless without the other.
      if (msg.includes("BYOK_REQUIRED")) { setHelpPinned(true); setKeyOpen(true); }
    } finally {
      patchSession({ nlBusy: false });
    }
  }

  /*
   * Subject lists are re-fetched on every mount so a stale cache self-heals — but the defaults are
   * applied ONLY where the store is still empty.
   *  That guard is load-bearing. This effect used to assign `o.receptors[0]` unconditionally, which
   * was correct while the component was the only thing that remembered a selection. Now that the
   * selection survives the panel, an unguarded assignment would silently reset the user's chosen
   * receptor/outcome/microbe to the top of the list every time they reopened Ask — the same "it just
   * resets" complaint, moved one layer down.

*/
  useEffect(() => {
    let cancelled = false;
    api.askOptions()
      .then((o) => {
        if (cancelled) return;
        const cur = getSession();
        //  Keep the user's selection only while the served menu still offers it; a stale or
        //  default subject would request an example that does not exist.
        const keep = (value: string, names: string[]) => (value && names.includes(value) ? value : names[0] ?? "");
        const producers = [...new Set(o.path_pairs.map((p) => p.microbe))];
        patchSession({
          opts: o,
          receptor: keep(cur.receptor, o.receptors.map((r) => r.name)),
          outcome: keep(cur.outcome, o.conflict_outcomes.map((r) => r.name)),
          microbe: keep(cur.microbe, producers),
          enzMicrobe: keep(cur.enzMicrobe, (o.enzyme_microbes ?? []).map((r) => r.name)),
          pairIdx: cur.pairIdx < o.path_pairs.length ? cur.pairIdx : 0,
        });
      })
      .catch((e) => { if (!cancelled) setErr(String(e)); });
    return () => { cancelled = true; };
  }, []);

  const pair = opts?.path_pairs[pairIdx];

  //  Run on every subject change — a preset the user has to "submit" reads as a form, not an answer.

  //  The fetch is INLINE in the effect rather than routed through a `useMemo`'d closure the effect
  //  does not list in its deps — that shape can fire a stale closure, and the `cancelled` guard here
  //  also drops an out-of-order resolve when the subject is changed mid-flight.

  //   For the record: this was NOT the cause of the "preset returns nothing" failure the harness
  //  first reported. That was the harness itself sleeping a fixed 3.5 s while the force simulation
  //  restarted and starved the main thread. The refactor is kept because it is the more robust
  //  shape, not because it fixed the observed symptom — saying otherwise would be a false cause
  //  recorded in a comment.
  useEffect(() => {
    if (!opts) return;
    let cancelled = false;
    (async () => {
      setBusy(true); setErr(null);
      try {
        if (preset === "binders" && receptor) {
          const d = await api.askBinders(receptor); if (!cancelled) patchSession({ binders: d });
        } else if (preset === "path" && pair) {
          const d = await api.askPath(pair.microbe, pair.outcome); if (!cancelled) patchSession({ path: d });
        } else if (preset === "conflicts" && outcome) {
          const d = await api.askConflicts(outcome); if (!cancelled) patchSession({ conf: d });
        } else if (preset === "produces" && microbe) {
          const d = await api.askProduces(microbe); if (!cancelled) patchSession({ prod: d });
        } else if (preset === "enzyme" && enzMicrobe) {
          const d = await api.askEnzyme(enzMicrobe); if (!cancelled) patchSession({ enz: d });
        } else if (preset === "hotspots") {
          const d = await api.askConflictOutcomes(); if (!cancelled) patchSession({ hot: d });
        }
      } catch (e) { if (!cancelled) setErr(String(e)); }
      finally { if (!cancelled) setBusy(false); }
    })();
    return () => { cancelled = true; };
  }, [opts, preset, receptor, pairIdx, outcome, microbe, enzMicrobe]);

  const meta = PRESETS.find((p) => p.id === preset)!;
  const publicBounds = (preset === "binders" ? binders : preset === "path" ? path
    : preset === "conflicts" ? conf : preset === "produces" ? prod : preset === "enzyme" ? enz : hot)?.public_bounds;

  return (
    /*
  Docked, not full-cover. This was `inset: 0` — an opaque sheet over the whole canvas, so
       asking a question HID the graph the answer is about. The knowledge chain and the 3D graph are
       two views of the same traversal and reading one while the other is invisible loses the point
       of having both. Docking right keeps the graph live and clickable alongside the answer.
       Width is a token (`--ask-w`) because App.tsx offsets the entity card by it — two files
       agreeing on a literal is how they drift.
*/
    <aside className="fade-in" style={{
      position: "absolute", top: 0, right: 0, bottom: 0, width: "var(--ask-w)",
      zIndex: 20, background: "var(--panel)",
      borderLeft: "1px solid var(--line)", boxShadow: "-12px 0 32px rgba(0,0,0,.28)",
      display: "flex", flexDirection: "column",
    }}>
      {/*
 ── RESIZE HANDLE ────────────────────────────────────────────────────────────────────
        *  It writes the css token, not local state, and that is the whole reason it is safe.
        * `--ask-w` is read by TWO files: this panel's width and App.tsx's offset for the entity
        * card. Holding the width in React state here would move the panel and leave the card
        * behind it — the drift the token was introduced to prevent. Setting the variable on
        * `documentElement` keeps the single source of truth and both readers update together.
        * Bounds are clamped to 320px and 70% of the viewport: narrower and the answer text stops
        * wrapping usefully, wider and the graph the answer is ABOUT is squeezed out, which is the
        * failure the panel was docked (rather than full-cover) to avoid in the first place.
*/}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the Ask panel"
        title="Drag to resize"
        onPointerDown={(e) => {
          e.preventDefault();
          (e.target as HTMLElement).setPointerCapture(e.pointerId);
          const startX = e.clientX;
          const startW = document.documentElement.getBoundingClientRect().width;
          const cur = parseFloat(getComputedStyle(document.documentElement)
            .getPropertyValue("--ask-w")) || 480;
          const onMove = (ev: PointerEvent) => {
            //  Dragging LEFT widens: the panel is docked right, so its left edge moving left
            //  grows it. Getting this sign wrong makes the handle feel broken rather than inverted.
            const next = Math.min(Math.max(cur + (startX - ev.clientX), 320), startW * 0.7);
            document.documentElement.style.setProperty("--ask-w", `${Math.round(next)}px`);
          };
          const onUp = () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
          };
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        }}
        onDoubleClick={() => document.documentElement.style.removeProperty("--ask-w")}
        style={{
          position: "absolute", left: -3, top: 0, bottom: 0, width: 7,
          cursor: "col-resize", zIndex: 21, touchAction: "none",
        }}
      />
      <header style={{
        display: "flex", alignItems: "center", gap: "var(--s3)",
        padding: "var(--s3) var(--s4)", borderBottom: "1px solid var(--line)",
      }}>
        <strong style={{ fontSize: "var(--fs-lg)" }}>Ask</strong>
        <div style={{ display: "flex", gap: "var(--s1)" }} role="tablist">
          <button className="btn" role="tab" aria-selected={tab === "ask"}
                  aria-pressed={tab === "ask"} onClick={() => patchSession({ tab: "ask" })}>{IS_PUBLIC ? "Ask Custom Question (BYOK)" : "Ask anything"}</button>
          <button className="btn" role="tab" aria-selected={tab === "presets"}
                  aria-pressed={tab === "presets"} onClick={() => patchSession({ tab: "presets" })}>Worked examples</button>
        </div>
        <button className="btn" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
      </header>

      {/*
 PLAIN-LANGUAGE ASK — above the presets on purpose.
        * The presets can only offer subjects the graph is Measured to cover, which is why they are
        * dropdowns and not a text box. That guarantee is real and worth keeping, but it also means
        * a question the presets do not anticipate ("what is related to dementia?") had no entrance
        * at all. This box routes the question to one of those same graph queries and narrates only
        * the rows it returns — so it widens the door without weakening the provenance guarantee.
        * A refusal is a first-class answer here: an excluded lane or an unresolvable entity comes
        * back as `ok:false` with a reason, which is rendered instead of prose.
*/}
      {/*
 Public: the visitor's own key, through the bounded public worker (components/ByokAsk).
*/}
      {tab === "ask" && IS_PUBLIC && <ByokAsk available={opts?.nl_available === true} />}
      {tab === "ask" && !IS_PUBLIC && (
      <>
      <div style={{ padding: "var(--s3) var(--s4)", borderBottom: "1px solid var(--line)" }}>
        <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center" }}>
          <input
            className="field"
            style={{ flex: 1, minWidth: 220 }}
            placeholder="Ask in plain language — e.g. what is related to dementia?"
            value={nlQ}
            onChange={(e) => patchSession({ nlQ: e.target.value })}
            onKeyDown={(e) => { if (e.key === "Enter") runNl(); }}
            aria-label="Ask a question in plain language"
          />
          {/*
  ` => runNl`, NEVER `onClick={runNl}`: runNl now takes an optional question, so
            * passing the handler directly hands it the MouseEvent as `q` and `.trim()` blows up.
*/}
          <button className="btn" onClick={() => runNl()}
                  disabled={IS_PUBLIC || nlBusy || !nlQ.trim() || needsKey}
                  title={IS_PUBLIC ? "Model execution is disabled for public access; worked examples are available" : needsKey ? "Add your Google AI Studio key to ask in plain language" : ""}>
            {nlBusy ? "Asking…" : "Ask"}
          </button>
          {/*
 ── THE "?" and its popover ──────────────────────────────────────────────────────
            * The wrapper carries the pointer handlers and the positioning context, so travelling
            * from the button into the panel never crosses a gap that would close it. `focus`/`blur`
            * open it for keyboard users, who get no pointer events at all.
*/}
          <span
            style={{ position: "relative", display: "inline-flex" }}
            onMouseEnter={() => setHelpHover(true)}
            onMouseLeave={() => setHelpHover(false)}
          >
            <button className="chip" onClick={() => setHelpPinned((v) => !v)}
                    onFocus={() => setHelpHover(true)}
                    onBlur={() => setHelpHover(false)}
                    aria-expanded={helpOpen} aria-label="How the plain-language ask works"
                    data-testid="ask-help-toggle"
                    style={{ padding: "0 8px", fontWeight: 700,
                             borderColor: needsKey ? "var(--warn)" : undefined,
                             color: needsKey ? "var(--warn)" : undefined }}>?</button>

            {helpOpen && (
              /*
 Anchored to the button's RIGHT edge so it grows leftward and cannot push itself off
                 the panel, which is only `--ask-w` wide (min 380px).
*/
              <div className="card fade-in" role="dialog" data-testid="ask-help-popover"
                   aria-label="How the plain-language ask works"
                   style={{
                     position: "absolute", top: "calc(100% + 8px)", right: 0, zIndex: 40,
                     width: 360, maxWidth: "min(360px, 76vw)", padding: "var(--s3)",
                     background: "var(--panel)", boxShadow: "var(--shadow)",
                     textAlign: "left", cursor: "auto",
                   }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)" }}>
                  <span className="lbl" style={{ flex: 1 }}>How this works</span>
                  {helpPinned && (
                    <button className="chip" style={{ padding: "0 7px" }}
                            aria-label="Close" onClick={() => setHelpPinned(false)}>×</button>
                  )}
                </div>
                <p className="muted" style={{ margin: "var(--s2) 0 0", fontSize: "var(--fs-sm)",
                                              lineHeight: 1.6 }}>
                  Ask anything about a microbe, metabolite, receptor or condition. The question is
                  routed to one of this graph's own queries, and the answer is written{" "}
                  <strong>only from the rows that query returned</strong> — so every claim carries
                  the paper and the exact sentence it came from, and a question this graph does
                  not cover is declined rather than guessed.
                </p>

                {/*
 ── THE KEY — always present, emphasis varies ───────────────────────────────
                  * Collapsed to a one-line offer when the host supplies a key, expanded and
                  * required when it does not. Either way the AI Studio link is reachable, which is
                  * what was missing when this whole block was hidden behind `!serverHasKey`.
*/}
                {!IS_PUBLIC && <div style={{ marginTop: "var(--s3)", paddingTop: "var(--s3)",
                              borderTop: "1px solid var(--line)" }}>
                  {serverHasKey && !keySectionOpen ? (
                    <button className="btn" onClick={() => setKeyOpen(true)}
                            data-testid="ask-byok-expand"
                            style={{ fontSize: "var(--fs-xs)", padding: "2px 8px" }}>
                      Use your own Google AI Studio key instead →
                    </button>
                  ) : (
                    <>
                      <div className="lbl">Your Google AI Studio key</div>
                      <p className="dim" style={{ margin: "var(--s1) 0 var(--s2)",
                                                  fontSize: "var(--fs-sm)", lineHeight: 1.55 }}>
                        {serverHasKey
                          ? <>This site answers with its own key by default. Supply yours to use
                              your own quota instead. </>
                          : <>This site does not run a model on your behalf, so plain-language
                              asking uses a key you supply. </>}
                        It is stored <strong>in this browser only</strong>, sent to nothing but this
                        app, and cleared when you sign out.{" "}
                        <a href="https://aistudio.google.com/apikey" target="_blank"
                           rel="noreferrer" style={{ color: "var(--accent)" }}>
                          Get a free key at Google AI Studio →
                        </a>{" "}
                        Everything else here — the graph, the worked examples, every cited
                        sentence — works without one.
                      </p>
                      {userKey ? (
                        <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center",
                                      flexWrap: "wrap" }}>
                          <span className="chip mono" title="Stored in this browser only">
                            key {masked(userKey)}
                          </span>
                          <button className="btn"
                                  style={{ padding: "1px 8px", fontSize: "var(--fs-xs)" }}
                                  onClick={() => { setUserKey(clearKey()); setKeyDraft(""); }}>
                            Forget this key
                          </button>
                        </div>
                      ) : (
                        <div style={{ display: "flex", gap: "var(--s2)", alignItems: "center" }}>
                          {/*
 `type="password"` so it is not shoulder-readable, and autoComplete off
                              so no password manager offers to store a key it will mis-handle.
*/}
                          <input
                            className="field" type="password" autoComplete="off" spellCheck={false}
                            style={{ flex: 1, minWidth: 160 }}
                            placeholder="Paste your AI Studio key"
                            value={keyDraft}
                            data-testid="ask-byok-input"
                            onChange={(e) => setKeyDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" && looksLikeKey(keyDraft)) {
                                setUserKey(saveKey(keyDraft)); setKeyDraft("");
                              }
                            }}
                            aria-label="Your Google AI Studio API key"
                          />
                          <button className="btn" disabled={!looksLikeKey(keyDraft)}
                                  onClick={() => { setUserKey(saveKey(keyDraft)); setKeyDraft(""); }}>
                            Save
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </div>}
              </div>
            )}
          </span>
        </div>
        {nlErr && (
          <div style={{ marginTop: "var(--s2)", color: "var(--ink-2)", fontSize: 13 }}>{nlErr}</div>
        )}
        {/*
  Classes must exist. The first version used `btn-ghost`, which is defined NOWHERE in
          * index.html (only `.btn` and `.chip` are), so every history control rendered as an
          * unstyled browser default — no border, no padding, inconsistent line-height — and the
          * nested button-inside-inline-flex-span made the row jitter on hover because `.btn:active`
          * applies a translateY. Rebuilt on `.chip`, which is the primitive this actually is: a
          * small, rounded, non-primary affordance. One button per row, delete is a span inside it,
          * so there is no nested-interactive layout shift.
*/}
        {history.length > 0 && (
          <div style={{ marginTop: "var(--s3)" }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between",
                          marginBottom: "var(--s2)", gap: "var(--s2)" }}>
              <span style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: ".06em",
                             color: "var(--ink-2)" }}>
                Recent questions ({history.length})
              </span>
              <button
                className="btn"
                style={{ fontSize: 11, padding: "2px 8px" }}
                onClick={() => setHistory(clearHistory())}
                title="Clear locally stored question history"
              >Clear</button>
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--s2)" }}>
              {history.map((h) => {
                //  Either guard firing marks the chip: one means the prose named something absent
                //  from the evidence, the other that a citation does not belong to its claim.
                const flagged = Boolean(h.unsupported_mentions?.length || h.miscited_claims?.length);
                return (
                  <span
                    key={h.ts}
                    className="chip"
                    style={{
                      //  A refusal is muted, not hidden: "not in this graph" is a real answer.
                      opacity: h.ok ? 1 : 0.62,
                      borderColor: flagged ? "var(--warn)" : undefined,
                      maxWidth: "100%",
                    }}
                    title={flagged
                      ? ["⚠ verification flags:",
                         h.unsupported_mentions?.length
                           ? `not in evidence: ${h.unsupported_mentions.join(", ")}` : "",
                         h.miscited_claims?.length
                           ? `miscited: ${h.miscited_claims.map((m) => m.entity_absent_from_cited_sentence).join(", ")}` : "",
                        ].filter(Boolean).join("\n")
                      : (h.answer || h.reason || h.q)}
                  >
                    <button
                      onClick={() => runNl(h.q)}
                      style={{
                        //  Unstyled-by-intent: the `.chip` parent owns the border, background and
                        //  radius, so this must contribute NOTHING of its own or it double-draws.
                        background: "none", border: "none", padding: 0, margin: 0,
                        font: "inherit", color: "inherit", cursor: "pointer",
                        maxWidth: 240, overflow: "hidden", textOverflow: "ellipsis",
                        whiteSpace: "nowrap", display: "block",
                      }}
                    >{h.q}</button>
                    <button
                      onClick={() => setHistory(removeHistory(h.ts))}
                      aria-label={`Remove "${h.q}" from history`}
                      style={{
                        background: "none", border: "none", padding: "0 0 0 2px", margin: 0,
                        font: "inherit", lineHeight: 1, color: "var(--ink-2)", cursor: "pointer",
                        opacity: 0.7, flex: "0 0 auto",
                      }}
                    >×</button>
                  </span>
                );
              })}
            </div>
          </div>
        )}
      </div>
      {/*
 Answer lives in its own flex:1 SCROLL REGION — this is the fix. A cited answer over a
        * disease can run to many paragraphs of quoted sentences, and previously it rendered inside
        * the fixed header block and simply ran off the bottom of the panel.
*/}
      <div style={{ flex: 1, overflow: "auto", padding: "var(--s4)" }}>
        {nlBusy && <Loading rows={2} />}
        {!nlBusy && !nl && !nlErr && (
          <Empty>
            Ask about a disease, a receptor, or a microbe. Every claim comes back with the PMID and
            the exact sentence it was read out of — and a question this graph does not cover
            is declined rather than guessed.
          </Empty>
        )}
        {nl && (
          <div>
            {nl.ok === false ? (
              <div style={{ color: "var(--ink-2)", fontSize: 13 }}>
                Not answerable from this graph — {nl.reason}
              </div>
            ) : (
              <>
                <div style={{ fontSize: 12, color: "var(--ink-2)", marginBottom: "var(--s1)" }}>
                  graph query: <code>{nl.tool}</code>
                  {nl.args && Object.keys(nl.args).length > 0 &&
                    <> · {Object.entries(nl.args).map(([k, v]) => `${k}=${v}`).join(", ")}</>}
                </div>
                {/*
  WAS `whiteSpace: pre-wrap` with the raw string. The writer emits markdown —
                  * `**bold**` section heads, nested bullets, italicised binomials — and every
                  * marker rendered literally, so a structured answer arrived as a wall of text with
                  * asterisks in it. `Markdown` also turns each `(PMID …)` group into a PubMed link,
                  * which is the part that actually matters: a cited answer whose citations are not
                  * clickable still makes the reader do the lookup by hand.
*/}
                {/*
  The chain goes above the prose. The structured traversal is what
                  * distinguishes this from a general model; putting it under the answer
                  * means the reader has already judged the system on a paragraph of text
                  * by the time they reach it. Renders nothing when the tool has no chain
                  * mapping, so a new tool degrades to prose rather than to an error.
*/}
                <KnowledgeChain tool={nl.tool} rows={(nl as { rows?: unknown }).rows}
                                onFocus3D={onFocus3D} />
                <Markdown text={nl.answer || ""} />
              </>
            )}
          </div>
        )}
      </div>

      </>
      )}

      {tab === "presets" && (
      <>
      <div style={{ display: "flex", gap: "var(--s2)", padding: "var(--s3) var(--s4)",
                    borderBottom: "1px solid var(--line)", flexWrap: "wrap" }}>
        {PRESETS.map((p) => (
          <button key={p.id} className="btn" aria-pressed={preset === p.id}
                  style={{ maxWidth: 340, textAlign: "left", lineHeight: 1.35 }}
                  onClick={() => patchSession({ preset: p.id })}>{p.q}</button>
        ))}
      </div>

      <div style={{ padding: "var(--s3) var(--s4)", borderBottom: "1px solid var(--line)",
                    display: "flex", gap: "var(--s4)", alignItems: "flex-end", flexWrap: "wrap" }}>
        {preset === "binders" && (
          <label style={{ minWidth: 280 }}>
            <span className="lbl">receptor</span>
            <select className="field" value={receptor} onChange={(e) => patchSession({ receptor: e.target.value })}>
              {opts?.receptors.map((r) => (
                <option key={r.name} value={r.name}>
                  {r.name} — {r.microbes} microbes, {r.metabolites} metabolites
                </option>
              ))}
            </select>
          </label>
        )}
        {preset === "path" && (
          <label style={{ minWidth: 340 }}>
            <span className="lbl">microbe → outcome</span>
            <select className="field" value={pairIdx} onChange={(e) => patchSession({ pairIdx: Number(e.target.value) })}>
              {opts?.path_pairs.map((p, i) => (
                <option key={`${p.microbe}|${p.outcome}`} value={i}>
                  {p.microbe} → {p.outcome} ({p.bridges} bridging metabolites)
                </option>
              ))}
            </select>
          </label>
        )}
        {preset === "conflicts" && (
          <label style={{ minWidth: 300 }}>
            <span className="lbl">outcome</span>
            <select className="field" value={outcome} onChange={(e) => patchSession({ outcome: e.target.value })}>
              {opts?.conflict_outcomes.map((o) => (
                <option key={o.name} value={o.name}>{o.name} — {o.conflicting} conflicting entities</option>
              ))}
            </select>
          </label>
        )}
        {preset === "produces" && (
          <label style={{ minWidth: 300 }}>
            <span className="lbl">microbe</span>
            <select className="field" value={microbe} onChange={(e) => patchSession({ microbe: e.target.value })}>
              {[...new Set((opts?.path_pairs ?? []).map((p) => p.microbe))].map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </select>
          </label>
        )}
        {preset === "enzyme" && (
          <label style={{ minWidth: 300 }}>
            <span className="lbl">microbe</span>
            <select className="field" value={enzMicrobe}
                    onChange={(e) => patchSession({ enzMicrobe: e.target.value })}>
              {(opts?.enzyme_microbes ?? []).map((m) => (
                <option key={m.name} value={m.name}>
                  {m.name} ({m.enzymes} enzyme{m.enzymes === 1 ? "" : "s"})
                </option>
              ))}
            </select>
          </label>
        )}
        {/*
 The promise and the caveat are visually SEPARATE, because they are read at different
            moments: `gets` sets the expectation before the answer arrives, `caveat` is what stops
            the answer being over-read once it has. Running them together as one grey paragraph —
            which is what the previous single line did — meant the caveat was skipped with the
            explanation.
*/}
        <div style={{ margin: 0, maxWidth: 480, display: "grid", gap: 2 }}>
          <p className="dim" style={{ margin: 0, fontSize: "var(--fs-sm)" }}>{meta.gets}</p>
          {meta.caveat && (
            <p style={{ margin: 0, fontSize: "var(--fs-sm)", color: "var(--warn, #b45309)" }}>
              <span aria-hidden>⚠ </span>{meta.caveat}
            </p>
          )}
        </div>
        {busy && <span className="spin" style={{ marginLeft: "auto" }} />}
      </div>

      <div style={{ flex: 1, overflow: "auto", padding: "var(--s4)" }}>
        {IS_PUBLIC && publicBounds?.truncated && <p className="dim" role="note">{publicBounds.note}</p>}
        {err && (
          <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--neg)",
                                         color: "var(--neg)", marginBottom: "var(--s3)" }}>{err}</div>
        )}
        {!opts && !err && <Loading />}

        {opts && preset === "binders" && (busy && !binders ? <Loading /> : !binders ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s4)" }}>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{binders.n_microbes}</strong> microbes produce{" "}
              <strong>{binders.n_metabolites}</strong> metabolites that engage{" "}
              <strong>{binders.receptor}</strong>.
            </p>
            {binders.groups.length === 0 && <Empty>No chain reaches this receptor on the current graph.</Empty>}
            {binders.groups.map((g) => (
              <section key={g.metabolite} className="card" style={{ padding: "var(--s4)" }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "var(--fs-lg)" }}>{g.metabolite}</strong>
                  <span className="mono dim">{g.metabolite_id}</span>
                  <span className="dim">→</span>
                  <strong>{g.receptor}</strong>
                  <span className="mono dim">{g.receptor_id}</span>
                  <span className="chip" style={{ marginLeft: "auto" }}>{g.n_microbes} producers</span>
                </div>
                <HopBlock hop={g.binds} prefix="metabolite → receptor" />
                <div style={{ marginTop: "var(--s4)", borderTop: "1px solid var(--line)", paddingTop: "var(--s3)" }}>
                  <span className="lbl">producing microbes</span>
                  {g.microbes.map((m) => (
                    <div key={m.name} className="row-hover" style={{ padding: "var(--s2)" }}>
                      <div style={{ display: "flex", gap: "var(--s2)", alignItems: "baseline", flexWrap: "wrap" }}>
                        <strong>{m.name}</strong><span className="mono dim">{m.grounding}</span>
                      </div>
                      <HopBlock hop={m.produces} prefix="microbe → metabolite" />
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </div>
        ))}

        {opts && preset === "path" && (busy && !path ? <Loading /> : !path ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s4)" }}>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{path.n_bridges}</strong> metabolite bridges from <strong>{path.microbe}</strong> to{" "}
              <strong>{path.outcome}</strong>. {path.note}
            </p>
            {path.bridges.length === 0 && <Empty>No bridging metabolite links this pair on the current graph.</Empty>}
            {path.bridges.map((b) => (
              <section key={b.metabolite} className="card" style={{ padding: "var(--s4)" }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)", flexWrap: "wrap" }}>
                  <span className="dim">{path.microbe}</span><span className="dim">→</span>
                  <strong style={{ fontSize: "var(--fs-lg)" }}>{b.metabolite}</strong>
                  <span className="mono dim">{b.metabolite_id}</span>
                  <span className="dim">→</span><span className="dim">{path.outcome}</span>
                  {b.contradicted && (
                    <span className="chip" style={{ marginLeft: "auto", color: "var(--warn)",
                                                    borderColor: "var(--warn)" }}>
                      opposing evidence
                    </span>
                  )}
                </div>
                <HopBlock hop={b.hop1} prefix="hop 1 · microbe → metabolite" />
                {b.outcome_edges.map((e, i) => (
                  <HopBlock key={i} hop={e} prefix={`hop 2 · metabolite → outcome`} />
                ))}
                {b.receptors.length > 0 && (
                  <div style={{ marginTop: "var(--s3)", paddingTop: "var(--s3)",
                                borderTop: "1px solid var(--line)" }}>
                    <span className="lbl">receptors this metabolite engages</span>
                    <div style={{ display: "flex", gap: "var(--s2)", flexWrap: "wrap" }}>
                      {b.receptors.map((r) => (
                        <span key={r.receptor} className="chip">
                          {r.receptor} <span className="dim mono">{r.edge_type}</span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </section>
            ))}
          </div>
        ))}

        {opts && preset === "produces" && (busy && !prod ? <Loading /> : !prod ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s4)" }}>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{prod.microbe}</strong> produces <strong>{prod.n}</strong> metabolites here;{" "}
              <strong>{prod.n_reaching_receptor}</strong> of them engage a host receptor.
            </p>
            {prod.items.length === 0 && <Empty>No production edges for this microbe.</Empty>}
            {prod.items.map((it) => (
              <section key={it.metabolite} className="card" style={{ padding: "var(--s4)" }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "var(--fs-lg)" }}>{it.metabolite}</strong>
                  <span className="mono dim">{it.metabolite_id}</span>
                  <span className="chip" style={{ marginLeft: "auto" }}>
                    {it.n_receptors} receptor{it.n_receptors === 1 ? "" : "s"}
                  </span>
                </div>
                <HopBlock hop={it.produces} prefix="microbe → metabolite" />
                {it.receptors.length > 0 && (
                  <div style={{ marginTop: "var(--s3)", paddingTop: "var(--s3)",
                                borderTop: "1px solid var(--line)" }}>
                    <span className="lbl">binds / activates</span>
                    <div style={{ display: "flex", gap: "var(--s2)", flexWrap: "wrap" }}>
                      {it.receptors.map((r) => (
                        <span key={r.receptor} className="chip">
                          {r.receptor} <span className="dim mono">{r.edge_type}</span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </section>
            ))}
          </div>
        ))}

        {opts && preset === "enzyme" && (busy && !enz ? <Loading /> : !enz ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s4)" }}>
            {/*
 The quality caveat rides WITH the result, not in a footnote. This lane measured
                18.33% mis-binding and it is the worst in the graph; showing its rows without that
                number attached would be the one thing this project must not do.
*/}
            <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--warn)",
                                           color: "var(--warn)", fontSize: "var(--fs-sm)" }}>
              {enz.quality_note}
            </div>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{enz.microbe}</strong> encodes <strong>{enz.n}</strong> enzymes here;{" "}
              <strong>{enz.n_catalysing}</strong> of them catalyse a metabolite in this graph.
            </p>
            {enz.items.length === 0 && <Empty>No enzyme edges for this microbe.</Empty>}
            {enz.items.map((it) => (
              <section key={it.enzyme} className="card" style={{ padding: "var(--s4)" }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)",
                              flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "var(--fs-lg)" }}>{it.enzyme}</strong>
                  <span className="mono dim">{it.enzyme_id}</span>
                  <span className="chip" style={{ marginLeft: "auto" }}>
                    {it.n_metabolites} metabolite{it.n_metabolites === 1 ? "" : "s"}
                  </span>
                </div>
                <HopBlock hop={it.encodes} prefix="microbe \u2192 enzyme" />
                {it.metabolites.length > 0 && (
                  <div style={{ marginTop: "var(--s3)", paddingTop: "var(--s3)",
                                borderTop: "1px solid var(--line)" }}>
                    <span className="lbl">catalyses</span>
                    <div style={{ display: "flex", gap: "var(--s2)", flexWrap: "wrap" }}>
                      {it.metabolites.map((m) => (
                        <span key={m.metabolite} className="chip">
                          {m.metabolite} <span className="dim mono">{m.edge_type}</span>
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              </section>
            ))}
          </div>
        ))}

        {opts && preset === "hotspots" && (busy && !hot ? <Loading /> : !hot ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s3)" }}>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{hot.n}</strong> outcomes ranked by how many entities carry opposing evidence.
              {" "}{hot.note}
            </p>
            {!hot.condition_available && (
              <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--warn)" }}>
                <span className="muted">
                  No condition spans on this graph build, so the context-dependent share cannot be
                  computed yet.
                </span>
              </div>
            )}
            {hot.items.map((o) => (
              <section key={o.outcome} className="card row-hover"
                       style={{ padding: "var(--s3) var(--s4)", display: "flex",
                                alignItems: "baseline", gap: "var(--s3)" }}>
                <strong style={{ minWidth: 220 }}>{o.outcome}</strong>
                <span className="mono dim" style={{ fontSize: "var(--fs-xs)" }}>{o.outcome_id}</span>
                <span className="chip" style={{ marginLeft: "auto" }}>
                  {o.conflicting} conflicting entities
                </span>
                <span className="chip">support {o.total_support}</span>
                {o.with_conditions > 0 && (
                  <span className="chip" style={{ color: "var(--accent)", borderColor: "var(--accent)" }}>
                    {o.with_conditions} with conditions
                  </span>
                )}
              </section>
            ))}
          </div>
        ))}

        {opts && preset === "conflicts" && (busy && !conf ? <Loading /> : !conf ? <Empty>No result yet.</Empty> : (
          <div className="fade-in" style={{ display: "grid", gap: "var(--s4)" }}>
            <p className="muted" style={{ margin: 0 }}>
              <strong>{conf.n}</strong> entities carry opposing evidence for{" "}
              <strong>{conf.outcome}</strong>. Nothing is resolved, ranked or dropped.
            </p>
            {/*
 The caveat travels with the thing it qualifies — it is not a footnote.
*/}
            {conf.condition_available && conf.classification_counts && (
              <div className="card" style={{ padding: "var(--s3)" }}>
                <span className="muted">
                  Of these, <strong>{conf.classification_counts.CONDITIONAL ?? 0}</strong> carry
                  different stated conditions on the two sides (context-dependent),{" "}
                  <strong>{conf.classification_counts.UNRESOLVED ?? 0}</strong> overlap, and{" "}
                  <strong>{conf.classification_counts.UNCLASSIFIABLE ?? 0}</strong> have no condition
                  stated on at least one side — missing evidence, not a finding of disagreement.
                  Nothing is dropped or ranked.
                </span>
              </div>
            )}
            {!conf.condition_available && (
              <div className="card" style={{ padding: "var(--s3)", borderColor: "var(--warn)" }}>
                <strong style={{ color: "var(--warn)" }}>Condition spans are not on this graph build.</strong>{" "}
                <span className="muted">
                  The stated-<code>condition</code> field is filled on 59.9% of extracted rows but
                  reaches 0 of 25,751 served relationships — it is dropped in aggregation. So these are
                  shown as opposing evidence only; classifying them as context-dependent versus genuinely
                  unresolved requires the condition span and is not claimed here.
                </span>
              </div>
            )}
            {conf.items.length === 0 && <Empty>No opposing evidence recorded for this outcome.</Empty>}
            {conf.items.map((it) => (
              <section key={it.entity} className="card" style={{ padding: "var(--s4)" }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)", flexWrap: "wrap" }}>
                  <strong style={{ fontSize: "var(--fs-lg)" }}>{it.entity}</strong>
                  <span className="mono dim">{it.entity_id}</span>
                  <span className="chip">{it.entity_class}</span>
                  {it.classification && it.classification !== "UNCLASSIFIABLE" && (
                    <span className="chip" style={{
                      marginLeft: "auto",
                      color: it.classification === "CONDITIONAL" ? "var(--accent)" : "var(--warn)",
                      borderColor: it.classification === "CONDITIONAL" ? "var(--accent)" : "var(--warn)",
                    }}>{it.classification === "CONDITIONAL"
                          ? "context-dependent — disjoint conditions"
                          : "unresolved — overlapping conditions"}</span>
                  )}
                  <span className="chip" style={{
                    marginLeft: it.classification && it.classification !== "UNCLASSIFIABLE" ? undefined : "auto",
                    color: "var(--pos)", borderColor: "var(--pos)" }}>
                    positive {it.positive.support}
                  </span>
                  <span className="chip" style={{ color: "var(--neg)", borderColor: "var(--neg)" }}>
                    negative {it.negative.support}
                  </span>
                </div>
                <div style={{ display: "grid", gap: "var(--s3)", gridTemplateColumns: "1fr 1fr",
                              marginTop: "var(--s3)" }}>
                  <div style={{ borderLeft: "3px solid var(--pos)", paddingLeft: "var(--s3)" }}>
                    <HopBlock hop={it.positive} prefix="positively associated" />
                  </div>
                  <div style={{ borderLeft: "3px solid var(--neg)", paddingLeft: "var(--s3)" }}>
                    <HopBlock hop={it.negative} prefix="negatively associated" />
                  </div>
                </div>
              </section>
            ))}
          </div>
        ))}
      </div>
    </>
      )}
    </aside>
  );
}
