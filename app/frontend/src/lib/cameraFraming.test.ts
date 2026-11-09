import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { cameraFramingOwner, cameraRangeForDistance, fitPerspectiveDistance, focusDistance, highlightDistance, pointFocusPose, sceneFocusDistance } from './cameraFraming';
import { BatchedGraph, maximumDrawnRadius } from './batchedScene';

describe('perspective frame fits the CSS viewport', () => {
  it.each([[1440, 900], [1600, 1100], [768, 1024], [390, 844], [844, 390]])(
    'keeps the projected content inside the retained margin at %sx%s', (width, height) => {
      const span = { width: 7800, height: 8100 };
      const distance = fitPerspectiveDistance(span, { width, height }, 50, 1.35);
      const camera = new THREE.PerspectiveCamera(50, width / height, 1, 200000);
      camera.position.set(0, 0, distance);
      camera.lookAt(0, 0, 0);
      camera.updateMatrixWorld();
      for (const x of [-span.width / 2, span.width / 2]) {
        for (const y of [-span.height / 2, span.height / 2]) {
          const point = new THREE.Vector3(x, y, 0).project(camera);
          expect(Math.abs(point.x)).toBeLessThanOrEqual(1 / 1.35 + 1e-9);
          expect(Math.abs(point.y)).toBeLessThanOrEqual(1 / 1.35 + 1e-9);
        }
      }
    },
  );

  it('preserves the existing 3D distance when vertical content governs', () => {
    const span = { width: 7800, height: 8100 };
    const legacy = Math.max(span.width, span.height) * 1.35 / (2 * Math.tan(25 * Math.PI / 180));
    expect(fitPerspectiveDistance(span, { width: 1440, height: 900 }, 50, 1.35)).toBeCloseTo(legacy, 9);
  });

  it('returns a finite frame for empty content or a temporarily zero-sized viewport', () => {
    expect(fitPerspectiveDistance({ width: 0, height: 0 }, { width: 0, height: 0 }, 50, 1.35)).toBeGreaterThan(0);
    expect(Number.isFinite(fitPerspectiveDistance({ width: 100, height: 200 }, { width: 0, height: 200 }, 50, 1.35))).toBe(true);
  });
});

describe('search focus respects field of view and rendered size', () => {
  it('retains the existing small-node 3D context distance', () => {
    expect(focusDistance({ radius: 1, viewport: { width: 1328, height: 1052 }, verticalFovDegrees: 50 })).toBe(220);
  });

  it('keeps the same world context in Blueprint instead of zooming about six times closer', () => {
    const viewport = { width: 1328, height: 1052 };
    const d3 = focusDistance({ radius: 1, viewport, verticalFovDegrees: 50 });
    const d2 = focusDistance({ radius: 1, viewport, verticalFovDegrees: 9 });
    expect(d2).toBeGreaterThan(d3 * 5);
    expect(2 * d2 * Math.tan(4.5 * Math.PI / 180)).toBeCloseTo(2 * d3 * Math.tan(25 * Math.PI / 180), 9);
  });

  it.each([9, 28, 30, 50])('caps the supplied rendered sphere/ring in both viewport axes at FOV %s', verticalFovDegrees => {
    for (const viewport of [{ width: 1328, height: 1052 }, { width: 390, height: 844 }]) {
      for (const radius of [20, 100, 350]) {
        const distance = focusDistance({ radius, viewport, verticalFovDegrees, maxDiameterFraction: 0.12 });
        // Exact tangent silhouette of a sphere centered on the camera's viewing axis.
        const diameterPixels = radius / Math.sqrt(distance ** 2 - radius ** 2)
          / Math.tan(verticalFovDegrees * Math.PI / 360) * viewport.height;
        expect(diameterPixels).toBeLessThanOrEqual(Math.min(viewport.width, viewport.height) * 0.12 + 1e-8);
      }
    }
  });

  it('can retain the existing Atlas context floor without a separate camera algorithm', () => {
    expect(focusDistance({ radius: 20, viewport: { width: 1328, height: 1052 }, verticalFovDegrees: 30,
      contextDistance: 2100, contextFovDegrees: 30 })).toBe(2100);
  });
});

