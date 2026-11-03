import { describe, expect, it } from "vitest";
import * as THREE from "three";
import { BatchedGraph, pointSegmentDistance } from "./batchedScene";

/*
 * The picker's distance math decides whether a click reaches the evidence drawer. Batching removed
 * the library's raycast, so if this is wrong, `onLinkClick` stops firing and the provenance
 * drill-down — the protected novelty — silently dies with no error anywhere.

*/
describe("pointSegmentDistance", () => {
  it("is zero on the segment itself", () => {
    expect(pointSegmentDistance(5, 0, 0, 0, 10, 0)).toBe(0);
  });

  it("measures perpendicular distance when the foot falls inside the segment", () => {
    expect(pointSegmentDistance(5, 3, 0, 0, 10, 0)).toBeCloseTo(3);
  });

  it("clamps to the near ENDPOINT when the foot falls beyond the segment", () => {
    //  Without clamping this would return the perpendicular distance to the infinite LINE (3),
    //  making every link behave as if it extended forever and stealing clicks across the canvas.
    expect(pointSegmentDistance(-4, 3, 0, 0, 10, 0)).toBeCloseTo(5);
    expect(pointSegmentDistance(14, 3, 0, 0, 10, 0)).toBeCloseTo(5);
  });

  it("handles a degenerate zero-length segment without dividing by zero", () => {
    expect(pointSegmentDistance(3, 4, 7, 7, 7, 7)).toBeCloseTo(Math.hypot(4, 3));
    expect(Number.isNaN(pointSegmentDistance(0, 0, 1, 1, 1, 1))).toBe(false);
  });

  it("is symmetric in the segment's endpoint order", () => {
    const a = pointSegmentDistance(2, 5, 0, 0, 10, 0);
    const b = pointSegmentDistance(2, 5, 10, 0, 0, 0);
    expect(a).toBeCloseTo(b);
  });

  it("works on a diagonal segment", () => {
    //  (0,0)->(10,10); the point (10,0) sits sqrt(50) from the line, foot at (5,5), inside.
    expect(pointSegmentDistance(10, 0, 0, 0, 10, 10)).toBeCloseTo(Math.sqrt(50));
  });
});

