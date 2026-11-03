import { describe, expect, it } from 'vitest';
import { readGraphLayout, withGraphLayout } from './graphLayoutUrl';

describe('graph layout deep link', () => {
  it.each(['/', '/biometrail/'])('preserves the configured mount %s through layout changes', (mount) => {
    const original = `https://example.test${mount}?mode=ego&seeds=microbe&sup=1#evidence`;
    const changed = new URL(withGraphLayout(original, 'atlas'));
    expect(changed.pathname).toBe(mount);
    expect(changed.searchParams.get('mode')).toBe('ego');
    expect(changed.searchParams.get('seeds')).toBe('microbe');
    expect(changed.hash).toBe('#evidence');
    expect(new URL(withGraphLayout(changed.href, '3d')).href).toBe(original);
  });
  it('defaults to 3D and only accepts supported layouts', () => {
    expect(readGraphLayout('')).toBe('3d');
    expect(readGraphLayout('?layout=unknown')).toBe('3d');
    for (const mode of ['3d','atlas','blueprint','top'] as const) expect(readGraphLayout(`?layout=${mode}`)).toBe(mode);
  });
  it('round trips Atlas without deleting existing filters, focus or hash', () => {
    const url = withGraphLayout('https://example.test/explore?tier=all&focus=CHEBI%3A17968&custom=keep#evidence', 'atlas');
    const parsed = new URL(url);
    expect(readGraphLayout(parsed.search)).toBe('atlas');
    expect(parsed.searchParams.get('tier')).toBe('all');
    expect(parsed.searchParams.get('focus')).toBe('CHEBI:17968');
    expect(parsed.searchParams.get('custom')).toBe('keep');
    expect(parsed.pathname).toBe('/explore');
    expect(parsed.hash).toBe('#evidence');
    const reset = new URL(withGraphLayout(url,'3d'));
    expect(reset.searchParams.has('layout')).toBe(false);
    expect(readGraphLayout(reset.search)).toBe('3d');
    expect(reset.searchParams.get('tier')).toBe('all');
  });
});