describe('point focus uses a drawn target while retaining the viewing direction', () => {
  it('does not turn a Blueprint side view into a radial view of the simulation origin', () => {
    const target = { x: -440, y: 1020, z: -2080 };
    const currentPosition = { x: 50000, y: 0, z: 0 };
    const currentTarget = { x: 0, y: 0, z: 0 };
    const pose = pointFocusPose(target, currentPosition, currentTarget, 1300);
    expect(pose).toEqual({ target, position: { x: 860, y: 1020, z: -2080 } });
    expect(pose.target).not.toBe(target);
    expect(currentPosition).toEqual({ x: 50000, y: 0, z: 0 });
  });

  it('has a finite forward fallback if the old camera and target coincide', () => {
    expect(pointFocusPose({ x: 10, y: 20, z: 30 }, { x: 0, y: 0, z: 0 }, { x: 0, y: 0, z: 0 }, 100))
      .toEqual({ target: { x: 10, y: 20, z: 30 }, position: { x: 10, y: 20, z: 130 } });
  });
});

describe('group highlights retain context across projections and viewport shapes', () => {
  it.each([9, 28, 30, 50])('keeps the highlighted cloud inside both viewport axes at FOV %s', fov => {
    for (const viewport of [{ width: 1328, height: 1052 }, { width: 390, height: 844 }]) {
      const radius = 800;
      const distance = highlightDistance(radius, viewport, fov);
      const diameterPixels = radius / Math.sqrt(distance ** 2 - radius ** 2)
        / Math.tan(fov * Math.PI / 360) * viewport.height;
      expect(diameterPixels).toBeLessThanOrEqual(Math.min(viewport.width, viewport.height) / 1.3 + 1e-8);
      const legacyContext = Math.max(420, radius * 1.2 / Math.tan(25 * Math.PI / 180) + 260);
      expect(distance).toBeGreaterThanOrEqual(legacyContext * Math.tan(25 * Math.PI / 180) / Math.tan(fov * Math.PI / 360));
    }
  });

  it('does not move an Atlas or 3D single-point highlight closer than its existing floor', () => {
    expect(highlightDistance(0, { width: 1328, height: 1052 }, 30, true)).toBe(1800);
    expect(highlightDistance(0, { width: 1328, height: 1052 }, 50)).toBe(420);
    expect(highlightDistance(0, { width: 1328, height: 1052 }, 9)).toBeGreaterThan(420 * 5);
  });
});

describe('invalid projection inputs fail explicitly', () => {
  it.each([0, 180, Number.NaN])('rejects unusable FOV %s', fov => {
    expect(() => fitPerspectiveDistance({ width: 100, height: 100 }, { width: 100, height: 100 }, fov)).toThrow();
  });
  it('rejects negative radius and meaningless focus caps', () => {
    expect(() => focusDistance({ radius: -1, viewport: { width: 100, height: 100 }, verticalFovDegrees: 50 })).toThrow();
    expect(() => focusDistance({ radius: 1, viewport: { width: 100, height: 100 }, verticalFovDegrees: 50, maxDiameterFraction: 0 })).toThrow();
  });
});

describe('focus geometry is the displayed geometry', () => {
  it('reads the same center and radius as the focus ring, without exposing mutable state', () => {
    const graph = new BatchedGraph(), scene = new THREE.Scene();
    graph.attach(scene);
    graph.setData([{ id: 'microbe', cls: 'Microbe', degree: 493, x: 10000, y: 1020, z: 8000 }], [], true);
    graph.setFocus('microbe');
    const ring = scene.getObjectByName('focus-ring')!;
    const geometry = graph.focusGeometry('microbe')!;
    expect(geometry.position).toEqual({ x: ring.position.x, y: ring.position.y, z: ring.position.z });
    expect(geometry.position.x).not.toBe(10000);
    expect(geometry.radius).toBe(ring.scale.x);
    const originalX = geometry.position.x;
    geometry.position.x = -999999;
    expect(graph.focusGeometry('microbe')!.position.x).toBe(originalX);
    expect(ring.position.x).toBe(originalX);
    graph.dispose();
  });

  it('does not invent a camera target for an absent or removed entity', () => {
    const graph = new BatchedGraph();
    expect(graph.focusGeometry('missing')).toBeNull();
    graph.setData([{ id: 'removed', cls: 'Microbe', degree: 1, x: 10, y: 0, z: 20 }], [], true);
    graph.setData([], [], true);
    expect(graph.focusGeometry('removed')).toBeNull();
    graph.dispose();
  });
});