//  ── LINK RENDERING: curvature + support banding ───────────────────────────────────
//  The scene build had NO test at all, which is how `this.lines` could be replaced wholesale without
//  anything going red. These assert the two properties the readability change actually claims:
//  links are drawn as multi-segment curves, and they are split into two batches by support so the
//  well-corroborated skeleton can be drawn at a different opacity from single-paper edges.
describe("BatchedGraph link geometry", () => {
  const nodes = [
    { id: "a", cls: "Microbe", degree: 2, x: -100, y: 200, z: 0 },
    { id: "b", cls: "Metabolite", degree: 2, x: 100, y: -200, z: 0 },
  ];
  const build = (links: any[]) => {
    const scene = new THREE.Scene();
    const g = new BatchedGraph();
    g.attach(scene);
    g.setData(nodes as any, links as any, true);
    const found = scene.getObjectByName("evidence-graph-batched")!;
    return found.children.filter((c) => c.name.startsWith("links:batched")) as THREE.LineSegments[];
  };

  it("splits links into a faint and a strong batch by support", () => {
    const batches = build([
      { source: "a", target: "b", support: 1 },
      { source: "a", target: "b", support: 9 },
    ]);
    const names = batches.map((b) => b.name).sort();
    expect(names).toEqual(["links:batched:interior-faint", "links:batched:interior-strong"]);
    const strong = batches.find((b) => b.name.endsWith("strong"))!;
    const faint = batches.find((b) => b.name.endsWith("faint"))!;
    //  The whole point of the split: the emphasised band is more opaque, not merely separate.
    expect((strong.material as THREE.LineBasicMaterial).opacity)
      .toBeGreaterThan((faint.material as THREE.LineBasicMaterial).opacity);
  });

  it("treats missing support as single-paper rather than promoting it", () => {
    const batches = build([{ source: "a", target: "b" }]);
    expect(batches.map((b) => b.name)).toEqual(["links:batched:interior-faint"]);
  });

  it("emits a multi-segment curve, anchored on both node positions", () => {
    const [b] = build([{ source: "a", target: "b", support: 1 }]);
    const pos = b.geometry.getAttribute("position") as THREE.BufferAttribute;
    //  A straight chord would be exactly 2 vertices; a curve is many.
    expect(pos.count).toBeGreaterThan(2);
    //  First vertex sits on the source node, last on the target — a bow that detaches from its
    //  endpoints would render as a floating arc unconnected to the entities it cites.

    //   Approximate, and the tolerance is the point. Endpoints are the node's DISPLAY position,
    //  which passes through `radialSquash` — near-identity well inside the disc (tanh(r/R) ~ r/R)
    //  but not bit-exact: at r=100 against R=2700 the vertex lands at 99.954. A 0.5-unit tolerance
    //  still fails loudly on the thing this guards, an endpoint that has come off its node, while
    //  not asserting a precision the containment map never promised.
    expect(pos.getX(0)).toBeCloseTo(-100, 0);
    expect(pos.getY(0)).toBeCloseTo(200, 0);
    const n = pos.count - 1;
    expect(pos.getX(n)).toBeCloseTo(100, 0);
    expect(pos.getY(n)).toBeCloseTo(-200, 0);
    //  The middle must leave the straight line, otherwise the "curve" is decorative only.
    const mid = Math.floor(pos.count / 2);
    expect(Math.abs(pos.getZ(mid))).toBeGreaterThan(1);
  });

  it("does not emit NaN for a vertical hop, where the bow direction is undefined", () => {
    const v = [
      { id: "a", cls: "Microbe", degree: 1, x: 0, y: 200, z: 0 },
      { id: "b", cls: "Metabolite", degree: 1, x: 0, y: -200, z: 0 },
    ];
    const scene = new THREE.Scene();
    const g = new BatchedGraph();
    g.attach(scene);
    g.setData(v as any, [{ source: "a", target: "b", support: 5 }] as any, true);
    const obj = scene.getObjectByName("links:batched:interior-strong") as THREE.LineSegments;
    const pos = obj.geometry.getAttribute("position") as THREE.BufferAttribute;
    for (let i = 0; i < pos.count * 3; i++) {
      expect(Number.isFinite((pos.array as Float32Array)[i])).toBe(true);
    }
  });
});

