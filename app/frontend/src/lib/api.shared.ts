import type { RawLink } from "./api";

/*
* Pure renderer adaptation shared by audience-specific clients.
*/
export function dedupeLinks(links: RawLink[]): RawLink[] {
  const byKey = new Map<string, RawLink>();
  for (const l of links) {
    const src = typeof l.source === "string" ? l.source : (l.source as any)?.id;
    const dst = typeof l.target === "string" ? l.target : (l.target as any)?.id;
    const key = `${src}\u0000${l.edge_type}\u0000${dst}`;
    const prev = byKey.get(key);
    //  keep the row carrying the most corroboration; identical rows collapse to one
    if (!prev || (l.support ?? 0) > (prev.support ?? 0)) byKey.set(key, { ...l, source: src, target: dst });
  }
  return [...byKey.values()];
}
