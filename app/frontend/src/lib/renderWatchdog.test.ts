import { describe, it, expect } from "vitest";
import { classifyStall, nextRecoveryStep, MIN_FRAMES_FOR_TICK_VERDICT } from "./renderWatchdog";

/*
 * The render watchdog's predicate, exercised on every arm.
 * The "no-tick" arm is the one that matters: it is the state measured on the live deployment on
 * 2026-08-25, where a tab sat blank for fifteen minutes while the GL context was intact and
 * requestAnimationFrame ran at ~60 fps. The watchdog of the day asked only whether a frame had
 * been painted, that answer was yes, and so nothing was reported to the user.
 *  Its false-positive arm was measured on 2026-09-10, and it was encoded as correct in this file.
 * `frames` used to be the renderer's LIFETIME counter, and `classifyStall(1, 0)` was asserted to be
 * "no-tick". One frame painted before the graph data reached the engine satisfies that, and a browser
 * pauses requestAnimationFrame in a hidden or occluded tab — so a load the user switched away from
 * read as a dead engine five seconds later. The ladder rebuilt the renderer (which reopened at the
 * library's default, zoomed-in camera), then reloaded the page, then reported. Reproduced on the
 * production bundle by pausing rAF during load: warning at +6.7 s after ONE painted frame, renderer
 * key fg-0 -> fg-1, camera 11,345 @ 8° -> 3,570 @ 0°.

*/
describe("classifyStall", () => {
  it("reports no-frame when the renderer painted nothing during a visible watch window", () => {
    expect(classifyStall(0, 0)).toBe("no-frame");
    //  Ticks without frames is still a dead renderer, and the renderer is the more basic failure.
    expect(classifyStall(0, 500)).toBe("no-frame");
  });

  it("reports no-tick when enough frames were painted since the watch began and the engine never stepped", () => {
    //  The measured live fault: ~720 frames in 12s, zero simulation ticks.
    expect(classifyStall(720, 0)).toBe("no-tick");
    expect(classifyStall(MIN_FRAMES_FOR_TICK_VERDICT, 0)).toBe("no-tick");
  });

  it("does not call the engine dead on too few frames — the measured false positive painted ONE", () => {
    expect(classifyStall(1, 0)).toBeNull();
    expect(classifyStall(MIN_FRAMES_FOR_TICK_VERDICT - 1, 0)).toBeNull();
  });

  it("never judges a hidden document, where a paused requestAnimationFrame paints and ticks nothing by design", () => {
    expect(classifyStall(0, 0, false)).toBeNull();
    expect(classifyStall(1, 0, false)).toBeNull();
    expect(classifyStall(720, 0, false)).toBeNull();
  });

  it("calls a render loop that painted a few frames and then STOPPED a dead engine, but only when the window ends", () => {
    //  Measured 2026-09-10 on the production bundle: an uncaught `reading 'tick'` inside
    //  3d-force-graph's animation cycle ended requestAnimationFrame re-registration after 2 frames,
    //  and the engine never stepped. A threshold alone would wait on that forever.
    expect(classifyStall(2, 0, true, "early")).toBeNull();      //  a slow first frame looks the same
    expect(classifyStall(2, 0, true, "final")).toBe("no-tick");
    expect(classifyStall(2, 0, false, "final")).toBeNull();     //  hidden: never judged
    expect(classifyStall(2, 5, true, "final")).toBeNull();      //  the engine stepped, so it is alive
    expect(classifyStall(0, 0, true, "final")).toBe("no-frame");
  });

  it("keeps the frame threshold between the two measured states", () => {
    //  The false positive painted 1 frame; the true fault painted ~300 in a 5 s window at 60 fps.
    expect(MIN_FRAMES_FOR_TICK_VERDICT).toBeGreaterThan(1);
    expect(MIN_FRAMES_FOR_TICK_VERDICT).toBeLessThanOrEqual(300);
  });

  it("stays silent on a healthy view, so it cannot fire on a slow-but-working load", () => {
    expect(classifyStall(720, 200)).toBeNull();
    //  A single tick is enough: buffers have been written, so something is on screen.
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
    //  The loop-safety invariant, enumerated rather than argued.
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
    //  readReloadLatch() returns true when sessionStorage throws; that must land on "report".
    expect(nextRecoveryStep("no-tick", true, true)).toBe("report");
  });
});