//  ── BYPASS ROUTING ────────────────────────────────────────────────────────────────
//  The claim this encoding makes: an association landing on Outcome is drawn OUTSIDE the stack,
//  with its outward reach scaled by how many planes it skipped, while a mechanistic rung stays
//  inside. If that separation does not hold, the picture asserts a distinction the geometry does
//  not carry — which is the failure the whole change exists to avoid.
describe("BatchedGraph bypass routing", () => {
  //  Endpoints deliberately close to the axis so any radius in the result comes from the routing
  //  and not from where the nodes happen to sit. A test built on far-out endpoints would pass with
  //  the routing switched off.
  const mk = (srcCls: string, dstCls: string) => [
    { id: "s", cls: srcCls, degree: 2, x: 40, y: 400, z: 0 },
    { id: "t", cls: dstCls, degree: 2, x: -40, y: -400, z: 0 },
  ];
  const apexRadius = (srcCls: string, dstCls: string, tier: string, edge_type = "ASSOCIATED_WITH") => {
    const scene = new THREE.Scene();
    const g = new BatchedGraph();
    g.attach(scene);
    g.setData(mk(srcCls, dstCls) as any,
              [{ source: "s", target: "t", support: 1, tier, edge_type }] as any, true);
    const obj = scene.getObjectByName("evidence-graph-batched")!.children
      .find((c) => c.name.startsWith("links:batched")) as THREE.LineSegments;
    const pos = obj.geometry.getAttribute("position") as THREE.BufferAttribute;
    let max = 0;
    for (let i = 0; i < pos.count; i++) {
      max = Math.max(max, Math.hypot(pos.getX(i), pos.getZ(i)));
    }
    return { max, name: obj.name };
  };

  it("routes an association landing on Outcome into its own batch", () => {
    expect(apexRadius("Microbe", "Outcome", "association").name)
      .toBe("links:batched:bypass-faint");
  });

  it("keeps a mechanistic rung in the interior batch", () => {
    expect(apexRadius("Microbe", "Metabolite", "mechanistic", "PRODUCES").name)
      .toBe("links:batched:interior-faint");
  });

  it("keeps an INTERIOR association in the interior — the ENCODES case", () => {
    //   The regression this exists to catch. `ENCODES` (Microbe->Enzyme, 11,074 edges) is TYPED
    //  `association` by the backend while behaving as a mechanistic rung. Routing on the tier label
    //  alone would fling all 11,074 outside the stack; the predicate is "association AND lands on
    //  Outcome", so this must stay inside.
    expect(apexRadius("Microbe", "Enzyme", "association", "ENCODES").name)
      .toBe("links:batched:interior-faint");
  });

  it("sweeps a bypass arc outside the layer discs, and a rung inside", () => {
    const bypass = apexRadius("Microbe", "Outcome", "association").max;
    const interior = apexRadius("Microbe", "Metabolite", "mechanistic", "PRODUCES").max;
    //  PLANE_RADIUS is 2700; a bypass control point sits past it by construction and the drawn apex
    //  reaches roughly half way there, so the arc must clear a large fraction of the disc while the
    //  rung stays near the axis its endpoints sit on.
    expect(bypass).toBeGreaterThan(1000);
    expect(interior).toBeLessThan(400);
    expect(bypass).toBeGreaterThan(interior * 3);
  });

  it("scales outward reach with the number of planes skipped", () => {
    //  The encoding itself: arc size reads as "how much mechanism did this claim skip".
    const span7 = apexRadius("Microbe", "Outcome", "association").max;    //  whole stack
    const span1 = apexRadius("Pathway", "Outcome", "association").max;    //  adjacent planes
    expect(span7).toBeGreaterThan(span1);
  });
});

