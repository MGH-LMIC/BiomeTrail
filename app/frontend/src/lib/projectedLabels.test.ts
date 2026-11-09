import { describe, expect, it } from 'vitest';
import { retainProjectedLabels } from './projectedLabels';

describe('projected label state', () => {
  const label = { key: 'Microbe', cls: 'Microbe', name: 'Microbes', n: 7586,
    x: 120.5, y: 80.25, isClass: true };

  it('retains the state reference across unchanged animation frames', () => {
    const previous = [label];
    expect(retainProjectedLabels(previous, [{ ...label }])).toBe(previous);
  });

  it('retains an already empty inactive label array', () => {
    const previous: typeof label[] = [];
    expect(retainProjectedLabels(previous, [])).toBe(previous);
  });

  it('updates on even a small actual projection movement without an epsilon', () => {
    const next = [{ ...label, x: label.x + 0.00001 }];
    expect(retainProjectedLabels([label], next)).toBe(next);
  });

  it.each([
    { name: 'New caption' }, { n: 7587 }, { cls: 'Outcome' },
    { isClass: false }, { key: 'Other' }, { y: 81 },
  ])('updates changed caption metadata or projection: %j', (change) => {
    const next = [{ ...label, ...change }];
    expect(retainProjectedLabels([label], next)).toBe(next);
  });

  it('updates when labels appear, disappear or change order', () => {
    const other = { ...label, key: 'Outcome', name: 'Outcomes' };
    const previous = [label, other];
    const reordered = [other, label];
    expect(retainProjectedLabels(previous, reordered)).toBe(reordered);
    const hidden: typeof label[] = [];
    expect(retainProjectedLabels(previous, hidden)).toBe(hidden);
    expect(retainProjectedLabels(hidden, previous)).toBe(previous);
  });

  it('also preserves the layer-axis shape and responds to orientation changes', () => {
    const previous = [{ cls: 'Microbe', x: 40, y: 60, horizontal: false }];
    expect(retainProjectedLabels(previous, [{ ...previous[0] }])).toBe(previous);
    const rotated = [{ ...previous[0], horizontal: true }];
    expect(retainProjectedLabels(previous, rotated)).toBe(rotated);
  });
});
