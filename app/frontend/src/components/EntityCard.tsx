import { classLabel } from "../lib/spine";
/**
 * The entity summary card — what an entity IS, shown IN the app.
 *  The behaviour this replaces. Every entity click called `openCurie`, which is
 * `window.open(identifiers.org/…)`. Clicking a node did exactly one thing: leave the application.
 * There was no way to see an entity's class, its grounding, its subtype roles or its lane profile
 * without opening a tab per entity and reading a third-party registry page.
 * The external link is NOT removed — it is rendered INSIDE the card as an anchor, so the registry
 * is one deliberate click away instead of the only behaviour.
 *  It surfaces the two ambiguities the graph actually has, because both are invisible in a
 * node label and both changed how an operator read the graph this week:
 *   1. One name, several nodes — `vibrio cholerae` is a Microbe (NCBITaxon:666) AND an Outcome
 *      (DOID:1498). The card renders both and says they are different entities.
 *   2. One node, several classes — `rankl` (UniProtKB:O14788) carries BOTH `Cytokine` and
 *      `Receptor`. That is set-semantics, not a defect, and `labels(n)[0]` is non-deterministic,
 *      so the card shows the whole set rather than whichever label came back first.
 *  Role facets are labelled as ontology, not evidence. ChEBI `has_role` carries no PMID and no
 * sentence; it is a projection of ChEBI, not something extracted from our corpus. Rendering it
 * beside provenance-bearing counts without saying so would blur the one distinction this whole
 * graph exists to keep.
 */
import { useEffect, useState } from "react";
import { identifiersUrl } from "../lib/curie";

type RoleFacets = { direct: string[]; inherited: string[]; source: string };
type Lane = { edge_type: string; direction: string; other_class: string; n: number };
type Neighbour = { name: string; grounding: string | null; node_class: string; n: number;
                   primary_class?: string | null; also_valid_classes?: string[] | null };
export type Card = {
  id: string;
  name: string;
  grounding: string | null;
  classes: string[];
  taxon_rank: string | null;
  role_facets: RoleFacets | null;
  degree: { edges: number; neighbours: number };
  lanes: Lane[];
  top_neighbours: Neighbour[];
};
type Resp = {
  found: boolean;
  asked: string;
  ambiguous?: boolean;
  _ambiguity_note?: string | null;
  cards?: Card[];
  reason?: string;
};

const CLASS_TINT: Record<string, string> = {
  Microbe: "#7cc4a4", Metabolite: "#e0b25e", Receptor: "#8fb3e8",
  Outcome: "#e08a8a", Pathway: "#b79ae0", Enzyme: "#6fc0c9", Cytokine: "#e0a0c8",
};

function Chip({ text, tint }: { text: string; tint?: string }) {
  return (
    <span className="chip" style={tint ? { borderColor: tint, color: tint } : undefined}>
      {text}
    </span>
  );
}

function OneCard({ c, onPick }: { c: Card; onPick?: (name: string, curie: string | null) => void }) {
  const url = identifiersUrl(c.grounding);
  return (
    <div style={{ border: "1px solid var(--line)", borderRadius: 8, padding: "var(--s3)",
                  marginBottom: "var(--s3)" }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: "var(--s2)", flexWrap: "wrap" }}>
        <strong style={{ fontSize: 16 }}>{c.name}</strong>
        {c.classes.map((cl) => <Chip key={cl} text={cl} tint={CLASS_TINT[cl]} />)}
        {c.taxon_rank && <Chip text={`rank: ${c.taxon_rank}`} />}
      </div>

      <div style={{ fontSize: 12, color: "var(--ink-2)", marginTop: 4 }}>
        {c.grounding ? (
          url ? (
            /* The link that used to be the ONLY behaviour, now rendered in place. */
            <a href={url} target="_blank" rel="noopener noreferrer">{c.grounding} ↗</a>
          ) : <code>{c.grounding}</code>
        ) : (
          /* Grounding contract mirrored in the UI: exact-match-or-null, never a guessed id. */
          <em>no grounding — this node carries no identifier</em>
        )}
        {" · "}{c.degree.edges} edges over {c.degree.neighbours} neighbours
      </div>

      {c.classes.length > 1 && (
        <div style={{ fontSize: 12, color: "var(--ink-2)", marginTop: 6 }}>
          One node, {c.classes.length} classes — a single accession carrying more than one role.
        </div>
      )}

      {c.role_facets && (
        <div style={{ marginTop: "var(--s3)" }}>
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
            Roles <span style={{ fontWeight: 400, color: "var(--ink-2)" }}>
              — ChEBI ontology, not extracted evidence
            </span>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {c.role_facets.direct.map((r) => <Chip key={r} text={r} />)}
            {c.role_facets.inherited.slice(0, 6).map((r) => (
              <span key={r} className="chip" style={{ opacity: 0.6 }} title="inherited via is_a">
                {r}
              </span>
            ))}
          </div>
        </div>
      )}

      {c.lanes.length > 0 && (
        <div style={{ marginTop: "var(--s3)" }}>
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>Lanes</div>
          <div style={{ fontSize: 12, color: "var(--ink-2)", lineHeight: 1.7 }}>
            {c.lanes.map((l, i) => (
              <div key={i}>
                {l.direction === "out" ? "→" : "←"} <code>{l.edge_type}</code>{" "}
                {l.direction === "out" ? "→" : "←"} {l.other_class} · {l.n}
              </div>
            ))}
          </div>
        </div>
      )}

      {c.top_neighbours.length > 0 && (
        <div style={{ marginTop: "var(--s3)" }}>
          <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>Most connected</div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {c.top_neighbours.map((nb) => (
              <button key={nb.name} className="chip" style={{ cursor: onPick ? "pointer" : "default" }}
                      onClick={() => onPick?.(nb.name, nb.grounding)}
                      title={`${classLabel(nb.node_class, nb)} · ${nb.n} edges`}>
                {nb.name} <span style={{ opacity: 0.6 }}>{nb.n}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function EntityCard({
  name, curie, onPick,
}: { name?: string; curie?: string | null; onPick?: (n: string, c: string | null) => void }) {
  const [data, setData] = useState<Resp | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!name && !curie) return;
    let live = true;
    setData(null);
    setErr(null);
    const qs = curie ? `curie=${encodeURIComponent(curie)}` : `name=${encodeURIComponent(name || "")}`;
    fetch(`/api/entity/card?${qs}`)
      .then((r) => r.json())
      .then((j) => live && setData(j))
      .catch((e) => live && setErr(String(e)));
    return () => { live = false; };
  }, [name, curie]);

  if (err) return <div style={{ fontSize: 13, color: "var(--ink-2)" }}>Could not load — {err}</div>;
  if (!data) return <div style={{ fontSize: 13, color: "var(--ink-2)" }}>Loading…</div>;
  if (!data.found) {
    return (
      <div style={{ fontSize: 13, color: "var(--ink-2)" }}>
        Not in this graph — {data.reason}
      </div>
    );
  }
  return (
    <div>
      {data.ambiguous && (
        <div style={{ fontSize: 12, color: "var(--warn)", marginBottom: "var(--s2)" }}>
          {data._ambiguity_note}
        </div>
      )}
      {(data.cards || []).map((c) => <OneCard key={c.id} c={c} onPick={onPick} />)}
    </div>
  );
}