//  ── ROPE DE-BUNDLING ──────────────────────────────────────────────────────────────
//  The reported artifact: thousands of links converge on a few central hubs and were drawn as one
//  opaque vertical rope through the axis. A chord-perpendicular bow cannot fix that — the links
//  arrive from every direction but end at the same point, so their offsets do not separate them.
//  The fix bows RADIALLY OUTWARD from the Y axis with a per-link angular offset, which is what
//  these assert.
describe("BatchedGraph rope de-bundling", () => {
  const hub = { id: "hub", cls: "Metabolite", degree: 40, x: 0, y: -200, z: 0 };
  const build = (n: number) => {
    const nodes: any[] = [hub];
    const links: any[] = [];
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      nodes.push({ id: `m${i}`, cls: "Microbe", degree: 1,
                   x: Math.cos(a) * 600, y: 200, z: Math.sin(a) * 600 });
      links.push({ source: `m${i}`, target: "hub", support: 1 });
    }
    const scene = new THREE.Scene();
    const g = new BatchedGraph();
    g.attach(scene);
    g.setData(nodes, links, true);
    const obj = scene.getObjectByName("links:batched:interior-faint") as THREE.LineSegments;
    return obj.geometry.getAttribute("position") as THREE.BufferAttribute;
  };

  it("pushes each strand OFF the straight line it would otherwise take", () => {
    //   The first version of this test could not fail. It asserted that the sampled midpoints sit
    //  some distance from the axis — but with sources on a ring of radius 600 and the hub at the
    //  origin, the straight-line midpoints are already at radius 300, so the assertion held with
    //  the bow switched completely off. Verified by running it against a zero-bow build.

    //  The claim is comparative, so the test is too: each strand's drawn midpoint must be farther
    //  from the axis than the STRAIGHT midpoint between the same two endpoints.
    const n = 24, pos = build(n);
    const perLink = pos.count / n;
    let pushedOut = 0;
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      const sx = Math.cos(a) * 600, sz = Math.sin(a) * 600;
      const straightR = Math.hypot((sx + hub.x) / 2, (sz + hub.z) / 2);
      const v = i * perLink + Math.floor(perLink / 2);
      const drawnR = Math.hypot(pos.getX(v), pos.getZ(v));
      if (drawnR > straightR * 1.05) pushedOut++;
    }
    expect(pushedOut).toBeGreaterThan(n * 0.7);
  });

  it("does not bow every strand the same way, which would trade a rope for a flat fan", () => {
    const n = 24, pos = build(n);
    const perLink = pos.count / n;
    //  Offset of the drawn midpoint FROM the straight midpoint — the bow vector itself. If every
    //  link shared a direction these would align and the resultant would approach 1.
    const angs: number[] = [];
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      const mx = (Math.cos(a) * 600 + hub.x) / 2, mz = (Math.sin(a) * 600 + hub.z) / 2;
      const v = i * perLink + Math.floor(perLink / 2);
      const ox = pos.getX(v) - mx, oz = pos.getZ(v) - mz;
      //   The magnitude guard is load-bearing. Without it, a build with the bow switched OFF gives
      //  a zero offset whose angle is floating-point noise — uniformly distributed, so the resultant
      //  comes out LOW and this assertion passes against exactly the code it exists to reject.
      //  Verified against a zero-bow build before the guard was added.
      if (Math.hypot(ox, oz) < 1) continue;
      angs.push(Math.atan2(oz, ox));
    }
    expect(angs.length).toBeGreaterThan(n * 0.7);
    const C = angs.reduce((s, x) => s + Math.cos(x), 0) / angs.length;
    const S = angs.reduce((s, x) => s + Math.sin(x), 0) / angs.length;
    expect(Math.hypot(C, S)).toBeLessThan(0.6);
  });

  it("is deterministic — the same graph bows the same way twice", () => {
    //  A per-frame random offset would make the strands shimmer and would make two screenshots
    //  incomparable. The jitter is a hash of the link index, so it must reproduce exactly.
    const a = build(8), b = build(8);
    for (let i = 0; i < a.count * 3; i++) {
      expect((a.array as Float32Array)[i]).toBe((b.array as Float32Array)[i]);
    }
  });
});

describe('Atlas display contract', () => {
  it('uses one override for nodes, links, picking and highlights and restores simulation geometry', () => {
    const g = new BatchedGraph(), scene = new THREE.Scene();
    g.attach(scene);
    g.setData([{id:'a',cls:'Microbe',degree:1,x:-100,y:0,z:0}, {id:'b',cls:'Metabolite',degree:1,x:100,y:0,z:0}], [{source:'a',target:'b'}], true);
    g.setDisplayPositions(new Map([['a',{x:4000,y:0,z:0}],['b',{x:5000,y:0,z:0}]]));
    expect(g.displayPositions().map(n => n.x)).toEqual([4000,5000]);
    g.setHighlight(new Set(['a','b']));
    expect(g.highlightCentroid()).toEqual({x:4500,y:0,z:0,radius:500});
    const line = scene.getObjectByName('links:batched:highlight') as THREE.LineSegments;
    const p = line.geometry.getAttribute('position');
    expect(p.getX(0)).toBe(4000);
    expect(p.getX(p.count-1)).toBe(5000);
    const cam = new THREE.PerspectiveCamera(50,1,1,20000);
    cam.position.set(4000,0,1000); cam.lookAt(4000,0,0); cam.updateMatrixWorld();
    expect(g.pick(250,250,500,500,cam)).toMatchObject({type:'node',node:{id:'a'}});
    g.setDisplayPositions(null);
    expect(g.displayPositions()[0].x).toBeCloseTo(-100,0);
  });
  it('does not draw or pick unselected connections in selection mode', () => {
    const g = new BatchedGraph(), scene = new THREE.Scene();
    g.attach(scene);
    g.setData([{id:'a',cls:'Microbe',degree:1,x:-100,y:0,z:0}, {id:'b',cls:'Metabolite',degree:1,x:100,y:0,z:0}], [{source:'a',target:'b'}], true);
    g.setConnectionSelection(new Set());
    expect(g.drawnConnectionCount()).toBe(0);
    const cam = new THREE.PerspectiveCamera(50,1,1,20000);
    cam.position.set(0,0,1000); cam.lookAt(0,0,0); cam.updateMatrixWorld();
    expect(g.pick(250,250,500,500,cam)).toBeNull();
    g.setConnectionSelection(new Set(['a']));
    expect(g.drawnConnectionCount()).toBe(1);
    g.setConnectionSelection(null);
    expect(g.drawnConnectionCount()).toBe(1);
  });
});

