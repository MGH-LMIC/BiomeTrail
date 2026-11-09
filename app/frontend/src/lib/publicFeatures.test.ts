import { afterEach, describe, expect, it, vi } from "vitest";
import { publicAskEnabled, readPanel } from "./publicFeatures";

afterEach(() => { vi.unstubAllGlobals(); vi.resetModules(); });

describe("opt-in public Ask exclusion", () => {
  it("keeps Ask enabled unless explicitly disabled", () => {
    expect(publicAskEnabled({})).toBe(true);
    expect(publicAskEnabled({ BIOMETRAIL_PUBLIC_ASK_ENABLED: "true" })).toBe(true);
    expect(publicAskEnabled({ BIOMETRAIL_PUBLIC_ASK_ENABLED: "false" })).toBe(false);
  });
  it.each(["", "0", "1", "False", " true "])("rejects ambiguous configuration %j", (value) => {
    expect(() => publicAskEnabled({ BIOMETRAIL_PUBLIC_ASK_ENABLED: value })).toThrow();
  });
  it.each(["?panel=ask", "?ask=1", "?panel=invalid&ask=1"])("ignores disabled Ask deep link %s", (query) => {
    expect(readPanel(new URLSearchParams(query), false)).toBeNull();
    expect(readPanel(new URLSearchParams(query), true)).toBe("ask");
  });
  it("keeps unrelated panels and leaves URL parameters unchanged", () => {
    const query = new URLSearchParams("panel=about&ask=1&focus=acetate&layout=atlas");
    expect(readPanel(query, false)).toBe("about");
    expect(query.toString()).toBe("panel=about&ask=1&focus=acetate&layout=atlas");
    expect(readPanel(new URLSearchParams("panel=dashboard"), false)).toBe("dashboard");
    expect(readPanel(new URLSearchParams("panel=invalid"), false)).toBeNull();
  });
  it("uses the public build capability when reading a deep link", async () => {
    vi.stubGlobal("__PUBLIC_ASK_ENABLED__", false);
    vi.resetModules();
    const feature = await import("./publicFeatures");
    expect(feature.ASK_ENABLED).toBe(false);
    expect(feature.readPanel(new URLSearchParams("panel=ask"))).toBeNull();
  });
});
