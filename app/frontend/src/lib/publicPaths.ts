/** Explicit same-origin build settings; never expose general environment variables. */
function canonicalPath(value: string): string {
  if (!/^\/(?:[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*\/?)?$/.test(value)) {
    throw new Error("Public paths must be absolute same-origin paths with plain path segments.");
  }
  return value === "/" ? value : value.replace(/\/$/, "");
}

export function publicBuildPaths(env: Record<string, string | undefined>): { base: string; apiPrefix: string } {
  const base = canonicalPath(env.BIOMETRAIL_PUBLIC_BASE_PATH ?? "/");
  const apiPrefix = canonicalPath(env.BIOMETRAIL_PUBLIC_API_PREFIX ?? "/api");
  if (apiPrefix === "/") throw new Error("The public API prefix must name a path segment.");
  const assets = base === "/" ? "/assets" : `${base}/assets`;
  if ((base !== "/" && (base === apiPrefix || base.startsWith(`${apiPrefix}/`))) || apiPrefix === assets) {
    throw new Error("The public API prefix must not consume the frontend mount or assets.");
  }
  return { base: base === "/" ? base : `${base}/`, apiPrefix };
}

declare const __PUBLIC_API_PREFIX__: string;

/** Map only transport URLs; validation, byte caps and release binding use logical routes. */
export function publicApiUrl(path: string, prefix = typeof __PUBLIC_API_PREFIX__ === "undefined" ? "/api" : __PUBLIC_API_PREFIX__): string {
  if (path === "/healthz") return prefix === "/api" ? path : `${prefix}/healthz`;
  if (!path.startsWith("/api/")) throw new Error("Not a public API route.");
  return `${prefix}${path.slice(4)}`;
}
