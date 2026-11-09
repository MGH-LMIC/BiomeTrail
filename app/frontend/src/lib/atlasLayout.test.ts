import { describe, expect, it } from 'vitest';
import { buildAtlasLayout } from './atlasLayout';
import { LAYER_ORDER } from './spine';

describe('all-class Atlas layout', () => {
  const nodes = LAYER_ORDER.flatMap((cls, c) => Array.from({length: c + 1}, (_, i) => ({id: `${cls}:${i}`, node_class: cls, name: `Unclassified ${i}`})));
  it('keeps every class and every ID, including undeclared classes', () => {
    const input = [...nodes, {id: 'future:1', node_class: 'FutureClass', name: 'x'}];
    const layout = buildAtlasLayout(input);
    expect([...layout.positions.keys()].sort()).toEqual(input.map(n => n.id).sort());
    expect(layout.classes.map(c => c.name)).toContain('FutureClass');
    expect(layout.classes).toHaveLength(9);
  });
  it('is stable under input reordering and preserves nonoverlapping class bounds', () => {
    const a = buildAtlasLayout(nodes), b = buildAtlasLayout([...nodes].reverse());
    expect([...a.positions]).toEqual([...b.positions]);
    for (let i = 0; i < a.classes.length; i++) for (let j = i + 1; j < a.classes.length; j++) {
      const p = a.classes[i].bounds, q = a.classes[j].bounds;
      expect(p.maxX < q.minX || q.maxX < p.minX || p.maxZ < q.minZ || q.maxZ < p.minZ).toBe(true);
    }
    for (const c of a.classes) for (const id of c.ids) {
      const p = a.positions.get(id)!;
      expect(p.x).toBeGreaterThanOrEqual(c.bounds.minX);
      expect(p.x).toBeLessThanOrEqual(c.bounds.maxX);
      expect(p.z).toBeGreaterThanOrEqual(c.bounds.minZ);
      expect(p.z).toBeLessThanOrEqual(c.bounds.maxZ);
    }
  });
  it('handles empty/singleton groups and explicit unclassified sectors', () => {
    expect(buildAtlasLayout([]).positions.size).toBe(0);
    const layout = buildAtlasLayout([{id:'x', node_class:'Unknown'}]);
    expect(layout.sectors[0].name).toBe('Unclassified');
    for (const p of layout.positions.values()) expect(Object.values(p).every(Number.isFinite)).toBe(true);
  });
  it('gives sector labels class-scoped IDs and accepts narrow layouts', () => {
    const layout = buildAtlasLayout(nodes, 0.6);
    expect(new Set(layout.sectors.map(s => s.key)).size).toBe(layout.sectors.length);
    expect(layout.bounds.maxZ - layout.bounds.minZ).toBeGreaterThan(layout.bounds.maxX - layout.bounds.minX);
  });
});

describe('Atlas search scope', () => {
  it('returns to all classes for a search outside detail, preserving explicit same-class detail', async () => {
    const {atlasScopeForFocus} = await import('./atlasLayout');
    const nodes = [{id:'microbe',node_class:'Microbe'},{id:'butyrate',node_class:'Metabolite'}];
    expect(atlasScopeForFocus('Microbe','butyrate',nodes)).toBe('all');
    expect(atlasScopeForFocus('Microbe','microbe',nodes)).toBe('Microbe');
    expect(atlasScopeForFocus('Microbe','missing',nodes)).toBe('Microbe');
    expect(atlasScopeForFocus('all','butyrate',nodes)).toBe('all');
  });
});

