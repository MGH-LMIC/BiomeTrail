import { getSectorForNode, LAYER_ORDER } from './spine';

export interface AtlasPosition { x: number; y: number; z: number }
export interface AtlasBounds { minX: number; maxX: number; minZ: number; maxZ: number }
interface AtlasNode { id: string; node_class?: string | null; cls?: string; name?: string | null; grounding?: string | null }
export interface AtlasGroup {
  key: string; name: string; cls: string; count: number; x: number; z: number;
  labelZ: number; bounds: AtlasBounds; ids: string[];
}
export interface AtlasLayout {
  positions: Map<string, AtlasPosition>; classes: AtlasGroup[]; sectors: AtlasGroup[]; bounds: AtlasBounds;
  /*
* The measured hub metabolites at the centre, or null when none were supplied.
*/
  core: AtlasGroup | null;
}

const CELL = 820, GAP = 90;

/*
* Organizational positions only: class and declared ontology sector, never inferred similarity.
 * "Galaxy" arrangement: the most connected metabolites (`hubIds`, Measured by degree on the data in
 * view, never curated) sit at the centre, and every class is a cell on a ring around them in
 * interface order (microbe → metabolite → receptor → … → outcome). Inside a cell, nodes are packed
 * by their declared ontology sector, as before. The ring is an ellipse stretched to the canvas
 * aspect, and its radius grows until no two cells, and no cell and the core, overlap. Equal cells
 * keep small classes legible; counts, rather than area, encode population.
*/
export function buildAtlasLayout(nodes: readonly AtlasNode[], aspect = 1.7,
                                 hubIds: ReadonlySet<string> = new Set()): AtlasLayout {
  const positions = new Map<string, AtlasPosition>(), classes: AtlasGroup[] = [], sectors: AtlasGroup[] = [];
  const byClass = new Map<string, AtlasNode[]>(), hubs: AtlasNode[] = [];
  for (const n of nodes) {
    if (hubIds.has(n.id)) { hubs.push(n); continue; }
    const cls = n.node_class || n.cls || 'Unknown';
    if (!byClass.has(cls)) byClass.set(cls, []);
    byClass.get(cls)!.push(n);
  }
  const order = (c: string) => { const i = (LAYER_ORDER as string[]).indexOf(c); return i < 0 ? 99 : i; };
  const names = [...byClass.keys()].sort((a,b) => order(a)-order(b) || a.localeCompare(b));

  //  Core: a sunflower of the hub metabolites at the origin.
  hubs.sort((a,b) => a.id.localeCompare(b.id));
  const coreR = hubs.length ? Math.max(110, Math.sqrt(hubs.length) * 60) : 0;
  hubs.forEach((n,k) => {
    const r = hubs.length === 1 ? 0 : coreR * Math.sqrt((k+.5)/hubs.length), angle = k * Math.PI * (3-Math.sqrt(5));
    positions.set(n.id, {x:Math.cos(angle)*r, y:0, z:Math.sin(angle)*r});
  });
  const core: AtlasGroup | null = hubs.length ? {key:'core', name:'Core metabolite hubs', cls:'Metabolite', count:hubs.length,
    x:0, z:0, labelZ:-coreR-35, bounds:{minX:-coreR,maxX:coreR,minZ:-coreR,maxZ:coreR}, ids:hubs.map(n=>n.id)} : null;

  //  Ring of class cells on an ellipse matched to the canvas aspect; grow until nothing overlaps.
  const a = Math.min(2.2, Math.max(.45, aspect)), sx = Math.sqrt(a), sz = 1/Math.sqrt(a);
  const angleOf = (i: number) => -Math.PI/2 + 2*Math.PI*i/Math.max(1,names.length);
  const centres = (R: number) => names.map((_,i) => names.length === 1 && !core ? {x:0,z:0}
    : {x:Math.cos(angleOf(i))*R*sx, z:Math.sin(angleOf(i))*R*sz});
  const half = CELL + GAP/2;
  const clear = (c: {x:number;z:number}[]) => c.every((p,i) =>
    (!core || Math.abs(p.x) >= half+coreR+GAP/2 || Math.abs(p.z) >= half+coreR+GAP/2)
    && c.every((q,j) => j <= i || Math.abs(p.x-q.x) >= 2*half || Math.abs(p.z-q.z) >= 2*half));
  let R = CELL + coreR + GAP;
  while (!clear(centres(R)) && R < 1e6) R *= 1.05;
  const ring = centres(R);

  names.forEach((cls, i) => {
    const {x, z} = ring[i];
    const members = byClass.get(cls)!.sort((a,b) => a.id.localeCompare(b.id));
    const group: AtlasGroup = {key: cls, name: cls, cls, count:members.length, x,z,labelZ:z-CELL+40,
      bounds:{minX:x-CELL,maxX:x+CELL,minZ:z-CELL,maxZ:z+CELL},ids:members.map(n=>n.id)};
    classes.push(group);
    const bySector = new Map<string, AtlasNode[]>();
    for (const n of members) {
      const sector = getSectorForNode(n)?.sector ?? 'Unclassified';
      if (!bySector.has(sector)) bySector.set(sector, []);
      bySector.get(sector)!.push(n);
    }
    const names = [...bySector.keys()].sort((a,b) => a === 'Unclassified' ? 1 : b === 'Unclassified' ? -1 : a.localeCompare(b));
    const cols = Math.ceil(Math.sqrt(names.length)), sectorRows = Math.ceil(names.length / cols);
    const step = Math.min(470, 1380 / Math.max(cols,sectorRows));
    names.forEach((name,j) => {
      const list = bySector.get(name)!;
      const sx = x + (j % cols - (cols-1)/2)*step;
      const sz = z + (Math.floor(j/cols)-(sectorRows-1)/2)*step;
      const radius = Math.min(step*.38, Math.max(32, Math.sqrt(list.length)*12));
      sectors.push({key:`${cls}:${name}`, name, cls, count:list.length, x:sx,z:sz,labelZ:sz-radius-35,
        bounds:{minX:sx-radius,maxX:sx+radius,minZ:sz-radius,maxZ:sz+radius},ids:list.map(n=>n.id)});
      list.forEach((n,k) => {
        const r = list.length === 1 ? 0 : radius * Math.sqrt((k+.5)/list.length);
        const angle = k * Math.PI * (3-Math.sqrt(5));
        positions.set(n.id,{x:sx+Math.cos(angle)*r,y:0,z:sz+Math.sin(angle)*r});
      });
    });
  });
  const boxes = [...classes, ...(core ? [core] : [])].map(c => c.bounds);
  const bounds = boxes.length ? {
    minX:Math.min(...boxes.map(b=>b.minX)),maxX:Math.max(...boxes.map(b=>b.maxX)),
    minZ:Math.min(...boxes.map(b=>b.minZ)),maxZ:Math.max(...boxes.map(b=>b.maxZ)),
  } : {minX:-500,maxX:500,minZ:-500,maxZ:500};
  return {positions,classes,sectors,bounds,core};
}

