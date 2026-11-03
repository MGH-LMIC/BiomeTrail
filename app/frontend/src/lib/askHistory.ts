/*
 * Ask-tab query history, persisted to localStorage.
 *  Why this is cleared on sign-out, and why that is not optional.
 * see this without oauth" — and an answer body contains **verbatim provenance sentences** from the
 * graph. Persisting those to localStorage puts gated content on the device in plaintext, readable
 * from devtools by anyone using that browser profile, signed in or not. That would quietly reopen
 * exactly the surface the sign-in gate closed. So `clear()` runs on sign-out, and history is
 * session-scoped in effect even though localStorage is the medium.
 * It is localStorage rather than a server table on purpose: the backend has NO user table by
 * design, and adding one to store chat history would be a much larger decision than the feature
 * warrants. The cost is honest and stated — history is per-browser, and does not follow the user.
 * Every read is defensive. localStorage throws in Safari private mode, can hold corrupt JSON from
 * an older shape, and can be full. None of those may take down the Ask tab, which works fine
 * without history; a persistence layer that can break the feature it decorates is a bad trade.

*/

import { IS_PUBLIC } from "./audience";

export type AskHistoryEntry = {
  /*
* epoch ms — also the entry's identity, so no id generator is needed
*/
  ts: number;
  q: string;
  ok: boolean;
  /*
* the routed tool, when routing succeeded
*/
  tool?: string;
  /*
* prose answer, or the refusal reason when ok === false
*/
  answer?: string;
  reason?: string;
  /*
   * Entity-shaped tokens the backend flagged as absent from the evidence rows. Carried into
   * history deliberately: if an answer went beyond its evidence, that fact must survive alongside
   * the answer rather than being dropped on the way to storage.

*/
  unsupported_mentions?: string[];
  /*
   * Clauses whose cited PMID's own sentence does not contain the entity named beside it — the
   * MIS-ATTACHED-CITATION failure. Distinct from `unsupported_mentions`: an entity can be present
   * somewhere in the evidence (so that guard stays silent) while the specific citation is wrong.

*/
  miscited_claims?: { claim: string; cited_pmids: string[]; entity_absent_from_cited_sentence: string }[];
};

const KEY = "evidence_graph.ask.history.v1";
/*
* Bounded so a long session cannot fill the 5 MB origin quota with provenance sentences.
*/
export const MAX_ENTRIES = 50;

function storage(): Storage | null {
  if (IS_PUBLIC) return null;
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null; //  Safari private mode throws on access, not on use
  }
}

export function load(): AskHistoryEntry[] {
  const s = storage();
  if (!s) return [];
  try {
    const raw = s.getItem(KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    //  Shape-filter rather than trust: a stale v0 entry must be dropped, not rendered as undefined.
    return parsed.filter(
      (e): e is AskHistoryEntry =>
        e && typeof e === "object" && typeof e.ts === "number" && typeof e.q === "string",
    );
  } catch {
    return [];
  }
}

function write(entries: AskHistoryEntry[]): AskHistoryEntry[] {
  const s = storage();
  if (!s) return entries;
  try {
    s.setItem(KEY, JSON.stringify(entries));
  } catch {
    //  Quota exceeded. Halve and retry once — losing the oldest half beats losing the feature.
    try {
      const half = entries.slice(0, Math.floor(entries.length / 2));
      s.setItem(KEY, JSON.stringify(half));
      return half;
    } catch {
      /* give up silently: history is a convenience, never a correctness surface */
    }
  }
  return entries;
}

/*
* Newest first. De-duplicates on the question text so re-asking does not spam the list.
*/
export function append(entry: AskHistoryEntry): AskHistoryEntry[] {
  const q = entry.q.trim();
  if (!q) return load();
  const kept = load().filter((e) => e.q.trim().toLowerCase() !== q.toLowerCase());
  return write([{ ...entry, q }, ...kept].slice(0, MAX_ENTRIES));
}

export function remove(ts: number): AskHistoryEntry[] {
  return write(load().filter((e) => e.ts !== ts));
}

/*
* Called on sign-out. See the header note — this is a security requirement, not housekeeping.
*/
export function clear(): AskHistoryEntry[] {
  const s = storage();
  try {
    s?.removeItem(KEY);
  } catch {
    /* nothing to do; the next load() shape-filters anyway */
  }
  return [];
}
