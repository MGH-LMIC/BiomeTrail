import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { forgetByokKey, loadByokKey, looksLikeGeminiKey, maskKey, saveByokKey } from "./byokKey";

const KEY = "AQ.Ab8RN6TESTKEY0123456789abcdefghij";

function memoryStorage(): Storage {
  const map = new Map<string, string>();
  return { get length() { return map.size; }, clear: () => map.clear(), getItem: (k) => map.get(k) ?? null,
           key: (i) => [...map.keys()][i] ?? null, removeItem: (k) => { map.delete(k); }, setItem: (k, v) => { map.set(k, String(v)); } };
}

describe("BYOK key storage", () => {
  beforeEach(() => { vi.stubGlobal("sessionStorage", memoryStorage()); vi.stubGlobal("localStorage", memoryStorage()); });
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the key for this session only unless the visitor asks to remember it", () => {
    saveByokKey(KEY, false);
    expect(sessionStorage.length).toBe(1); expect(localStorage.length).toBe(0);
    expect(loadByokKey()).toEqual({ key: KEY, remembered: false });
    saveByokKey(KEY, true);
    expect(sessionStorage.length).toBe(0); expect(localStorage.length).toBe(1);
    expect(loadByokKey()).toEqual({ key: KEY, remembered: true });
    saveByokKey(KEY, false);                      //  unticking removes the persisted copy
    expect(localStorage.length).toBe(0);
    forgetByokKey();
    expect(loadByokKey()).toEqual({ key: "", remembered: false });
  });

  it("survives storage that throws and never shows the whole key", () => {
    vi.stubGlobal("localStorage", { getItem() { throw new Error("private"); }, setItem() { throw new Error("private"); }, removeItem() { throw new Error("private"); } });
    expect(() => saveByokKey(KEY, true)).not.toThrow();
    expect(loadByokKey().key).toBe("");
    expect(maskKey(KEY)).not.toContain(KEY.slice(4, -4));
    expect(looksLikeGeminiKey(KEY) && looksLikeGeminiKey("AIza" + "x".repeat(35)) && !looksLikeGeminiKey("has space")).toBe(true);
  });
});

describe("public custom question client", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("turns refusals into a local answer and sends the key only as a header", async () => {
    const { api, publicSession } = await import("./api.public");
    const seen: { url: string; headers: Record<string, string> }[] = [];
    const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    const queue = [reply(429, { error: "query_quota_exceeded" }), reply(200, { ok: true, answer: "Fine (PMID 1234567).", rows: [] })];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => { seen.push({ url, headers: init.headers as Record<string, string> }); return queue.shift()!; }));
    let lost = false;
    publicSession.start(); publicSession.subscribeUnavailable(() => { lost = true; });
    const refused = await api.askNl("Are these strains good?", 25, KEY);
    expect(refused.ok).toBe(false); expect(refused.reason).toContain("allowance");
    const answered = await api.askNl("Are these strains good?", 25, KEY);
    expect(answered.ok).toBe(true);
    expect(lost).toBe(false);                                   //  the public session survives a refusal
    expect(seen.every((call) => !call.url.includes(KEY) && call.headers["X-Gemini-Key"] === KEY)).toBe(true);
    expect((await api.askNl("Are these strains good?", 25, "short")).ok).toBe(false);   //  no request without a key
    expect(seen.length).toBe(2);
  });
});

describe("bounded-view edge opacity", async () => {
  const { densityBoost, boostedOpacity } = await import("./batchedScene");
  it("keeps the whole-graph alphas and lifts sparse views, capped", () => {
    expect(densityBoost(148_000)).toBe(1);
    expect(boostedOpacity(0.013, 162_000)).toBe(0.013);       //  full map unchanged
    expect(boostedOpacity(0.013, 1500)).toBeCloseTo(0.1, 1);   //  Entity Focus neighbourhood
    expect(boostedOpacity(0.42, 1500)).toBe(0.9);              //  capped
    expect(densityBoost(1)).toBe(8);
  });
  it("grows nodes only in bounded views", async () => {
    const { sparseNodeScale } = await import("./batchedScene");
    expect(sparseNodeScale(9000)).toBe(1);                      //  overview: unchanged
    expect(sparseNodeScale(5600)).toBe(1);
    expect(sparseNodeScale(1000)).toBeCloseTo(Math.sqrt(5.6), 5); //  below the cap: sqrt law
    expect(sparseNodeScale(69)).toBe(3.2);                       //  Entity Focus neighbourhood: capped
    expect(sparseNodeScale(1)).toBe(3.2);
  });
});