/*
* Hub metabolites for the galaxy core: the `k` most connected Metabolite nodes in the links in
 *  view (incidence count, the measure node sizing already uses). Ties break by id.
*/
export function atlasHubIds(nodes: readonly AtlasNode[], links: readonly {source: unknown; target: unknown}[], k = 12): Set<string> {
  const metabolites = new Set(nodes.filter(n => (n.node_class || n.cls) === 'Metabolite').map(n => n.id));
  const end = (v: unknown) => typeof v === 'object' && v !== null ? String((v as {id: unknown}).id) : String(v);
  const degree = new Map<string, number>();
  for (const l of links) for (const id of [end(l.source), end(l.target)])
    if (metabolites.has(id)) degree.set(id, (degree.get(id) ?? 0) + 1);
  return new Set([...degree.entries()].sort((a,b) => b[1]-a[1] || a[0].localeCompare(b[0])).slice(0, k).map(([id]) => id));
}

/*
* Greedy caption declutter: keep labels in priority order (core first, then larger groups) and
 *  drop any whose estimated box would overlap one already kept. Dropped groups stay reachable
 *  from the HUD's fly-to list. Widths are estimated from text length (no DOM measurement).
*/
export function declutterAtlasLabels<T extends {key: string; name: string; n: number; x: number; y: number}>(labels: T[]): T[] {
  const box = (l: T) => { const w = 34 + 7.2 * (l.name.length + String(l.n.toLocaleString()).length); return {l: l.x - w/2, r: l.x + w/2, t: l.y - 13, b: l.y + 13}; };
  const kept: {l:number;r:number;t:number;b:number}[] = [], out: T[] = [];
  for (const l of [...labels].sort((a,b) => (a.key === 'core' ? -1 : b.key === 'core' ? 1 : b.n - a.n))) {
    const r = box(l);
    if (kept.some(k => r.l < k.r && k.l < r.r && r.t < k.b && k.t < r.b)) continue;
    kept.push(r); out.push(l);
  }
  return out;
}

/*
* Camera pose that frames one Atlas group (fly-to), with a margin so its labels stay on screen.
*/
export function atlasGroupBounds(group: AtlasGroup, margin = 1.25): AtlasBounds {
  const cx = (group.bounds.minX+group.bounds.maxX)/2, cz = (group.bounds.minZ+group.bounds.maxZ)/2;
  const hx = Math.max(160,(group.bounds.maxX-group.bounds.minX)/2)*margin, hz = Math.max(160,(group.bounds.maxZ-group.bounds.minZ)/2)*margin;
  return {minX:cx-hx,maxX:cx+hx,minZ:cz-hz,maxZ:cz+hz};
}

/*
* A newly requested entity must not remain hidden by the Atlas class-detail selector.
*/
export function atlasScopeForFocus(scope: string, focusId: string | null | undefined, nodes: readonly AtlasNode[]): string {
  if (scope === 'all' || !focusId) return scope;
  const target = nodes.find(n => n.id === focusId);
  return target && (target.node_class || target.cls || 'Unknown') !== scope ? 'all' : scope;
}

/*
* Fit the organizational map into the unobscured canvas, including an asymmetric top toolbar.
*/
export function atlasContentInsets(metrics: {
  containerHeight: number; toolbarTop: number; toolbarHeight: number; noteTop: number;
}) {
  return { top: Math.ceil(Math.max(0, metrics.toolbarTop + metrics.toolbarHeight) + 16),
    bottom: Math.ceil(Math.max(0, metrics.containerHeight - metrics.noteTop) + 16), side: 24 };
}

export function fitAtlasCamera(bounds: AtlasBounds, width: number, height: number,
  insets: {top: number; bottom: number; side: number}) {
  const h = Math.max(1,height), w = Math.max(1,width), tan = Math.tan(Math.PI/12);
  const usableWidth = Math.max(40,w-insets.side*2);
  const usableHeight = Math.max(40,h-insets.top-insets.bottom);
  const distance = Math.max((bounds.maxZ-bounds.minZ)/usableHeight,
    (bounds.maxX-bounds.minX)/usableWidth) * h / (2*tan) * 1.08;
  const target = {x:(bounds.minX+bounds.maxX)/2,y:0,
    z:(bounds.minZ+bounds.maxZ)/2 - (insets.top-insets.bottom)*distance*tan/h};
  return {target,position:{x:target.x,y:distance,z:target.z+.01}};
}
