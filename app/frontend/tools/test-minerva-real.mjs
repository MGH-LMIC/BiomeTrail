/** Bounded browser proof over the real immutable runtime, never minerva_local.py.
 * Args: loopback URL, API prefix, fresh JSON output, optional screenshot directory.
 * Read-only renderer inspection supplies coordinates; every selection is a real pointer click.
 * No React state mutation, response fixture, external origin, provider call or quotation export.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { createRequire } from 'node:module';
import { chromium } from 'playwright';
const base = new URL(process.argv[2]);
const prefix = process.argv[3];
const output = process.argv[4];
const shots = process.argv[5];
assert.equal(base.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname));
assert.ok(base.pathname.endsWith('/'));
assert.match(prefix, /^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/);
assert.ok(output && !fs.existsSync(output), 'Use a fresh result path');
// A normal GUI-session launch can supply an isolated browser when this shell cannot bootstrap one.
// Never attach to a remote host or the user's normal profile; use the dedicated review launcher.
const cdp = process.env.MINERVA_BROWSER_CDP_URL;
let cdpSocket;
if (cdp) {
  const endpoint = new URL(cdp);
  assert.equal(endpoint.protocol, 'http:');
  assert.ok(['127.0.0.1', 'localhost'].includes(endpoint.hostname));
  assert.ok(endpoint.port && endpoint.pathname === '/' && !endpoint.search && !endpoint.hash);
  assert.ok(!endpoint.username && !endpoint.password);
  const versionResponse = await fetch(new URL('json/version', endpoint), { redirect: 'error', signal: AbortSignal.timeout(5000) });
  assert.equal(versionResponse.status, 200);
  const version = await versionResponse.json();
  const socket = new URL(version.webSocketDebuggerUrl);
  assert.equal(socket.protocol, 'ws:');
  assert.equal(socket.hostname, endpoint.hostname);
  assert.equal(socket.port, endpoint.port);
  assert.match(socket.pathname, /^\/devtools\/browser\/[A-Za-z0-9-]+$/);
  assert.ok(!socket.username && !socket.password && !socket.search && !socket.hash);
  cdpSocket = socket.href;
}
const browser = cdp ? await chromium.connectOverCDP(cdpSocket)
  : await chromium.launch({ headless: true, chromiumSandbox: true, ignoreDefaultArgs: ['--enable-unsafe-swiftshader'] });
const browserToolchain = { browser: browser.version(), node: process.version,
  playwright: createRequire(import.meta.url)('playwright/package.json').version,
  connection: cdp ? 'isolated loopback CDP browser; browser sandbox unchanged' : 'local launch with Chromium sandbox enabled' };
let context, page;
try {
  context = await browser.newContext({ viewport: { width: 1600, height: 1100 } });
  await context.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort('blockedbyclient'));
  page = await context.newPage();
  await page.bringToFront();
} catch (error) {
  try { if (context) await context.close(); } finally { await browser.close(); }
  throw error;
}
page.setDefaultTimeout(30000);
const requests = [], responses = [], pageErrors = [], requestFailures = [];
page.on('request', r => requests.push(new URL(r.url()).pathname));
page.on('requestfailed', r => requestFailures.push({ url: r.url(), error: r.failure()?.errorText }));
page.on('pageerror', e => pageErrors.push(e.message));
page.on('response', r => responses.push(r));
const apiResponse = suffix => {
  const pending = page.waitForResponse(r => new URL(r.url()).pathname === prefix + suffix && r.status() === 200);
  // Preserve the original click/selector error if it fails before this waiter is awaited.
  void pending.catch(() => {});
  return pending;
};
const checks = [];
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const snapshot = '081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc';

async function clickRendered(kind, src, dst) {
  // Read current projected display positions, never simulation positions or a hidden selection API.
  // The selected pixels are checked against the same read-only picker before a real mouse click.
  let point, previousPoint, stableFrames = 0;
  for (let retry = 0; retry < 60; retry++) {
    point = await page.evaluate(({ kind, src, dst }) => {
      for (const canvas of document.querySelectorAll('canvas')) {
        let host = canvas, fiber;
        while (host && !fiber) { const key = Object.keys(host).find(k => k.startsWith('__reactFiber$')); if (key) fiber = host[key]; host = host.parentElement; }
        while (fiber && !(fiber.memoizedProps?.payload?.nodes && fiber.memoizedProps?.onPickLink)) fiber = fiber.return;
        if (!fiber) continue;
        const refs = [];
        for (let h = fiber.memoizedState; h; h = h.next) if (h.memoizedState?.current) refs.push(h.memoizedState.current);
        const renderer = refs.find(v => typeof v.camera === 'function');
        const batch = refs.find(v => typeof v.displayPositions === 'function' && typeof v.pick === 'function');
        if (!renderer || !batch) continue;
        const cam = renderer.camera(), rect = canvas.getBoundingClientRect();
        const width = fiber.memoizedProps.width, height = fiber.memoizedProps.height;
        const id = value => typeof value === 'object' ? value.id : value;
        const project = v => { const q = cam.position.clone().set(v.x, v.y, v.z).project(cam); return { x: (q.x + 1) * width / 2, y: (1 - q.y) * height / 2 }; };
        let candidates = [];
        if (kind === 'node') {
          const v = batch.displayPositions().find(n => n.id === src);
          if (v) candidates = [project(v)];
        } else {
          const li = batch.links.findIndex(l => id(l.source) === src && id(l.target) === dst);
          if (li < 0) continue;
          for (const b of batch.lineBatches) {
            const k = b.idx.indexOf(li);
            if (k < 0) continue;
            const floats = b.pos.length / b.idx.length;
            for (let s = 6; s < floats - 6; s += 6) {
              const j = k * floats + s;
              candidates.push(project({ x: (b.pos[j] + b.pos[j + 3]) / 2, y: (b.pos[j + 1] + b.pos[j + 4]) / 2, z: (b.pos[j + 2] + b.pos[j + 5]) / 2 }));
            }
          }
        }
        for (const p of candidates) {
          const x = rect.left + p.x, y = rect.top + p.y;
          if (p.x < 10 || p.x > width - 10 || p.y < 65 || p.y > height - 65) continue;
          const element = document.elementFromPoint(x, y);
          if (element !== canvas) continue;
          const hit = batch.pick(p.x, p.y, width, height, cam);
          const matches = kind === 'node' ? hit?.type === 'node' && hit.node.id === src
            : hit?.type === 'link' && id(hit.link.source) === src && id(hit.link.target) === dst;
          if (matches) return { x, y, kind, src, dst: dst ?? null };
        }
      }
      return null;
    }, { kind, src, dst });
    // Search animates the camera. A currently correct pixel is not a click target until it stops moving.
    stableFrames = point && previousPoint && Math.hypot(point.x - previousPoint.x, point.y - previousPoint.y) < 0.5
      ? stableFrames + 1 : 0;
    if (stableFrames >= 3) break;
    previousPoint = point;
    await page.waitForTimeout(100);
  }
  assert.ok(point && stableFrames >= 3, `No stable visible clickable ${kind} ${src} ${dst ?? ''}`);
  await page.mouse.move(point.x, point.y);
  await page.mouse.click(point.x, point.y);
  return point;
}

try {
  // Atlas is an existing public browsing view with inspectable, non-overlapping entity positions.
  const initial = new URL(base); initial.search = 'layout=atlas&sup=1&tier=all';
  const geometryResponse = apiResponse('/graph/full');
  await page.goto(initial.href);
  const geometry = await geometryResponse;
  assert.equal(geometry.headers()['x-public-snapshot-sha256'], snapshot);
  assert.equal(geometry.headers()['content-encoding'], 'gzip');
  assert.equal(await page.getByRole('button', { name: 'Ask the map', exact: true }).count(), 0);
  assert.equal(await page.getByRole('button', { name: /Custom question with your own Gemini key/ }).count(), 0);
  await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
  checks.push('root entry, release-bound real geometry and no Ask controls');
  // Query-based navigation intentionally skips automatic onboarding. Open the same guide
  // through its documented header control so its optional Ask entry is still exercised.
  await page.getByRole('button', { name: 'Open the guide', exact: true }).click();
  const guide = page.getByRole('dialog', { name: 'Welcome to BiomeTrail', exact: true });
  await guide.waitFor();
  assert.equal(await guide.getByRole('button', { name: /Probiotics.*metabolic health/ }).count(), 0);
  assert.equal(await guide.getByText('Condition-aware context', { exact: true }).count(), 0);
  assert.equal(await guide.getByRole('button', { name: /Butyrate.*colitis/ }).isEnabled(), true);
  await guide.getByRole('button', { name: 'Start exploring', exact: true }).click();
  await guide.waitFor({ state: 'hidden' });
  assert.equal(requests.filter(p => p.startsWith(prefix + '/ask')).length, 0);
  checks.push('guide opened through its documented control: Ask example absent; exploration and close usable');
  await page.getByRole('button', { name: 'About', exact: true }).click();
  await page.getByText('About BiomeTrail', { exact: true }).waitFor();
  assert.equal(await page.getByRole('button', { name: /^Ask a question/ }).count(), 0);
  assert.equal(await page.getByRole('button', { name: 'Explore the graph →', exact: true }).isEnabled(), true);
  await page.getByRole('button', { name: 'Explore the graph →', exact: true }).click();
  await page.getByText('About BiomeTrail', { exact: true }).waitFor({ state: 'hidden' });
  assert.equal(requests.filter(p => p.startsWith(prefix + '/ask')).length, 0);
  checks.push('About retains its content and exploration action without an Ask button or request');
  const searchResponse = apiResponse('/search');
  await page.getByRole('textbox', { name: 'Search entities' }).fill('muciniphila');
  const search = await (await searchResponse).json();
  const choice = search.results.find(r => r.name === 'a. muciniphila' && r.label === 'Microbe');
  assert.ok(choice);
  await page.getByRole('button', { name: /^a\. muciniphila Microbe/ }).click();
  const cardResponse = apiResponse('/entity/card');
  const nodeClick = await clickRendered('node', `#${choice.idx}`);
  const identity = await (await cardResponse).json();
  assert.equal(identity.found, true); assert.equal(identity.ambiguous, false);
  assert.equal(identity.cards.length, 1);
  assert.equal(identity.cards[0].grounding, 'NCBITaxon:239935');
  assert.ok(identity.cards[0].classes.includes('Microbe'));
  assert.equal(identity.cards[0].taxon_rank, null);
  await page.getByRole('link', { name: /NCBITaxon:239935/ }).waitFor();
  if (shots) await page.screenshot({ path: path.join(shots, `real-${base.port}-identity.png`) });
  await page.getByRole('button', { name: 'close', exact: true }).click();
  await page.getByRole('button', { name: 'View', exact: true }).click();
  await page.getByRole('button', { name: 'Entity Focus', exact: true }).click();
  await page.getByRole('textbox', { name: 'Search entities' }).fill('');
  const neighborhoodSearch = apiResponse('/search');
  await page.getByRole('textbox', { name: 'Search entities' }).fill('muciniphila');
  await neighborhoodSearch;
  const egoResponse = apiResponse('/graph/ego');
  await page.getByRole('button', { name: /^a\. muciniphila Microbe/ }).click();
  const egoHttp = await egoResponse, ego = await egoHttp.json();
  assert.deepEqual(JSON.parse(new URL(egoHttp.url()).searchParams.get('ids_json')), ['a. muciniphila']);
  assert.equal(ego.meta.unresolved.length, 0);
  assert.ok(ego.links.length > 0 && ego.links.length <= 1500);
  assert.ok(ego.links.some(l => l.source === 'a. muciniphila' && l.target === 'acetate'));
  await page.getByRole('combobox', { name: 'Atlas connections', exact: true }).selectOption('all');
  const evidenceResponse = apiResponse('/evidence');
  const edgeClick = await clickRendered('link', 'a. muciniphila', 'acetate');
  const evidence = await (await evidenceResponse).json();
  assert.deepEqual([evidence.src, evidence.dst], ['a. muciniphila', 'acetate']);
  let permitted = 0, withheld = 0; const permittedText = new Set(), withheldPmids = [];
  for (const e of evidence.edges) for (const [i, r] of e.public_receipts.entries()) {
    assert.equal(r.pmid, e.ev_pmids[i]);
    if (r.permission_status === 'citation_only') {
      withheld++; withheldPmids.push(r.pmid);
      for (const key of ['ev_sentences', 'ev_conditions', 'ev_substrates']) assert.ok(!e[key][i]);
    } else { permitted++; permittedText.add(e.ev_sentences[i].trim()); }
  }
  assert.equal(permitted, 29); assert.equal(withheld, 3);
  await page.getByTestId('verbatim-sentence').first().waitFor();
  await page.getByTestId('withheld-notice').first().waitFor();
  const shownQuotes = await page.getByTestId('verbatim-sentence').allTextContents();
  assert.ok(shownQuotes.length > 0 && shownQuotes.every(text => permittedText.has(text.trim())));
  assert.ok(await page.getByTestId('evidence-drawer').locator(`a[href="https://pubmed.ncbi.nlm.nih.gov/${withheldPmids[0]}/"]`).count() > 0);
  if (shots) await page.screenshot({ path: path.join(shots, `real-${base.port}-evidence.png`) });
  checks.push('real search, bounded ego, clicked exact stored microbial identity and clicked directed evidence');
  checks.push('rendered permitted source words match response; citation-only fields remain empty with PMID link and withholding notice');
  await page.getByRole('button', { name: 'Close evidence', exact: true }).click();
  const lazy = page.waitForResponse(r => /\/assets\/Dashboard-[^/]+\.js$/.test(new URL(r.url()).pathname) && r.status() === 200);
  await page.getByRole('button', { name: 'Breakdown', exact: true }).click();
  await lazy;
  await page.getByTestId('dashboard').waitFor();
  assert.equal(await page.getByRole('tab', { name: 'Where studies disagree', exact: true }).isDisabled(), true);
  const profile = apiResponse('/dashboard/graph_profile');
  await page.getByRole('tab', { name: 'Evidence & trust', exact: true }).click();
  await profile;
  assert.equal(await page.getByRole('tab', { name: 'Evidence & trust', exact: true }).getAttribute('aria-selected'), 'true');
  await page.getByText('How much of the evidence can be quoted', { exact: true }).waitFor();
  assert.equal(requests.filter(p => p.startsWith(prefix + '/ask')).length, 0);
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  checks.push('lazy Dashboard loads: disagreement is disabled; Evidence & trust renders real metadata without Ask requests');
  for (const query of ['panel=ask&ask=1', 'ask=1', 'panel=ask']) {
    const url = new URL(base); url.search = `mode=ego&seeds=a.%20muciniphila&layout=blueprint&sup=1&tier=all&${query}`;
    await page.goto(url.href);
    await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
    await page.waitForFunction(() => new URL(location.href).searchParams.get('panel') !== 'ask');
    assert.equal(await page.getByRole('heading', { name: 'Public access is paused' }).count(), 0);
    assert.equal(await page.getByRole('button', { name: 'Ask the map', exact: true }).count(), 0);
  }
  // Request through the reference ingress outside the page. This deliberately is not a UI Ask request.
  for (const suffix of ['/ask', '/ask/options', '/ask/nl?q=forbidden', '/ask/produces?microbe=a']) {
    const r = await context.request.get(base.origin + prefix + suffix);
    assert.equal(r.status(), 404);
  }
  const afterLink = apiResponse('/search');
  await page.getByRole('textbox', { name: 'Search entities' }).fill('muciniphila');
  assert.ok((await (await afterLink).json()).results.length > 0);
  assert.equal(await page.getByRole('heading', { name: 'Public access is paused' }).count(), 0);
  checks.push('Ask controls/deep links make zero Ask requests; browsing remains usable; reference ingress independently rejects Ask');
  const apiRequests = requests.filter(p => p.includes('/api/') || p.endsWith('/healthz'));
  const assetPaths = [...new Set(requests.filter(p => p.includes('/assets/')))];
  assert.ok(assetPaths.length >= 3 && assetPaths.every(p => p.startsWith(base.pathname + 'assets/')));
  assert.ok(apiRequests.every(p => p.startsWith(prefix + '/') || (prefix === '/api' && p === '/healthz')));
  assert.deepEqual(requests.filter(p => p.startsWith(prefix + '/ask')), []);
  assert.equal(requests.filter(p => /\/QueryPanel-/.test(p)).length, 0);
  const releaseResponses = responses.filter(r => r.status() === 200 && (new URL(r.url()).pathname.includes('/assets/') || new URL(r.url()).pathname.startsWith(prefix + '/')) && !new URL(r.url()).pathname.endsWith('/healthz'));
  assert.ok(releaseResponses.length > 0 && releaseResponses.every(r => r.headers()['x-public-snapshot-sha256'] === snapshot));
  assert.deepEqual(responses.filter(r => r.status() >= 400).map(r => [r.status(), new URL(r.url()).pathname]), []);
  assert.deepEqual(pageErrors, []);
  const report = { result: 'PASS', base: base.href, api_prefix: prefix, snapshot_sha256: snapshot,
    toolchain: browserToolchain,
    data_source: 'existing immutable runtime package; no synthetic graph', checks, assets: assetPaths,
    identity: { grounding: identity.cards[0].grounding, taxon_rank: identity.cards[0].taxon_rank },
    bounded_neighborhood: { nodes: ego.nodes.length, links: ego.links.length, meta: ego.meta },
    directed_evidence: { src: evidence.src, dst: evidence.dst, permitted_quote: permitted, citation_only: withheld, rendered_permitted_quotes: shownQuotes.length },
    page_ask_requests: 0, query_panel_chunks_requested: 0, release_responses_checked: releaseResponses.length,
    instrumentation: 'Read-only React/Three renderer positions and camera used solely to choose screen coordinates; actual pointer node/link clicks and real HTTP/DOM assertions. No React state change or response fixture.',
    pointer_clicks: [nodeClick, edgeClick], limitations: ['Local HTTP and loopback identity only; production TLS/ingress/visitor trust not verified.', 'Exact stored identifier consistency, not biological or taxonomic-rank validation.', 'Existing attribution-origin UI limitation remains.'] };
  fs.writeFileSync(output, JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
  console.log(JSON.stringify({ result: report.result, output, checks: checks.length, api_requests: apiRequests.length, sha256: hash(fs.readFileSync(output)) }));
} catch (error) {
  if (shots) await page.screenshot({ path: path.join(shots, `real-${base.port}-failure.png`) }).catch(() => {});
  console.error('Failure context:', JSON.stringify({ url: page.url(), checks, requests: requests.slice(-15),
    responses: responses.slice(-20).map(r => ({ status: r.status(), url: r.url() })), requestFailures,
    errors: pageErrors, body: (await page.locator('body').innerText()).slice(0, 1600) }));
  throw error;
} finally { try { await context.close(); } finally { await browser.close(); } }
