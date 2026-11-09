/** Build-time presentation capability. Ingress must enforce its own Ask rejection. */
export function publicAskEnabled(env: Record<string, string | undefined>): boolean {
  const value = env.BIOMETRAIL_PUBLIC_ASK_ENABLED;
  if (value === undefined || value === "true") return true;
  if (value === "false") return false;
  throw new Error("BIOMETRAIL_PUBLIC_ASK_ENABLED must be true or false.");
}

declare const __PUBLIC_ASK_ENABLED__: boolean;
// Protected builds and existing public builds retain Ask unless explicitly configured otherwise.
export const ASK_ENABLED = typeof __PUBLIC_ASK_ENABLED__ === "undefined" ? true : __PUBLIC_ASK_ENABLED__;

export type Panel = null | "ask" | "dashboard" | "about";

/** Read both historical Ask links and current panel links without opening disabled features. */
export function readPanel(params: URLSearchParams, askEnabled = ASK_ENABLED): Panel {
  const value = params.get("panel");
  const panel = value === "ask" || value === "dashboard" || value === "about"
    ? value : params.get("ask") === "1" ? "ask" : null;
  return panel === "ask" && !askEnabled ? null : panel;
}
