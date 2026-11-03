import { beforeEach, describe, expect, it, vi } from "vitest";
import { clear, get, patch, subscribe } from "./askSession";
import type { NlAnswer } from "./api";

/*
 * These are not shape tests. Each one pins a property the Ask panel's correctness now RESTS on —
 * the store exists because component-local state could not provide them.

*/

const ANSWER = { ok: true, tool: "conflicts", answer: "butyrate …" } as unknown as NlAnswer;

describe("askSession", () => {
  beforeEach(() => { clear(); });

  it("survives the absence of any subscriber — the closed-panel-mid-question case", () => {
    //  No component is mounted. This is exactly what `runNl`'s `.then` does when the user closed
    //  the panel two seconds into a 13-second question: with local state that answer was lost, and
    //  the user paid for it again.
    patch({ nlBusy: true, nlQ: "what is related to dementia" });
    patch({ nl: ANSWER, nlBusy: false });

    expect(get().nl).toBe(ANSWER);
    expect(get().nlBusy).toBe(false);
    expect(get().nlQ).toBe("what is related to dementia");
  });

  it("returns a stable snapshot identity until something changes", () => {
    //   `useSyncExternalStore` compares by identity and re-renders on every new object. A getter
    //  that minted a fresh snapshot would render the panel forever, so this is a hard requirement,
    //  not a micro-optimisation.
    const a = get();
    expect(get()).toBe(a);
    patch({ tab: "presets" });
    expect(get()).not.toBe(a);
    expect(get()).toBe(get());
  });

  it("does not notify when a patch changes nothing", () => {
    patch({ receptor: "toll-like receptor 4" });
    const seen = vi.fn();
    subscribe(seen);
    patch({ receptor: "toll-like receptor 4" });
    expect(seen).not.toHaveBeenCalled();
    patch({ receptor: "GPR43" });
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("notifies subscribers and stops after unsubscribe", () => {
    const seen = vi.fn();
    const off = subscribe(seen);
    patch({ tab: "presets" });
    expect(seen).toHaveBeenCalledTimes(1);
    off();
    patch({ tab: "ask" });
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("keeps a selection that a later partial patch does not name", () => {
    //  The panel writes one field per interaction. If a patch dropped the fields it omits, choosing
    //  a preset would wipe the answer beside it.
    patch({ preset: "conflicts", outcome: "colorectal cancer" });
    patch({ nl: ANSWER });
    expect(get().preset).toBe("conflicts");
    expect(get().outcome).toBe("colorectal cancer");
    expect(get().nl).toBe(ANSWER);
  });

  it("leaves `preset` null until chosen, so the default lives beside PRESETS", () => {
    expect(get().preset).toBeNull();
  });

  it("clear() drops the answer body and notifies — the sign-out requirement", () => {
    //  An answer holds verbatim provenance sentences from an OAuth-gated graph. AuthButton.signOut
    //  calls this beside clearAskHistory(); if it ever stopped emptying `nl`, gated text would
    //  outlive the session allowed to read it.
    patch({ nl: ANSWER, nlQ: "what is related to dementia", outcome: "crohn disease" });
    const seen = vi.fn();
    subscribe(seen);
    clear();
    expect(seen).toHaveBeenCalledTimes(1);
    expect(get().nl).toBeNull();
    expect(get().nlQ).toBe("");
    expect(get().outcome).toBe("");
  });
});

describe("default subjects", () => {
  it("hard-codes no example subject; every default comes from the served menu", async () => {
    const session = await import("./askSession");
    const fresh = session.clear();
    expect([fresh.receptor, fresh.outcome, fresh.microbe, fresh.enzMicrobe]).toEqual(["", "", "", ""]);
  });
});
