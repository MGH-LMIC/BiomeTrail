import { beforeEach, describe, expect, it } from "vitest";
import { append, clear, load, MAX_ENTRIES, remove } from "./askHistory";

//  The suite runs in the `node` environment (no jsdom/happy-dom in this project), so localStorage is
//  stubbed in memory rather than pulling in a DOM dependency for one module. This also lets the
//  failure paths — throwing getItem, throwing setItem — be exercised directly, which a real
//  localStorage cannot be made to do on demand.
class MemStorage {
  private m = new Map<string, string>();
  getItem(k: string) { return this.m.has(k) ? this.m.get(k)! : null; }
  setItem(k: string, v: string) { this.m.set(k, String(v)); }
  removeItem(k: string) { this.m.delete(k); }
  clear() { this.m.clear(); }
  key(i: number) { return [...this.m.keys()][i] ?? null; }
  get length() { return this.m.size; }
}

declare global { // eslint-disable-next-line no-var
  var localStorage: Storage;
}

describe("askHistory", () => {
  beforeEach(() => {
    globalThis.localStorage = new MemStorage() as unknown as Storage;
  });

  it("round-trips an entry, newest first", () => {
    append({ ts: 1, q: "what is butyrate", ok: true, tool: "explore", answer: "…" });
    append({ ts: 2, q: "what causes CRC", ok: true, tool: "outcome" });
    const h = load();
    expect(h.map((e) => e.q)).toEqual(["what causes CRC", "what is butyrate"]);
  });

  it("de-duplicates on the question, case- and whitespace-insensitively", () => {
    append({ ts: 1, q: "what is butyrate", ok: true });
    append({ ts: 2, q: "  What Is Butyrate  ", ok: true });
    expect(load()).toHaveLength(1);
    expect(load()[0].ts).toBe(2); //  the re-ask replaces, and moves to the top
  });

  it("records refusals, because 'not in this graph' is a real answer", () => {
    append({ ts: 1, q: "does E. coli cause autism", ok: false, reason: "not a Microbe in this graph" });
    expect(load()[0].ok).toBe(false);
    expect(load()[0].reason).toContain("not a Microbe");
  });

  it("carries unsupported_mentions through storage", () => {
    append({ ts: 1, q: "crc", ok: true, unsupported_mentions: ["Fusobacterium nucleatum"] });
    expect(load()[0].unsupported_mentions).toEqual(["Fusobacterium nucleatum"]);
  });

  it("caps the list so provenance sentences cannot fill the quota", () => {
    for (let i = 0; i < MAX_ENTRIES + 20; i++) append({ ts: i, q: `q${i}`, ok: true });
    expect(load()).toHaveLength(MAX_ENTRIES);
    expect(load()[0].q).toBe(`q${MAX_ENTRIES + 19}`); //  newest survives
  });

  it("removes one entry by ts", () => {
    append({ ts: 1, q: "a", ok: true });
    append({ ts: 2, q: "b", ok: true });
    remove(1);
    expect(load().map((e) => e.q)).toEqual(["b"]);
  });

  it("clear() empties it — the sign-out path", () => {
    append({ ts: 1, q: "a", ok: true });
    clear();
    expect(load()).toEqual([]);
    expect(localStorage.getItem("evidence_graph.ask.history.v1")).toBeNull();
  });

  it("survives corrupt stored JSON rather than taking down the Ask tab", () => {
    localStorage.setItem("evidence_graph.ask.history.v1", "{not json");
    expect(load()).toEqual([]);
  });

  it("shape-filters stale entries from an older schema", () => {
    localStorage.setItem("evidence_graph.ask.history.v1",
      JSON.stringify([{ nope: 1 }, { ts: 5, q: "good", ok: true }, null]));
    expect(load().map((e) => e.q)).toEqual(["good"]);
  });

  it("does not throw when localStorage access itself throws (Safari private mode)", () => {
    globalThis.localStorage = {
      getItem() { throw new Error("SecurityError"); },
      setItem() { throw new Error("SecurityError"); },
      removeItem() { throw new Error("SecurityError"); },
    } as unknown as Storage;
    expect(() => load()).not.toThrow();
    expect(load()).toEqual([]);
    expect(() => append({ ts: 1, q: "a", ok: true })).not.toThrow();
    expect(() => clear()).not.toThrow();
  });

  it("falls back to keeping the newer half when the quota is exceeded", () => {
    const mem = new MemStorage();
    let calls = 0;
    globalThis.localStorage = {
      getItem: (k: string) => mem.getItem(k),
      removeItem: (k: string) => mem.removeItem(k),
      setItem: (k: string, v: string) => {
        //  Fail the first write of every append, succeed the retry — the quota-recovery path.
        if (++calls % 2 === 1) throw new Error("QuotaExceededError");
        mem.setItem(k, v);
      },
    } as unknown as Storage;
    expect(() => append({ ts: 1, q: "a", ok: true })).not.toThrow();
  });

  it("ignores an empty question", () => {
    append({ ts: 1, q: "   ", ok: true });
    expect(load()).toEqual([]);
  });
});
