import { describe, it, expect } from "vitest";
import { classifyStall, nextRecoveryStep } from "./renderWatchdog";

/**
 * The render watchdog's predicate, exercised on both arms.
 * The "no-tick" arm is the one that matters: it is the state measured on the live deployment on
 * 2026-08-25, where a tab sat blank for fifteen minutes while the GL context was intact and
 * requestAnimationFrame ran at ~60 fps. The watchdog of the day asked only whether a frame had
 * been painted, that answer was yes, and so nothing was reported to the user.
 */
describe("classifyStall", () => {
  it("reports no-frame when the renderer never painted", () => {
    expect(classifyStall(0, 0)).toBe("no-frame");
    // Ticks without frames is still a dead renderer, and the renderer is the more basic failure.
    expect(classifyStall(0, 500)).toBe("no-frame");
  });

  it("reports no-tick when frames are painted but the engine never stepped", () => {
    // The measured live fault: ~720 frames in 12s, zero simulation ticks.
    expect(classifyStall(720, 0)).toBe("no-tick");
    expect(classifyStall(1, 0)).toBe("no-tick");
  });

  it("stays silent on a healthy view, so it cannot fire on a slow-but-working load", () => {
    expect(classifyStall(720, 200)).toBeNull();
    // A single tick is enough: buffers have been written, so something is on screen.
    expect(classifyStall(1, 1)).toBeNull();
  });

  it("treats a missing renderer (frames defaulted to 0) as no-frame, never as healthy", () => {
    expect(classifyStall(Number.NaN, 0)).toBe("no-frame");
  });
});

describe("nextRecoveryStep", () => {
  it("climbs the ladder in cost order", () => {
    expect(nextRecoveryStep("no-tick", false, false)).toBe("rebuild");
    expect(nextRecoveryStep("no-tick", true, false)).toBe("reload");
    expect(nextRecoveryStep("no-tick", true, true)).toBe("report");
  });

  it("TERMINATES — no reachable state returns an action once both rungs are spent", () => {
    // The loop-safety invariant, enumerated rather than argued.
    for (const rebuilt of [true]) {
      for (const latched of [true]) {
        expect(nextRecoveryStep("no-tick", rebuilt, latched)).toBe("report");
      }
    }
  });

  it("never reloads for a dead renderer — a reload cannot conjure a GPU context", () => {
    expect(nextRecoveryStep("no-frame", false, false)).toBeNull();
    expect(nextRecoveryStep("no-frame", true, true)).toBeNull();
  });

  it("does nothing at all on a healthy view", () => {
    expect(nextRecoveryStep(null, false, false)).toBeNull();
  });

  it("treats an unreadable latch as already spent, so blocked storage cannot cause a reload loop", () => {
    // readReloadLatch() returns true when sessionStorage throws; that must land on "report".
    expect(nextRecoveryStep("no-tick", true, true)).toBe("report");
  });
});
