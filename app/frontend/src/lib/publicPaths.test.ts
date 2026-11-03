import { describe, expect, it } from "vitest";
import { publicBuildPaths, publicApiUrl } from "./publicPaths";

describe("public mount configuration", () => {
  it("preserves the root defaults", () => {
    expect(publicBuildPaths({})).toEqual({ base: "/", apiPrefix: "/api" });
    expect(publicApiUrl("/healthz", "/api")).toBe("/healthz");
    expect(publicApiUrl("/api/search?query=a%26b", "/api")).toBe("/api/search?query=a%26b");
  });
  it("maps API and health independently of the frontend mount", () => {
    expect(publicBuildPaths({ BIOMETRAIL_PUBLIC_BASE_PATH: "/biometrail", BIOMETRAIL_PUBLIC_API_PREFIX: "/biometrail/api/" }))
      .toEqual({ base: "/biometrail/", apiPrefix: "/biometrail/api" });
    expect(publicApiUrl("/api/graph/full?release=abc", "/biometrail/api")).toBe("/biometrail/api/graph/full?release=abc");
    expect(publicApiUrl("/healthz", "/biometrail/api")).toBe("/biometrail/api/healthz");
  });
  it.each(["https://example.org/api", "//example.org/api", "relative", "/a/../api", "/a%2fapi", "/a\\api", "/api?key=x", "/api#x", "/api//v1", "/ api", ""])
    ("rejects noncanonical or cross-origin configuration %s", (path) => {
      expect(() => publicBuildPaths({ BIOMETRAIL_PUBLIC_BASE_PATH: path })).toThrow();
      expect(() => publicBuildPaths({ BIOMETRAIL_PUBLIC_API_PREFIX: path })).toThrow();
    });
  it("does not admit an empty API prefix or arbitrary fetch destination", () => {
    expect(() => publicBuildPaths({ BIOMETRAIL_PUBLIC_API_PREFIX: "/" })).toThrow();
    expect(() => publicApiUrl("https://example.org/api/search", "/api")).toThrow();
  });
});

describe("separate public route namespaces", () => {
  it.each([
    ["/biometrail/", "/biometrail"], ["/a/b/", "/a"], ["/", "/assets"],
    ["/biometrail/", "/biometrail/assets"],
  ])("rejects API prefix %s / %s that would consume the entry or assets", (base, apiPrefix) => {
    expect(() => publicBuildPaths({ BIOMETRAIL_PUBLIC_BASE_PATH: base, BIOMETRAIL_PUBLIC_API_PREFIX: apiPrefix })).toThrow();
  });
});
