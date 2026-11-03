export type GraphLayoutMode = '3d' | 'blueprint' | 'top' | 'atlas';

export function readGraphLayout(search: string): GraphLayoutMode {
  const mode = new URLSearchParams(search).get('layout');
  return mode === 'blueprint' || mode === 'top' || mode === 'atlas' ? mode : '3d';
}

/*
* Own only `layout`; keep the app's filters, other deep links and hash intact.
*/
export function withGraphLayout(href: string, mode: GraphLayoutMode): string {
  const url = new URL(href);
  if (mode === '3d') url.searchParams.delete('layout');
  else url.searchParams.set('layout', mode);
  return url.href;
}