describe('perspective depth and actual curves remain inside the frame', () => {
  it('accounts for the near side of a two-layer scene in a short viewport', () => {
    const radius = 0.34 * 2700 * 1.45, halfHeight = 510, elevation = 8 * Math.PI / 180;
    const span = { width: 2 * radius, height: 2 * halfHeight * Math.cos(elevation) + 2 * radius * Math.sin(elevation) };
    const nearDepth = halfHeight * Math.sin(elevation) + radius * Math.cos(elevation);
    const distance = fitPerspectiveDistance(span, { width: 844, height: 250 }, 50, 1.35, nearDepth);
    const camera = new THREE.PerspectiveCamera(50, 844 / 250, 1, 500000);
    camera.position.set(0, distance * Math.sin(elevation), distance * Math.cos(elevation));
    camera.lookAt(0, 0, 0); camera.updateMatrixWorld();
    for (const x of [-radius, radius]) for (const y of [-halfHeight, halfHeight]) for (const z of [-radius, radius]) {
      const p = new THREE.Vector3(x, y, z).project(camera);
      expect(Math.abs(p.x)).toBeLessThanOrEqual(1 / 1.35 + 1e-9);
      expect(Math.abs(p.y)).toBeLessThanOrEqual(1 / 1.35 + 1e-9);
    }
    expect(Math.abs(new THREE.Vector3(0, -510, 908.82).project(camera).y)).toBeLessThan(1);
  });

  it.each(['blueprint', 'top'] as const)('fits the real sparse absolute-radius bypass curve in %s', mode => {
    const nodeRadius = 0.34 * 2700, halfHeight = 510;
    const scene = new THREE.Scene(), graph = new BatchedGraph(); graph.attach(scene);
    graph.setData([
      { id: 'a', cls: 'Microbe', degree: 1, x: 100, y: halfHeight, z: 900 },
      { id: 'b', cls: 'Outcome', degree: 1, x: 300, y: -halfHeight, z: 900 },
    ], [{ source: 'a', target: 'b', tier: 'association', support: 1 }], true,
    new Map([['Microbe', nodeRadius], ['Outcome', nodeRadius]]));
    const radius = maximumDrawnRadius(nodeRadius, true, null);
    const fov = mode === 'blueprint' ? 9 : 28;
    const span = { width: 2 * radius, height: mode === 'blueprint' ? 2 * halfHeight : 2 * radius };
    const distance = fitPerspectiveDistance(span, { width: 844, height: 250 }, fov, 1.35,
      mode === 'blueprint' ? radius : halfHeight);
    const camera = new THREE.PerspectiveCamera(fov, 844 / 250, 1, 500000);
    camera.position.set(mode === 'blueprint' ? distance : 1, mode === 'top' ? distance : 0, 0);
    camera.lookAt(0, 0, 0); camera.updateMatrixWorld();
    let peakRadius = 0, vertices = 0;
    scene.traverse(object => {
      if (!object.name.startsWith('links:batched')) return;
      const position = (object as THREE.LineSegments).geometry.getAttribute('position');
      for (let i = 0; i < position.count; i++) {
        const point = new THREE.Vector3().fromBufferAttribute(position, i);
        peakRadius = Math.max(peakRadius, Math.hypot(point.x, point.z));
        point.project(camera); vertices++;
        expect(Math.abs(point.x)).toBeLessThan(1);
        expect(Math.abs(point.y)).toBeLessThan(1);
      }
    });
    expect(vertices).toBeGreaterThan(0);
    expect(peakRadius).toBeGreaterThan(nodeRadius * 1.45);
    graph.dispose();
  });
});

describe('framing priority and control range', () => {
  it('keeps a group highlight as the camera owner during viewport changes while retaining its subject', () => {
    for (const viewport of [{ width: 1328, height: 1052 }, { width: 390, height: 844 }]) {
      expect(cameraFramingOwner('subject', 3)).toBe('group');
      const distance = highlightDistance(1000, viewport, 9);
      expect(Number.isFinite(distance)).toBe(true);
    }
    expect(cameraFramingOwner('subject', 0)).toBe('point');
    expect(cameraFramingOwner(null, 0)).toBe('none');
    expect(cameraFramingOwner(null, 3)).toBe('group');
  });

  it('allows a computed fit beyond the renderer default without shrinking an existing range', () => {
    const range = cameraRangeForDistance(120000, 50000, 125000);
    expect(range.maxDistance).toBeGreaterThan(120000);
    expect(range.far).toBeGreaterThan(range.maxDistance);
    expect(cameraRangeForDistance(1000, range.maxDistance, range.far)).toEqual(range);
  });
});