describe('Atlas camera content insets', () => {
  it('uses one DOM coordinate system while the imperative canvas catches up with a resize', async () => {
    const { atlasContentInsets, fitAtlasCamera } = await import('./atlasLayout');
    const THREE = await import('three');
    // React has requested 672px, but the current rendered container/note still share 852/752.
    const pending = atlasContentInsets({ containerHeight: 852, toolbarTop: 18, toolbarHeight: 97, noteTop: 752 });
    const settled = atlasContentInsets({ containerHeight: 672, toolbarTop: 18, toolbarHeight: 97, noteTop: 572 });
    expect(pending).toEqual({ top: 131, bottom: 116, side: 24 });
    expect(settled).toEqual(pending);
    const bounds = { minX: -4305.4378873328415, maxX: 4305.4378873328415,
      minZ: -3343.9377804824026, maxZ: 3343.9377804824026 };
    const width = 928, height = 672, pose = fitAtlasCamera(bounds, width, height, settled);
    const camera = new THREE.PerspectiveCamera(30, width / height, 1, 200000);
    camera.position.set(pose.position.x, pose.position.y, pose.position.z);
    camera.up.set(0, 0, -1); camera.lookAt(pose.target.x, pose.target.y, pose.target.z); camera.updateMatrixWorld();
    for (const x of [bounds.minX, bounds.maxX]) for (const z of [bounds.minZ, bounds.maxZ]) {
      const p = new THREE.Vector3(x, 0, z).project(camera);
      const sx = (p.x / 2 + .5) * width, sy = (.5 - p.y / 2) * height;
      expect(sx).toBeGreaterThanOrEqual(settled.side);
      expect(sx).toBeLessThanOrEqual(width - settled.side);
      expect(sy).toBeGreaterThanOrEqual(settled.top);
      expect(sy).toBeLessThanOrEqual(height - settled.bottom);
    }
  });

  it('fits class bounds below wrapped controls and above bottom controls on mobile and desktop', async () => {
    const {fitAtlasCamera} = await import('./atlasLayout');
    const THREE = await import('three');
    for (const [width,height,top,bottom] of [[390,570,132,116],[1200,720,116,108]]) {
      const layout = buildAtlasLayout(LAYER_ORDER.map(cls=>({id:cls,node_class:cls})),width/height);
      const pose = fitAtlasCamera(layout.bounds,width,height,{top,bottom,side:24});
      const camera = new THREE.PerspectiveCamera(30,width/height,1,200000);
      camera.position.set(pose.position.x,pose.position.y,pose.position.z);
      camera.up.set(0,0,-1);camera.lookAt(pose.target.x,pose.target.y,pose.target.z);camera.updateMatrixWorld();
      for (const x of [layout.bounds.minX,layout.bounds.maxX]) for (const z of [layout.bounds.minZ,layout.bounds.maxZ]) {
        const p = new THREE.Vector3(x,0,z).project(camera);
        const sx=(p.x*.5+.5)*width, sy=(-p.y*.5+.5)*height;
        expect(sx).toBeGreaterThanOrEqual(24);expect(sx).toBeLessThanOrEqual(width-24);
        expect(sy).toBeGreaterThanOrEqual(top);expect(sy).toBeLessThanOrEqual(height-bottom);
      }
    }
  });
});

describe('Atlas galaxy core', () => {
  it('places measured hubs at the centre, outside every class cell, and keeps all ids', async () => {
    const { atlasHubIds } = await import('./atlasLayout');
    const nodes = [...LAYER_ORDER.flatMap(cls => Array.from({length: 4}, (_, i) => ({id: `${cls}:${i}`, node_class: cls}))),
                   {id: 'butyrate', node_class: 'Metabolite'}, {id: 'acetate', node_class: 'Metabolite'}];
    const links = [...Array.from({length: 5}, (_, i) => ({source: `Microbe:${i % 4}`, target: 'butyrate'})),
                   {source: 'Microbe:0', target: 'acetate'}, {source: {id: 'acetate'}, target: {id: 'Receptor:0'}}];
    const hubs = atlasHubIds(nodes, links, 1);
    expect([...hubs]).toEqual(['butyrate']);
    const layout = buildAtlasLayout(nodes, 1.7, hubs);
    expect(layout.positions.size).toBe(nodes.length);
    expect(layout.core?.ids).toEqual(['butyrate']);
    expect(layout.positions.get('butyrate')).toEqual({x: 0, y: 0, z: 0});
    const core = layout.core!.bounds;
    for (const c of layout.classes) {
      expect(c.ids).not.toContain('butyrate');
      const b = c.bounds;
      expect(b.maxX < core.minX || core.maxX < b.minX || b.maxZ < core.minZ || core.maxZ < b.minZ).toBe(true);
    }
  });
  it('orders classes around the ring in interface order', () => {
    const layout = buildAtlasLayout(LAYER_ORDER.map(cls => ({id: cls, node_class: cls})), 1, new Set());
    const angle = (c: {x: number; z: number}) => (Math.atan2(c.z, c.x) + Math.PI / 2 + 4 * Math.PI) % (2 * Math.PI);
    const angles = layout.classes.map(angle);
    expect(angles).toEqual([...angles].sort((a, b) => a - b));
    expect(layout.classes.map(c => c.name)).toEqual([...LAYER_ORDER]);
  });
});

describe('Atlas caption declutter', () => {
  it('keeps the core, then larger groups, and drops overlapping labels', async () => {
    const { declutterAtlasLabels } = await import('./atlasLayout');
    const kept = declutterAtlasLabels([
      {key: 'Receptor', name: 'Receptor', n: 802, x: 140, y: 640}, {key: 'Transporter', name: 'Transporter', n: 198, x: 230, y: 642},
      {key: 'Cytokine', name: 'Cytokine', n: 104, x: 110, y: 555}, {key: 'core', name: 'Core metabolite hubs', n: 12, x: 190, y: 552},
      {key: 'Microbe', name: 'Microbe', n: 4996, x: 190, y: 400}]);
    expect(kept.map(l => l.key)).toEqual(['core', 'Microbe', 'Receptor']);
  });
});
