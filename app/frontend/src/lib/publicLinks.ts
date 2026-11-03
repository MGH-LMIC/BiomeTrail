const PUBLIC_SOURCE_HOSTS = new Set([
  "pmc.ncbi.nlm.nih.gov", "pubmed.ncbi.nlm.nih.gov", "doi.org", "creativecommons.org", "www.nlm.nih.gov",
]);

/*
* Citation links remain HTTPS on the explicitly reviewed source/license hosts.
*/
export function safePublicUrl(raw: string): string | null {
  try {
    const url = new URL(raw);
    return url.protocol === "https:" && PUBLIC_SOURCE_HOSTS.has(url.hostname)
      && !url.username && !url.password && !url.port ? url.href : null;
  } catch { return null; }
}
