/*
 * Ask-panel session state — the answer, the question, and the preset selection, held OUTSIDE the
 * component that renders them.
 *  Why this module exists. `QueryPanel` is conditionally mounted (`panel === "ask" && <QueryPanel/>`),
 * so every piece of it lived in component-local `useState` and React destroyed all of it on unmount.
 * Two ordinary actions unmount it:
 *   · "Focus in 3D" — closes the panel BY DESIGN, so the lit graph is not hidden behind it
 *   · the Close button
 * In both cases reopening Ask showed the empty state and the user had to re-ask. That is not a lost
 * scroll position: a plain-language answer is a PAID model call measured at 29,906 tokens and
 * app had already computed and thrown away.
 *  It also fixes the third path, which local state could not reach at all: closing the panel
 * WHILE a question is in flight. `runNl` writes its result HERE rather than into component state,
 * so a request that outlives its component still lands somewhere, and `nlBusy` is cleared by the
 * same `finally` whether or not anything is mounted to see it. A subscriber-based store is what
 * makes that possible — the panel re-reads on every write, so an answer that arrives while the
 * panel is shut is on screen the moment it is reopened.
 *  In memory, not localStorage, and that is a security choice. An answer body carries VERBATIM
 * singleton is session-scoped by construction — it dies with the tab and is never written to disk,
 * so it adds no new plaintext surface beyond the one `lib/askHistory.ts` already declares and
 * defends. What it does NOT get for free is sign-out: a live tab keeps this object across a
 * sign-out, so `clear()` is called from `AuthButton.signOut` beside `clearAskHistory()`, for
 * exactly the same reason and at exactly the same moment.

*/

import type {
  AskOptions, BindersPayload, ConflictOutcomesPayload, ConflictsPayload, EnzymePayload,
  NlAnswer, PathPayload, ProducesPayload,
} from "./api";

/*
 * The preset ids. Declared HERE rather than imported from `QueryPanel` so the dependency runs one
 * way only — the panel is a view over this store, and a store that imported its viewer back would
 * be a cycle waiting to become a runtime one the first time a value (not a type) crossed it.

*/
export type Preset = "binders" | "path" | "conflicts" | "produces" | "enzyme" | "hotspots";

export type AskSession = {
  tab: "ask" | "presets";

  //  ── plain-language ask ──────────────────────────────────────────────────────────────────────
  nlQ: string;
  nl: NlAnswer | null;
  nlErr: string;
  /*
* In flight. Owned by `runNl`'s try/finally, which writes here and therefore self-clears even
   *  when the panel that started the request is long gone.
*/
  nlBusy: boolean;

  //  ── worked examples ─────────────────────────────────────────────────────────────────────────
  /*
* `null` = the user has not chosen one, so the panel falls back to `PRESETS[0]`. Storing null
   *  rather than a default keeps the default in ONE place — beside the list that defines it.
*/
  preset: Preset | null;
  receptor: string;
  pairIdx: number;
  outcome: string;
  microbe: string;
  enzMicrobe: string;

  /*
* Server-derived subject lists. Cached so reopening the panel does not blank every dropdown
   *  for a round trip; still re-fetched on mount, so a stale cache self-heals.
*/
  opts: AskOptions | null;
  binders: BindersPayload | null;
  path: PathPayload | null;
  conf: ConflictsPayload | null;
  prod: ProducesPayload | null;
  hot: ConflictOutcomesPayload | null;
  enz: EnzymePayload | null;
};

const EMPTY: AskSession = {
  tab: "ask",
  nlQ: "", nl: null, nlErr: "", nlBusy: false,
  //  No hard-coded subject: every default comes from the served menu (a hard-coded "lactobacillus"
  //  broke the public site once the menu was curated without it, 2026-10-12).
  preset: null, receptor: "", pairIdx: 0, outcome: "", microbe: "", enzMicrobe: "",
  opts: null, binders: null, path: null, conf: null, prod: null, hot: null, enz: null,
};

let snapshot: AskSession = EMPTY;
const listeners = new Set<() => void>();

/*
 *  Returns the same object until something changes. `useSyncExternalStore` compares snapshots by
 * IDENTITY and re-renders whenever it sees a new one — returning a fresh object here would make it
 * re-render forever. `patch` is the only thing that mints a new snapshot.

*/
export function get(): AskSession {
  return snapshot;
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

/*
* Merge a partial update and notify. No-ops when nothing actually differs, so a component that
 *  writes back what it just read cannot start a render loop.
*/
export function patch(next: Partial<AskSession>): AskSession {
  let changed = false;
  for (const k of Object.keys(next) as (keyof AskSession)[]) {
    if (next[k] !== undefined && snapshot[k] !== next[k]) { changed = true; break; }
  }
  if (!changed) return snapshot;
  snapshot = { ...snapshot, ...next };
  for (const fn of [...listeners]) fn();
  return snapshot;
}

/*
 * Called on sign-out. See the header — this is the security requirement, not housekeeping: the
 * `nl` answer body holds verbatim sentences from a gated graph and must not survive the session
 * that was allowed to read them.

*/
export function clear(): AskSession {
  snapshot = EMPTY;
  for (const fn of [...listeners]) fn();
  return snapshot;
}
