import { describe, expect, it } from "vitest";
import { ELEVATION_DEG, LAYER_GAP, LAYER_ORDER, PLANE_RADIUS } from "./spine";

/*
 *  The separation is a derived relationship between three constants, and it breaks silently.
 * `PLANE_RADIUS` is bounded by `LAYER_GAP` and `ELEVATION_DEG` through the non-overlap condition.
 * Change the elevation for a nicer camera, or the radius for a wider view, and the layers blend
 * back into one cloud — no error, no failing render, just the symptom this layout has been rebuilt
 * to fix twice. So the relationship is asserted rather than left in a comment.

*/
const rad = (d: number) => (d * Math.PI) / 180;

describe("layer geometry", () => {
  it("keeps adjacent layers from overlapping on screen", () => {
    //  A layer projects to 2R*sin(elev) of screen height; adjacent planes are GAP*cos(elev) apart.
    const projected = 2 * PLANE_RADIUS * Math.sin(rad(ELEVATION_DEG));
    const separation = LAYER_GAP * Math.cos(rad(ELEVATION_DEG));
    expect(projected).toBeLessThan(separation);
  });

  it("leaves a visible band of empty screen between planes, not a hairline miss", () => {
    const ratio = (2 * PLANE_RADIUS * Math.sin(rad(ELEVATION_DEG)))
                / (LAYER_GAP * Math.cos(rad(ELEVATION_DEG)));
    expect(ratio).toBeLessThan(0.95);
  });

  it("stays within reach of the aspect floor that separated circular layers allow", () => {
    //   For circular layers at non-overlap the aspect is 8*sin(elev) and GAP cancels out entirely,
    //  so elevation is the WHOLE budget. This catches the regression that matters — someone shrinking
    //  the radius and turning the stack back into a needle — without demanding the floor itself.

    //   The floor is not reachable, and that is perspective rather than slack. The formula is
    //  orthographic; a real camera at low elevation spreads the near side of the stack further than
    //  it predicts, so the radius has to sit below the orthographic bound to keep every pair apart.
    //  Measured in a browser: radius 2370 -> 2562 -> 2747 moved the tightest gap +0.005 -> 0.000 ->
    //  -0.078. The 1.45 tolerance is where that measurement lands, not a number chosen to pass.
    const el = rad(ELEVATION_DEG);
    const h = (LAYER_ORDER.length - 1) * LAYER_GAP * Math.cos(el)
            + 2 * PLANE_RADIUS * Math.sin(el);
    const aspect = h / (2 * PLANE_RADIUS);
    const floor = LAYER_ORDER.length * Math.sin(el);
    expect(aspect).toBeLessThan(floor * 1.45);
  });

  it("keeps the camera low, because elevation is what a circular stack pays for", () => {
    //  At 35 degrees the same eight separated layers are a 4.59:1 needle.
    expect(LAYER_ORDER.length * Math.sin(rad(ELEVATION_DEG))).toBeLessThan(1.6);
  });
});
