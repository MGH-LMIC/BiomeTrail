/*
 * The public visitor's own Gemini key for custom questions.
 * Default: sessionStorage, so the key is gone when the tab or window closes. Only an explicit
 * "Remember key on this device" moves it to localStorage, and unticking it removes the persisted
 * copy. The key is sent nowhere except this site's `/api/ask/nl`, as the `X-Gemini-Key` header,
 * and is never rendered back in full. Every storage access is wrapped: Safari private mode throws
 * on access, and a storage failure must not break asking (the key then lives for this page only).

*/
const KEY = "biometrail.byok.gemini_key.v1";

function store(kind: "session" | "local"): Storage | null {
  try {
    return kind === "session" ? sessionStorage : localStorage;
  } catch {
    return null;
  }
}

export function looksLikeGeminiKey(value: string): boolean {
  return /^[A-Za-z0-9_.-]{20,200}$/.test(value.trim());
}

export function loadByokKey(): { key: string; remembered: boolean } {
  try {
    const remembered = store("local")?.getItem(KEY)?.trim() || "";
    if (remembered) return { key: remembered, remembered: true };
    return { key: store("session")?.getItem(KEY)?.trim() || "", remembered: false };
  } catch {
    return { key: "", remembered: false };
  }
}

export function saveByokKey(value: string, remember: boolean): void {
  const key = value.trim();
  try {
    if (remember) { store("local")?.setItem(KEY, key); store("session")?.removeItem(KEY); }
    else { store("session")?.setItem(KEY, key); store("local")?.removeItem(KEY); }
  } catch {
    /* storage unavailable: the caller still holds the key in memory for this page */
  }
}

export function forgetByokKey(): void {
  try { store("local")?.removeItem(KEY); } catch { /* ignore */ }
  try { store("session")?.removeItem(KEY); } catch { /* ignore */ }
}

export function maskKey(key: string): string {
  return key.length > 8 ? `${key.slice(0, 4)}…${key.slice(-4)}` : "••••";
}
