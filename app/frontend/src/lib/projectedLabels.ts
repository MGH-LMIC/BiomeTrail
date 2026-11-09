/** Keep an idle projection frame from scheduling another React render. No coordinate tolerance. */
export function retainProjectedLabels<T extends { x: number; y: number }>(previous: T[], next: T[]): T[] {
  if (previous.length !== next.length) return next;
  for (let i = 0; i < previous.length; i++) {
    const before = previous[i], after = next[i];
    const keys = Object.keys(before) as (keyof T)[];
    if (keys.length !== Object.keys(after).length || keys.some(key =>
      !Object.prototype.hasOwnProperty.call(after, key) || !Object.is(before[key], after[key]))) return next;
  }
  return previous;
}
