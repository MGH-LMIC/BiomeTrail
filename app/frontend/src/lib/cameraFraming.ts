/** Camera geometry in CSS viewport units; device pixel ratio does not change framing. */
export type CameraPoint = { x: number; y: number; z: number };
export type CameraViewport = { width: number; height: number };
export type FramingSphere = { position: CameraPoint; radius: number };

function positive(value: number, name: string): number {
  if (!Number.isFinite(value) || value <= 0) throw new RangeError(`${name} must be finite and positive`);
  return value;
}

function nonnegative(value: number, name: string): number {
  if (!Number.isFinite(value) || value < 0) throw new RangeError(`${name} must be finite and nonnegative`);
  return value;
}

function viewportSize(viewport: CameraViewport): CameraViewport {
  return { width: Math.max(1, nonnegative(viewport.width, 'Viewport width')),
    height: Math.max(1, nonnegative(viewport.height, 'Viewport height')) };
}

function halfFovTangent(degrees: number): number {
  positive(degrees, 'Field of view');
  if (degrees >= 180) throw new RangeError('Field of view must be less than 180 degrees');
  return Math.tan(degrees * Math.PI / 360);
}

/** Fit projected spans plus the closest depth of the content envelope; preserve the caller's margin. */
export function fitPerspectiveDistance(span: CameraViewport, viewport: CameraViewport,
  verticalFovDegrees: number, margin = 1.35, nearDepth = 0): number {
  const size = viewportSize(viewport);
  const width = nonnegative(span.width, 'Content width'), height = nonnegative(span.height, 'Content height');
  const requiredHeight = Math.max(1, height, width * size.height / size.width);
  return nonnegative(nearDepth, 'Near-side depth')
    + requiredHeight * positive(margin, 'Frame margin') / (2 * halfFovTangent(verticalFovDegrees));
}

/** Group context wins over its subject's single-node close-up, including after a resize. */
export function cameraFramingOwner(focusId: string | null | undefined, highlightedCount: number): 'group' | 'point' | 'none' {
  return highlightedCount > 0 ? 'group' : focusId ? 'point' : 'none';
}

/** Renderer defaults must not clamp a correctly computed fit; retain room for another zoom-out. */
export function cameraRangeForDistance(distance: number, maxDistance = 50000, far = 125000) {
  const maximum = Math.max(positive(maxDistance, 'Maximum camera distance'), positive(distance, 'Camera distance') * 1.5);
  return { maxDistance: maximum, far: Math.max(positive(far, 'Far clipping plane'), maximum * 2.5) };
}

/** Preserve a context span across FOV changes while bounding a rendered sphere or focus ring. */
export function focusDistance({ radius, viewport, verticalFovDegrees, contextDistance = 220,
  contextFovDegrees = 50, maxDiameterFraction = 0.12 }: {
  radius: number; viewport: CameraViewport; verticalFovDegrees: number;
  contextDistance?: number; contextFovDegrees?: number; maxDiameterFraction?: number;
}): number {
  nonnegative(radius, 'Rendered radius');
  positive(maxDiameterFraction, 'Maximum diameter fraction');
  if (maxDiameterFraction > 1) throw new RangeError('Maximum diameter fraction must not exceed one');
  const size = viewportSize(viewport), tangent = halfFovTangent(verticalFovDegrees);
  const context = positive(contextDistance, 'Context distance') * halfFovTangent(contextFovDegrees) / tangent;
  const fractionOfHeight = maxDiameterFraction * Math.min(size.width, size.height) / size.height;
  // The tangent silhouette, rather than a flat disc approximation, prevents the sphere's near side clipping.
  const radiusDistance = radius / Math.sin(Math.atan(fractionOfHeight * tangent));
  return Math.max(context, radiusDistance);
}

/** Keep a point-focus camera outside the foreground cloud, with bounded perspective node size.
 * The scene is traversed once when framing is requested, never during the animation/render loop.
 */
