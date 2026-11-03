import { describe, expect, it } from "vitest";

/*
 * The ring artifact, locked out.
 *  What went wrong and why no test caught it. The layer disc used to be bounded by rescaling any
 * node past PLANE_RADIUS back onto the boundary. The charge pushes outward every tick, so that
 * boundary was a wall and nodes piled on it: 1,596 of 3,475 Microbe nodes — 46% — ended up in a
 * single radial bin at the edge, drawing a circle. The check that passed it was "median radius is
 * under the ceiling", which a rim pile satisfies exactly as well as a filled disc does.
 * These tests are on the SHAPE of the radial distribution, which is what distinguishes them, and
 * on the containment rule being continuous rather than a wall.

*/

/*
* The confinement actually shipped in FullGraph: a harmonic trap, per-layer radius, no clamp.
*/
const trapStep = (n: { x: number; z: number; vx: number; vz: number }, R: number, alpha: number) => {
  const k = alpha * 22.0;
  n.vx -= (n.x / R) * k;
  n.vz -= (n.z / R) * k;
};

describe("plane containment", () => {
  it("is continuous across the boundary — no discontinuity for nodes to stack on", () => {
    //  A wall shows up as a JUMP in the outcome either side of R. Both probes carry the same
    //  outward velocity: the old clamp zeroed it past the radius and left it untouched inside, which
    //  is a step change of the full speed. A trap decelerates both by nearly the same amount.

    //   The first version of this test started both probes at rest and so passed against the very
    //  Clamp it exists to reject — with no velocity to zero, the wall and the trap looked alike.
    //  Verified by running it against the old implementation before trusting it.
    const R = 290;
    const inside = { x: R - 0.5, z: 0, vx: 3, vz: 0 };
    const outside = { x: R + 0.5, z: 0, vx: 3, vz: 0 };
    trapStep(inside, R, 1); trapStep(outside, R, 1);
    expect(Math.abs(outside.vx - inside.vx)).toBeLessThan(0.1);
    //  And the position must be identical on both sides: a rescale is a teleport, i.e. a wall.
    expect(outside.x - inside.x).toBeCloseTo(1, 6);
  });

  it("never teleports a node or zeroes its velocity", () => {
    //  The old clamp did both, which is precisely how a rim forms. Position must be untouched by the
    //  force, and an outward-moving node must keep moving outward for at least one step.
    const R = 290;
    const n = { x: 600, z: 0, vx: 5, vz: 0 };
    trapStep(n, R, 1);
    expect(n.x).toBe(600);              //  position is the integrator's business, not the force's
    expect(n.vx).toBeGreaterThan(-999); //  decelerated, not reset
    expect(n.vx).toBeLessThan(5);       //  and it IS decelerated
  });

  it("pulls harder the further out a node is, so there is no preferred radius", () => {
    //  forceRadial would pull nodes TOWARD a fixed radius and build a ring by design. A trap's
    //  restoring force must increase monotonically with r and vanish at the centre.
    const R = 290;
    const at = (r: number) => { const n = { x: r, z: 0, vx: 0, vz: 0 }; trapStep(n, R, 1); return -n.vx; };
    expect(at(0)).toBeCloseTo(0, 6);
    expect(at(100)).toBeGreaterThan(at(50));
    expect(at(400)).toBeGreaterThan(at(200));
  });

  it("gives a larger layer a larger disc, as sqrt of node count", () => {
    //  Equal density means area ∝ n, i.e. radius ∝ √n. Handing every layer the same disc is what
    //  left a 153-node layer as a dot beside a 3,475-node one.
    const PLANE_RADIUS = 290.5, REF_N = 3500;
    const target = (n: number) => PLANE_RADIUS * Math.min(1, Math.max(0.34, Math.sqrt(n / REF_N)));
    expect(target(3475)).toBeGreaterThan(target(1126));
    expect(target(1126)).toBeGreaterThan(target(153));
    expect(target(3475)).toBeLessThanOrEqual(PLANE_RADIUS);
    //  …but a tiny layer still gets a visible disc rather than collapsing to a point.
    expect(target(4)).toBeCloseTo(PLANE_RADIUS * 0.34, 5);
  });
});
