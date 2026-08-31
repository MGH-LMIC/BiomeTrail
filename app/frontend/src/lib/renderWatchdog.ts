/** What the render watchdog concluded. `null` is the healthy case. */
export type StallKind = null | "no-frame" | "no-tick";

/**
 * Classify a blank canvas from two INDEPENDENT signals, because the fault lives in the gap between
 * them and either one alone reports healthy.
 *   · `frames` — has the renderer painted at all? Zero means WebGL never started.
 *   · `ticks`  — has the force engine stepped at all? `onEngineTick` is what calls
 *                `batch.update()`, which is what writes the instance buffers. Zero ticks means the
 *                buffers are empty, so the renderer paints nothing very efficiently, forever.
 * The second case is the one measured on the live deployment 2026-08-25: frames were being
 * produced at ~60/s with an intact GL context, so a frames-only check returned healthy while the
 * user looked at an empty canvas. Kept pure so both arms can be exercised — a guard that cannot be
 * made to fire has not been tested.
 */
export function classifyStall(frames: number, ticks: number): StallKind {
  if (!(frames > 0)) return "no-frame";
  if (ticks === 0) return "no-tick";
  return null;
}

/** The recovery rungs, cheapest first. `null` means take no action. */
export type RecoveryStep = null | "rebuild" | "reload" | "report";

/**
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
  if (kind !== "no-tick") return null;   // a dead renderer is not fixed by either rung
  if (!rebuilt) return "rebuild";
  if (!reloadLatched) return "reload";
  return "report";
}