export function sceneFocusDistance({ target, direction, minimumDistance, spheres, viewport,
  verticalFovDegrees, maxDiameterFraction = 0.12 }: {
  target: CameraPoint; direction: CameraPoint; minimumDistance: number; spheres: Iterable<FramingSphere>;
  viewport: CameraViewport; verticalFovDegrees: number; maxDiameterFraction?: number;
}): number {
  if (![target.x, target.y, target.z, direction.x, direction.y, direction.z].every(Number.isFinite))
    throw new RangeError('Focus coordinates must be finite');
  const length = positive(Math.hypot(direction.x, direction.y, direction.z), 'View direction length');
  const unit = { x: direction.x / length, y: direction.y / length, z: direction.z / length };
  const size = viewportSize(viewport);
  positive(maxDiameterFraction, 'Maximum diameter fraction');
  if (maxDiameterFraction > 1) throw new RangeError('Maximum diameter fraction must not exceed one');
  const limit = maxDiameterFraction * Math.min(size.width, size.height) / size.height * halfFovTangent(verticalFovDegrees);
  let distance = positive(minimumDistance, 'Minimum focus distance');
  for (const sphere of spheres) {
    const radius = nonnegative(sphere.radius, 'Rendered sphere radius');
    const x = sphere.position.x - target.x, y = sphere.position.y - target.y, z = sphere.position.z - target.z;
    if (![x, y, z].every(Number.isFinite)) throw new RangeError('Rendered sphere coordinates must be finite');
    const towardCamera = x * unit.x + y * unit.y + z * unit.z;
    const lateral = Math.hypot(x - towardCamera * unit.x, y - towardCamera * unit.y, z - towardCamera * unit.z);
    const radiusSquared = radius * radius;
    // For axial depth Z, an off-axis sphere's projected diameter is bounded by
    // r * sqrt(L² + Z² - r²) / (Z² - r²). Solve that bound <= limit for Z.
    const depthSquaredMinusRadius = (radiusSquared + Math.hypot(radiusSquared, 2 * limit * radius * lateral))
      / (2 * limit * limit);
    const requiredDepth = Math.max(radius + 1, Math.sqrt(radiusSquared + depthSquaredMinusRadius));
    distance = Math.max(distance, towardCamera + requiredDepth);
  }
  return distance;
}

/** Frame a highlighted cloud without tightening the existing native-mode context or clipping in narrow views. */
export function highlightDistance(radius: number, viewport: CameraViewport,
  verticalFovDegrees: number, atlas = false): number {
  const nativeFov = atlas ? 30 : 50;
  const nativeDistance = atlas ? Math.max(1800, radius * 1.3 / halfFovTangent(nativeFov))
    : Math.max(420, radius * 1.2 / halfFovTangent(nativeFov) + 260);
  return focusDistance({ radius, viewport, verticalFovDegrees,
    contextDistance: nativeDistance, contextFovDegrees: nativeFov, maxDiameterFraction: 1 / 1.3 });
}

/** Aim at the actual drawn point, preserving the current orbit/preset direction; inputs are not mutated. */
export function pointFocusPose(drawnTarget: CameraPoint, currentPosition: CameraPoint,
  currentTarget: CameraPoint, distance: number): { position: CameraPoint; target: CameraPoint } {
  positive(distance, 'Focus distance');
  for (const point of [drawnTarget, currentPosition, currentTarget]) {
    if (![point.x, point.y, point.z].every(Number.isFinite)) throw new RangeError('Camera coordinates must be finite');
  }
  const x = currentPosition.x - currentTarget.x, y = currentPosition.y - currentTarget.y,
    z = currentPosition.z - currentTarget.z;
  const length = Math.hypot(x, y, z);
  const direction = length > 1e-9 ? { x: x / length, y: y / length, z: z / length } : { x: 0, y: 0, z: 1 };
  return { target: { ...drawnTarget }, position: { x: drawnTarget.x + direction.x * distance,
    y: drawnTarget.y + direction.y * distance, z: drawnTarget.z + direction.z * distance } };
}
