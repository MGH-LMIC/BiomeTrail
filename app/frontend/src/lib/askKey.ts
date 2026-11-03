/*
 * The visitor's OWN Google AI Studio key, held in this browser.
 *  Why BYOK at all. Free-text asking is the one paid thing this app does (~$0.008/answer,
 * measured). Everything else — the graph, the six worked examples, every evidence drill-down and
 * every cited sentence — is Cypher against Neo4j and costs nothing. So a deployment can carry no
 * model key at all and still be a complete, honest product; only the Ask box needs one. That
 * asymmetry is what makes asking visitors for a key reasonable rather than a paywall.
 *  localStorage, and the trade is stated rather than assumed. sessionStorage would be strictly
 * safer — nothing survives the tab — but this is a tool people leave open and return to, and
 * re-pasting a key on every new tab is exactly the friction that makes a feature go unused. The
 * exposure it accepts is a devtools read on a SHARED browser profile, which is the same class the
 * ask history already accepts (`lib/askHistory.ts`), and the mitigation is the same: it is cleared
 * on sign-out and can be forgotten on demand.
 * Two things narrow that exposure further, and neither is luck. The key is the visitor's OWN
 * credential against their own ai studio quota — losing it costs them their quota, not our data.
 * And the app's CSP is `script-src 'self'` with ZERO external origins (tightened when Cloudflare
 * Access became the identity provider), so there is no third-party script in the page that could
 * read it.
 *  It is never sent anywhere except this app's own `/api/ask/nl`, and it travels as the
 * `X-Gemini-Key` HEADER — never a query parameter. `/api/ask/nl` is a GET and uvicorn logs the full
 * request line, so a key in the URL would be written into the server log, Cloudflare's request logs
 * and the visitor's own history. See the route's docstring; that constraint is load-bearing.
 * Every read is defensive, for the reason `askHistory` records: localStorage throws outright in
 * Safari private mode. A storage layer must never be able to break the feature it decorates.

*/

import { IS_PUBLIC } from "./audience";

const KEY = "evidence_graph.ask.gemini_key.v1";

function storage(): Storage | null {
  if (IS_PUBLIC) return null;
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null; //  Safari private mode throws on ACCESS, not on use
  }
}

export function load(): string {
  try {
    return storage()?.getItem(KEY)?.trim() || "";
  } catch {
    return "";
  }
}

export function save(key: string): string {
  const k = key.trim();
  if (!k) return clear();
  try {
    storage()?.setItem(KEY, k);
  } catch {
    /* quota or private mode — the key still works for THIS session, it just will not persist */
  }
  return k;
}

/*
* Called on sign-out and by the explicit "forget" control. See the header note.
*/
export function clear(): string {
  try {
    storage()?.removeItem(KEY);
  } catch {
    /* nothing to do */
  }
  return "";
}

/*
 * Show enough to recognise which key is stored, never enough to reconstruct it. A stored secret
 * the user cannot identify is one they will not know to rotate.

*/
export function masked(key: string): string {
  const k = (key || "").trim();
  if (!k) return "";
  return k.length <= 10 ? "•".repeat(k.length) : `${k.slice(0, 4)}…${k.slice(-4)}`;
}

/*
 * A cheap shape check so an obvious paste error is caught in the browser instead of costing a round
 * trip and coming back as a provider error.
 *  DELIBERATELY PERMISSIVE. Google has shipped at least two AI Studio key formats — the older
 * 39-char `AIza…` and the newer `AQ.…` (this repo hit exactly that difference: a 39-char `AIza` key
 * that Gemini rejected while a 53-char `AQ.` key worked). Rejecting anything that does not match
 * today's format would break the moment they ship a third, so this only refuses input that could
 * not be a key at all.

*/
export function looksLikeKey(key: string): boolean {
  const k = (key || "").trim();
  return k.length >= 20 && !/\s/.test(k);
}
