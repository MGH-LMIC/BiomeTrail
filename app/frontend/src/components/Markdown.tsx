/*
 * Renders the answer subset the writer actually emits — and linkifies PMIDs.
 *  WHY NOT `react-markdown`. Two reasons, and the second is the load-bearing one.
 *   1. `package.json` carries FOUR runtime deps (react, react-dom, react-force-graph-3d, three).
 *      A markdown parser plus its remark/unified tree is a large addition for one panel.
 *   2. **A general markdown renderer does not solve the actual problem.** The thing that makes
 *      this answer readable is not bold and bullets — it is that `(PMID 40340623)` becomes a
 *      CLICKABLE link to the source. No markdown parser does that; it needs a domain plugin either
 *      way. Given that, a small renderer that handles both is less code than a parser plus plugin.
 *  Scope, stated so nobody mistakes this for a markdown implementation. It handles exactly what
 * `_WRITER_SYSTEM` produces: `**bold**`, `*italic*` (the writer italicises binomials), `*   ` list
 * items with 4-space nesting, blank-line paragraphs, and PMID citation groups. It does NOT handle
 * tables, code fences, links, blockquotes or headings — the writer emits none of them, and adding
 * them speculatively would be building for a format we do not produce.
 *  NO `dangerouslySetInnerHTML` ANYWHERE. Every node is constructed as a React element from
 * parsed spans, so answer text cannot inject markup. That matters more here than in an ordinary
 * app: the strings being rendered are verbatim corpus sentences from third-party papers, not our
 * own prose.

*/
import React from "react";

/*
* `(PMID 123, 456)` — the exact shape `resolve_citations` emits after substituting refs — or one of
 *  the dataset-record tokens it emits for reference anchors: `[FooDB: FDB031031]`, `[DrugCentral: 5155]`.
*/
const CITE = /\((PMIDs?)([0-9,\s]+)\)|\[(FooDB|DrugCentral):\s*([A-Za-z0-9]{1,16})\]/g;   //  one whitespace quantifier per run (linear)
const BOLD = /\*\*([^*]+)\*\*/g;

function pubmed(pmid: string): string {
  return `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`;
}

function record(source: string, id: string): string {
  return source === "FooDB" ? `https://foodb.ca/compounds/${encodeURIComponent(id)}`
    : `https://drugcentral.org/drugcard/${encodeURIComponent(id)}`;
}

/*
* Inline spans: bold, italic, and citation groups. Returns React children.
*/
/*
* Record ids this answer was actually given ("FooDB:FDB031031"). A record token the answer was not
 *  given (or any record token when none were given, e.g. on the protected page) is shown unlinked and
 *  marked, never as a live link to a real-looking record.
*/
type Known = ReadonlySet<string> | undefined;

function inline(text: string, keyBase: string, known?: Known): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  CITE.lastIndex = 0;
  while ((m = CITE.exec(text)) !== null) {
    if (m.index > last) out.push(...emphasis(text.slice(last, m.index), `${keyBase}t${last}`));
    if (m[3] && !known?.has(`${m[3]}:${m[4]}`)) {
      out.push(<span key={`${keyBase}u${m.index}`} className="cite" title="not a record this answer was given">
        {`[${m[3]}: ${m[4]} — unverified]`}</span>);
      last = m.index + m[0].length;
      continue;
    }
    if (m[3]) {
      //  A dataset record, not a sentence receipt: its own link, labelled with its source.
      out.push(
        <span key={`${keyBase}r${m.index}`} className="cite">
          {"["}
          <a href={record(m[3], m[4])} target="_blank" rel="noopener noreferrer" title={`${m[3]} record ${m[4]}`}>
            {`${m[3]}: ${m[4]}`}
          </a>
          {"]"}
        </span>,
      );
      last = m.index + m[0].length;
      continue;
    }
    const pmids = m[2].split(/[,\s]+/).filter(Boolean);
    out.push(
      <span key={`${keyBase}c${m.index}`} className="cite">
        {"("}
        {pmids.map((p, i) => (
          <React.Fragment key={p + i}>
            {i > 0 && ", "}
            <a href={pubmed(p)} target="_blank" rel="noopener noreferrer" title={`PubMed ${p}`}>
              {p}
            </a>
          </React.Fragment>
        ))}
        {")"}
      </span>,
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(...emphasis(text.slice(last), `${keyBase}t${last}`));
  return out;
}

/*
* `**bold**` then `*italic*`. Bold first — otherwise `**x**` is read as two empty italics.
*/
function emphasis(text: string, keyBase: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  BOLD.lastIndex = 0;
  while ((m = BOLD.exec(text)) !== null) {
    if (m.index > last) out.push(...italics(text.slice(last, m.index), `${keyBase}b${last}`));
    out.push(<strong key={`${keyBase}B${m.index}`}>{m[1]}</strong>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(...italics(text.slice(last), `${keyBase}b${last}`));
  return out;
}

function italics(text: string, keyBase: string): React.ReactNode[] {
  const parts = text.split(/\*([^*]+)\*/g);
  return parts.map((p, i) =>
    i % 2 === 1 ? <em key={`${keyBase}i${i}`}>{p}</em> : <React.Fragment key={`${keyBase}f${i}`}>{p}</React.Fragment>,
  );
}

type Block =
  | { kind: "p"; text: string }
  | { kind: "li"; text: string; depth: number };

/*
* Line-oriented block parse. A list item is `*` / `-` followed by whitespace.
*/
function blocks(src: string): Block[] {
  const out: Block[] = [];
  //   A blank line is a paragraph break and must not be skipped silently. The first version did
  //  `if (!raw.trim()) continue`, which discarded the break BEFORE the continuation test below —
  //  so `"para\n\n**Head**"` merged the heading into the paragraph and rendered one <p> instead of
  //  two. Caught by the test, not by reading: the bug is in the interaction between two rules that
  //  are each correct alone.
  let broke = true;
  for (const raw of (src || "").split("\n")) {
    if (!raw.trim()) { broke = true; continue; }
    const li = raw.match(/^(\s*)[*-]\s+(.*)$/);
    if (li) {
      out.push({ kind: "li", text: li[2], depth: Math.min(2, Math.floor(li[1].length / 4)) });
    } else if (!broke && out.length && out[out.length - 1].kind === "p" && !/^\s/.test(raw)) {
      //  A wrapped continuation line joins the paragraph above rather than starting a new one.
      (out[out.length - 1] as { text: string }).text += " " + raw.trim();
    } else {
      out.push({ kind: "p", text: raw.trim() });
    }
    broke = false;
  }
  return out;
}

export function Markdown({ text, knownRecords }: { text: string; knownRecords?: ReadonlySet<string> }) {
  const bs = blocks(text);
  const nodes: React.ReactNode[] = [];
  let buf: Block[] = [];

  const flushList = () => {
    if (!buf.length) return;
    const items = buf;
    buf = [];
    nodes.push(
      <ul key={`ul${nodes.length}`} className="md-list">
        {items.map((b, i) => (
          <li key={i} style={{ marginLeft: (b as { depth: number }).depth * 16 }}>
            {inline(b.text, `l${nodes.length}-${i}`, knownRecords)}
          </li>
        ))}
      </ul>,
    );
  };

  bs.forEach((b, i) => {
    if (b.kind === "li") {
      buf.push(b);
    } else {
      flushList();
      nodes.push(
        <p key={`p${i}`} className="md-p">
          {inline(b.text, `p${i}`, knownRecords)}
        </p>,
      );
    }
  });
  flushList();

  return <div className="md">{nodes}</div>;
}
