/** Smoke the actual shared App against the loopback synthetic reference. */
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const base = new URL(process.argv[2] ?? 'http://127.0.0.1:8079/');
const apiPrefix = process.argv[3] ?? '/api';
assert.equal(base.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname), 'Only local fixtures may be tested');
assert.ok(base.pathname.endsWith('/'));
assert.match(apiPrefix, /^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/);
const browser = await chromium.launch({ headless: true, args: ['--enable-unsafe-swiftshader'] });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const requests = [], errors = [], failures = [];
  await page.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort());
  page.on('request', r => requests.push(r.url()));
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.status() >= 400) failures.push([r.status(), r.url()]); });
  const initial = new URL(base);
  initial.search = 'layout=atlas&sup=1'; initial.hash = 'evidence';
  await page.goto(initial.href);
  await page.getByRole('textbox', { name: 'Search entities' }).fill('microbe');
  await page.getByRole('button', { name: 'microbe Microbe', exact: true }).click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get('focus') === 'microbe');
  await page.getByRole('button', { name: '2D', exact: true }).click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get('layout') === 'blueprint');
  let current = new URL(page.url());
  assert.equal(current.pathname, base.pathname); assert.equal(current.hash, '#evidence');
  assert.equal(current.searchParams.get('focus'), 'microbe');
  await page.reload();
  await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
  assert.equal(new URL(page.url()).pathname, base.pathname);
  assert.equal(new URL(page.url()).hash, '#evidence');
  const previous = page.url();
  const next = new URL(base); next.search = 'layout=top&sup=1';
  await page.goto(next.href);
  await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
  await page.goBack();
  await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
  assert.equal(page.url(), previous);
  const lazy = page.waitForResponse(r => r.url().includes('/assets/QueryPanel-') && r.status() === 200);
  const options = page.waitForResponse(r => r.url() === `${base.origin}${apiPrefix}/ask/options` && r.status() === 200);
  await page.getByRole('button', { name: 'Ask the map', exact: true }).click();
  await lazy;
  await options;
  assert.equal(await page.getByRole('heading', { name: 'Public access is paused' }).count(), 0);
  assert.equal(new URL(page.url()).pathname, base.pathname);
  const staticPaths = requests.map(u => new URL(u).pathname).filter(p => p.includes('/assets/'));
  assert.ok(staticPaths.length >= 3);
  assert.ok(staticPaths.every(p => p.startsWith(`${base.pathname}assets/`)), 'Asset escaped mount');
  const apiPaths = requests.map(u => new URL(u).pathname).filter(p => p.includes('/api/') || p.endsWith('/healthz'));
  assert.ok(apiPaths.includes(`${apiPrefix}/graph/full`));
  assert.ok(apiPaths.includes(`${apiPrefix}/search`));
  assert.ok(apiPaths.every(p => p.startsWith(`${apiPrefix}/`) || (apiPrefix === '/api' && p === '/healthz')), 'API escaped configured prefix');
  assert.deepEqual(errors, []); assert.deepEqual(failures, []);
  console.log(JSON.stringify({ result: 'PASS', base: base.href, apiPrefix, checks: ['shared App and Atlas', 'search', 'layout URL state', 'reload and back', 'lazy Ask asset', 'API and asset mount isolation'], assets: [...new Set(staticPaths)] }, null, 2));
} finally {
  await browser.close();
}
