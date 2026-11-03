import { afterEach, beforeEach, expect, it, vi } from "vitest";

beforeEach(() => { vi.resetModules(); vi.doMock("./audience", () => ({ IS_PUBLIC: true })); });
afterEach(() => { vi.unstubAllGlobals(); vi.doUnmock("./audience"); });

it("never reads or modifies protected browser keys or history in the public audience", async () => {
  const storage = { getItem: vi.fn(() => "PRIVATE_CANARY"), setItem: vi.fn(), removeItem: vi.fn() };
  vi.stubGlobal("localStorage", storage);
  const key = await import("./askKey");
  const history = await import("./askHistory");
  expect(key.load()).toBe("");
  expect(history.load()).toEqual([]);
  key.clear(); history.clear();
  expect(storage.getItem).not.toHaveBeenCalled();
  expect(storage.setItem).not.toHaveBeenCalled();
  expect(storage.removeItem).not.toHaveBeenCalled();
});

it("clears cached worked examples when the public boundary closes", async () => {
  const session = await import("./askSession");
  const { publicSession } = await import("./api.public");
  publicSession.start();
  session.patch({ nlQ: "an old public question", preset: "binders", receptor: "ffar2" });
  publicSession.stop();
  expect(session.get().nlQ).toBe("");
  expect(session.get().preset).toBeNull();
  expect(session.get().receptor).toBe("");
});