describe('point focus keeps the camera clear of foreground nodes', () => {
  const projectedSphereFraction = (position: { x: number; y: number; z: number }, radius: number,
    distance: number, viewport: { width: number; height: number }, fov: number) => {
    const camera = new THREE.PerspectiveCamera(fov, viewport.width / viewport.height, .1, 1000000);
    camera.position.set(0, 0, distance); camera.lookAt(0, 0, 0); camera.updateMatrixWorld();
    const center = new THREE.Vector3(position.x, position.y, position.z);
    const toward = camera.position.clone().sub(center), d = toward.length();
    if (d <= radius || distance <= position.z + radius) return Infinity;
    toward.normalize();
    const right = new THREE.Vector3(0, 1, 0).cross(toward).normalize();
    const up = toward.clone().cross(right).normalize();
    const circleCenter = center.clone().addScaledVector(toward, radius * radius / d);
    const circleRadius = radius * Math.sqrt(1 - radius * radius / (d * d));
    const points = Array.from({ length: 128 }, (_, i) => {
      const angle = i * 2 * Math.PI / 128;
      return circleCenter.clone().addScaledVector(right, circleRadius * Math.cos(angle))
        .addScaledVector(up, circleRadius * Math.sin(angle)).project(camera);
    });
    const pixelWidth = (Math.max(...points.map(p => p.x)) - Math.min(...points.map(p => p.x))) * viewport.width / 2;
    const pixelHeight = (Math.max(...points.map(p => p.y)) - Math.min(...points.map(p => p.y))) * viewport.height / 2;
    return Math.max(pixelWidth, pixelHeight) / Math.min(viewport.width, viewport.height);
  };

  it('prevents a foreground sphere exceeding40% even when the selected ring alone fits', () => {
    const viewport = { width: 1168, height: 852 }, fov = 9;
    const base = focusDistance({ radius: 26, viewport, verticalFovDegrees: fov });
    const foreground = { position: { x: 0, y: 0, z: 2500 }, radius: 10 };
    expect(projectedSphereFraction(foreground.position, foreground.radius, base, viewport, fov)).toBeGreaterThan(.4);
    const distance = sceneFocusDistance({ target: { x: 0, y: 0, z: 0 }, direction: { x: 0, y: 0, z: 1 },
      minimumDistance: base, spheres: [foreground], viewport, verticalFovDegrees: fov });
    expect(projectedSphereFraction(foreground.position, foreground.radius, distance, viewport, fov)).toBeLessThanOrEqual(.12 + 1e-9);
    expect(distance - foreground.position.z - foreground.radius).toBeGreaterThan(0);
  });

  it.each([9, 30, 50])('bounds off-axis spheres and escapes their foreground surfaces at FOV%s', fov => {
    const viewport = { width: 390, height: 844 };
    const spheres = [{ position: { x: 700, y: -400, z: 1800 }, radius: 45 },
      { position: { x: -80, y: 120, z: 2400 }, radius: 80 }];
    const distance = sceneFocusDistance({ target: { x: 0, y: 0, z: 0 }, direction: { x: 0, y: 0, z: 10 },
      minimumDistance: 2350, spheres, viewport, verticalFovDegrees: fov });
    for (const sphere of spheres) {
      expect(distance - sphere.position.z - sphere.radius).toBeGreaterThan(0);
      expect(projectedSphereFraction(sphere.position, sphere.radius, distance, viewport, fov)).toBeLessThanOrEqual(.12 + 1e-9);
    }
  });

  it('retains the Atlas floor and does not mutate the drawn scene', () => {
    const sphere = { position: { x: 100, y: 0, z: 100 }, radius: 18 };
    const before = JSON.stringify(sphere);
    expect(sceneFocusDistance({ target: { x: 0, y: 0, z: 0 }, direction: { x: 0, y: 1, z: 0 },
      minimumDistance: 2100, spheres: [sphere], viewport: { width: 1328, height: 1052 }, verticalFovDegrees: 30 })).toBe(2100);
    expect(JSON.stringify(sphere)).toBe(before);
  });

  it('exposes actual drawn node radii separately from the larger focus ring', () => {
    const graph = new BatchedGraph(), scene = new THREE.Scene(); graph.attach(scene);
    graph.setData([{ id: 'a', cls: 'Microbe', degree: 493, x: 10000, y: 1020, z: 8000 }], [], true);
    graph.setFocus('a');
    const [sphere] = [...graph.framingSpheres()];
    expect(sphere.id).toBe('a');
    expect(sphere.radius * 2.6).toBeCloseTo(graph.focusGeometry('a')!.radius, 10);
    expect(sphere.position).toEqual(graph.focusGeometry('a')!.position);
    sphere.position.x = -9999;
    expect([...graph.framingSpheres()][0].position.x).not.toBe(-9999);
    graph.dispose();
  });
});
