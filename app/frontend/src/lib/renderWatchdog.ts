/*
* What the render watchdog concluded. `null` is the healthy — or not yet decidable — case.
*/
export type StallKind = null | "no-frame" | "no-tick";

/*
* When in the watch window a verdict is being asked for. Some faults are only decidable at the end.
*/
export type StallPhase = "early" | "final";

/*
 * How many frames must be painted since the watch window began, with zero engine ticks, before the
 * layout engine is called dead while the render loop is demonstrably alive.
 *  A threshold, not `> 0`, BECAUSE `> 0` fired on a healthy engine. The
 * predicate used to receive the renderer's lifetime frame counter, so one frame painted before the
 * graph data reached the engine satisfied it — and a browser pauses requestAnimationFrame in a hidden
 * or occluded tab, where the engine then has no frame to tick in. That load read as dead five seconds
 * later and the ladder rebuilt, reloaded and reported. The false positive painted ONE frame; the true
 * fault measured on 2026-08-25 painted ~720 frames in 12 s, ~300 inside the 5 s window. Thirty is half
 * a second of a live loop at 60 fps: far above the first, an order of magnitude below the second.

*/
export const MIN_FRAMES_FOR_TICK_VERDICT = 30;

/*
 * Classify a blank canvas from INDEPENDENT signals, because the fault lives in the gap between them
 * and any one of them alone reports healthy.
 *   · `framesSinceWatch` — frames painted since this watch window began. NOT the renderer's lifetime
 *                counter, which also counts frames painted before the data reached the engine.
 *                Zero across a visible window means WebGL never started.
 *   · `ticks`  — has the force engine stepped at all? `onEngineTick` is what calls
 *                `batch.update()`, which is what writes the instance buffers. Zero ticks means the
 *                buffers are empty, so the renderer paints nothing very efficiently, forever.
 *   · `visible` — a hidden document is never judged. The browser pauses requestAnimationFrame there,
 *                so no frame and no tick is the EXPECTED state of a healthy page, not a fault.
 *   · `phase` — a render loop that painted a handful of frames and then STOPPED looks, early in the
 *                window, exactly like a slow first frame. It is only called at the end of the window.
 * The no-tick case with a live loop is the one measured on the live deployment 2026-08-25: frames at
 * ~60/s with an intact GL context, so a frames-only check returned healthy while the user looked at an
 * empty canvas. The dead-loop case was measured 2026-09-10: 3d-force-graph re-registers
 * requestAnimationFrame only AFTER the tick, so one exception inside the tick (`reading 'tick'`, when a
 * reheat landed before the library's first digest) ended the loop after 2 frames. Kept pure so every
 * arm can be exercised — a guard that cannot be made to fire has not been tested.

*/
export function classifyStall(
  framesSinceWatch: number, ticks: number, visible = true, phase: StallPhase = "early",
): StallKind {
  if (!visible) return null;
  if (!(framesSinceWatch > 0)) return "no-frame";
  if (ticks > 0) return null;
  if (framesSinceWatch >= MIN_FRAMES_FOR_TICK_VERDICT) return "no-tick";
  return phase === "final" ? "no-tick" : null;
}

/*
* The recovery rungs, cheapest first. `null` means take no action.
*/
export type RecoveryStep = null | "rebuild" | "reload" | "report";

/*
 * Decide the next recovery rung from the three facts that bound it.
 * Pure and separately tested because the invariant it enforces is "this cannot loop", and an
 * auto-reload that loops takes a live site down in a way no reviewer would catch by reading an
 * effect. Both latches are inputs rather than globals so every reachable combination — including
 * the ones a browser only produces after a real reload — can be enumerated in a test.
 * `rebuilt` is per-DATASET; `reloadLatched` survives the reload it guards and is cleared only by a
 * real engine tick. Together they make the sequence strictly finite: rebuild once, reload once,
 * then report and stop.

*/
export function nextRecoveryStep(
  kind: StallKind, rebuilt: boolean, reloadLatched: boolean,
): RecoveryStep {
  if (kind !== "no-tick") return null;   //  a dead renderer is not fixed by either rung
  if (!rebuilt) return "rebuild";
  if (!reloadLatched) return "reload";
  return "report";
}
