/*
 * CURIE → identifiers.org, with the ONLY two rewrites the resolver actually needs.
 * Measured 2026-08-07 against `https://resolver.api.identifiers.org`, one CURIE per prefix observed
 * on the served graph (all 8,594 nodes carry a `grounding`; `id` is a bare display name):
 *   NCBITaxon:1265        HTTP 400  ✗   →  taxonomy:1265   200 ✓    3,092 nodes (36.0%)
 *   UniProtkb:o14843      HTTP 400  ✗   →  uniprot:O14843  200 ✓      853 nodes ( 9.9%)
 *   CHEBI:30089                     200 ✓                              107
 *   GO:0042310                      200 ✓                            1,774
 *   MONDO:0005148                   200 ✓                            1,541
 *   HP:0001250                      200 ✓                              765
 *   DOID:9452                       200 ✓                              217
 *   Reactome:R-HSA-109582           200 ✓                              137
 *   WikiPathways:WP100              200 ✓                              107
 *   UniProt:P05231                  200 ✓                                1  (mirror inconsistency)
 *  A naive `'https://identifiers.org/' + curie` 404s on 3,945 of 8,594 nodes — 45.9%.
 *  This is a measured map, not a predicate, and that distinction is load-bearing. A rule of the
 * shape "lowercase the prefix" or "strip the KB suffix" would also rewrite the eight prefixes that
 * already resolve, and would break `UniProt:` — which is wrong-looking and resolves anyway. The
 * project has three recorded cases of a one-line deterministic rule failing exactly where the
 * corpus violates its convention; an enumerated map cannot fail that way.
 * BOUND, stated rather than rounded away: this guarantees the PREFIX resolves. It cannot guarantee
 * a given accession exists in the target registry. An id that does not fails open on
 * identifiers.org's own error page, in a new tab — visible, external, non-destructive.

*/
const PREFIX_REWRITE: Record<string, string> = {
  NCBITaxon: "taxonomy",
  UniProtKB: "uniprot",
  //  Added 2026-08-07 with the Enzyme-lane restore. Measured the same way:
  //    EC:3.5.1.98  → 400 ✗      ec-code:3.5.1.98 → 200 ✓ (enzyme-database.org)

  //   This is the map's failure mode, and it showed up exactly as predicted. The original ten
  //  prefixes were measured while the Enzyme lane was ABSENT from the graph, so `EC:` was not in
  //  the population and could not be tested. Restoring 1,876 Enzyme nodes introduced a prefix the
  //  map had never seen — and every one of those node clicks would have 404'd. An enumerated map
  //  is only complete over the population it was measured on; when the population grows, re-measure.
  EC: "ec-code",
};

/*
* Rewrites the leading prefix only. The accession is never touched.
*/
export function normaliseCurie(curie: string): string {
  const i = curie.indexOf(":");
  if (i <= 0) return curie;
  const mapped = PREFIX_REWRITE[curie.slice(0, i)];
  return mapped ? `${mapped}:${curie.slice(i + 1)}` : curie;
}

/*
 * `null` when there is nothing groundable.
 * The grounding contract is EXACT-MATCH-OR-NULL: a surface with no mirror entry mints no node, and
 * by the same rule it mints no link. Never guess an id.

*/
export function identifiersUrl(curie: string | null | undefined): string | null {
  const c = (curie ?? "").trim();
  if (c.indexOf(":") <= 0) return null;
  return `https://identifiers.org/${normaliseCurie(c)}`;
}

/*
 * Opens the resolver in a new tab. Returns `false` when the node carries no identifier, so the
 * caller can SAY so rather than silently doing nothing on a click.
 * `noopener,noreferrer` is required, not stylistic — without it the opened tab receives a
 * `window.opener` handle back into this application.

*/
export function openCurie(curie: string | null | undefined): boolean {
  const url = identifiersUrl(curie);
  if (!url) return false;
  window.open(url, "_blank", "noopener,noreferrer");
  return true;
}