describe('Atlas dot legibility', () => {
  it('enlarges dots and matching hit targets only while Atlas positions are active', () => {
    const scene = new THREE.Scene(), g = new BatchedGraph();
    g.attach(scene);
    g.setData([{id:'small',cls:'Transporter',degree:1,x:0,y:0,z:0}],[],true);
    const mesh = scene.getObjectByName('nodes:Transporter') as THREE.InstancedMesh;
    const matrix = new THREE.Matrix4();
    mesh.getMatrixAt(0,matrix);
    const originalRadius = matrix.elements[0];
    g.setDisplayPositions(new Map([['small',{x:0,y:0,z:0}]]));
    mesh.getMatrixAt(0,matrix);
    expect(matrix.elements[0]).toBeGreaterThanOrEqual(14);
    const cam = new THREE.PerspectiveCamera(50,1,1,20000);
    cam.position.set(0,0,1000); cam.lookAt(0,0,0); cam.updateMatrixWorld();
    //  A one-node graph is a bounded view, so its base dot is already enlarged (sparseNodeScale);
    //  probe 8 px out: inside the Atlas radius (~11 px), outside the base radius (~5 px).
    expect(g.pick(258,250,500,500,cam)).toMatchObject({type:'node',node:{id:'small'}});
    g.setDisplayPositions(null);
    mesh.getMatrixAt(0,matrix);
    expect(matrix.elements[0]).toBe(originalRadius);
    expect(g.pick(258,250,500,500,cam)).toBeNull();
  });
});

describe('Atlas dense selection', () => {
  it('selects the nearest center among overlapping coplanar dots, while 3D keeps depth priority', async () => {
    const {buildAtlasLayout} = await import('./atlasLayout');
    const nodes = Array.from({length:5000},(_,i)=>({id:`taxon${String(i).padStart(5,'0')}`,cls:'Microbe',degree:1,x:0,y:0,z:0}));
    const layout = buildAtlasLayout(nodes);
    const g = new BatchedGraph(); g.attach(new THREE.Scene()); g.setData(nodes,[],true);
    g.setDisplayPositions(layout.positions);
    const cam = new THREE.PerspectiveCamera(30,1.7,1,20000);
    cam.position.set(0,4000,.01);cam.up.set(0,0,-1);cam.lookAt(0,0,0);cam.updateMatrixWorld();
    for (let i=0;i<nodes.length;i+=50) {
      const point = layout.positions.get(nodes[i].id)!;
      const p = new THREE.Vector3(point.x,point.y,point.z).project(cam);
      expect(g.pick((p.x*.5+.5)*850,(-p.y*.5+.5)*500,850,500,cam)).toMatchObject({type:'node',node:{id:nodes[i].id}});
    }
    g.setDisplayPositions(null);
    g.setData([{id:'far-center',cls:'Microbe',degree:1,x:0,y:0,z:0},{id:'near-offset',cls:'Microbe',degree:1,x:2,y:0,z:100}],[],true);
    cam.position.set(0,0,1000);cam.up.set(0,1,0);cam.lookAt(0,0,0);cam.updateMatrixWorld();
    expect(g.pick(425,250,850,500,cam)).toMatchObject({type:'node',node:{id:'near-offset'}});
  });
});
