/*
 * First-visit guide state. One flag in localStorage, read and written defensively: storage can be
 * absent or throw (private windows, blocked site data, previews), and the guide must still work —
 * it simply reappears on the next visit.

*/
export const GUIDE_KEY = "biometrail_guide_seen";

type Store = Pick<Storage, "getItem" | "setItem">;

function store(): Store | null {
  try { return typeof localStorage === "undefined" ? null : localStorage; } catch { return null; }
}

export function guideSeen(storage: Store | null = store()): boolean {
  try { return storage?.getItem(GUIDE_KEY) === "1"; } catch { return false; }
}

export function markGuideSeen(storage: Store | null = store()): void {
  try { storage?.setItem(GUIDE_KEY, "1"); } catch { /* the guide reappears next visit */ }
}

/*
* Share of source sentences quoted verbatim, from the release's own permission counts, or null
 *  when the counts are unavailable (protected bundle, or the catalog has not loaded).
*/
export function quotedShare(permissions: { permitted_quotes: number; citation_only: number } | null | undefined): number | null {
  if (!permissions) return null;
  const total = permissions.permitted_quotes + permissions.citation_only;
  return total > 0 ? permissions.permitted_quotes / total : null;
}
