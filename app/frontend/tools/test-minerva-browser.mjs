/** Local synthetic browser contract; never navigates to a production origin. */
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const target = new URL(process.argv[2] ?? 'http://127.0.0.1:8079/');
const prefix = process.argv[3] ?? '/api';
assert.equal(target.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(target.hostname), 'Only a loopback fixture is accepted');
assert.match(prefix, /^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/);
const browser = await chromium.launch({ headless: true });
const results = [];
let page;
async function fresh() {
  if (page) await page.context().close();
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await context.route('**/*', route => new URL(route.request().url()).origin === target.origin
    ? route.continue() : route.abort('blockedbyclient'));
  page = await context.newPage();
  await page.goto(target.href);
  await page.getByRole('heading', { name: 'Synthetic MINERVA integration demonstration' }).waitFor();
  return page;
}
async function selectMicrobe() {
  await page.getByRole('textbox', { name: 'Search fixture entities' }).fill('micro');
  await page.getByRole('button', { name: /^microbe Microbe/ }).click();
}
try {
  await fresh();
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url())));
  const cardResponse = page.waitForResponse(r => new URL(r.url()).pathname === `${prefix}/entity/card`);
  await selectMicrobe();
  const identity = await (await cardResponse).json();
  assert.equal(identity.found, true);
  assert.equal(identity.cards.length, 1);
  assert.equal(identity.cards[0].grounding, 'NCBITaxon:1');
  assert.ok(identity.cards[0].classes.includes('Microbe'));
  await page.getByText('Verified fixture identity: NCBITaxon:1', { exact: true }).waitFor();
  await page.getByRole('link', { name: /NCBITaxon:1/ }).waitFor();
  const egoResponse = page.waitForResponse(r => new URL(r.url()).pathname === `${prefix}/graph/ego`);
  await page.getByRole('button', { name: 'Load verified neighborhood' }).click();
  const ego = await egoResponse;
  assert.deepEqual(JSON.parse(new URL(ego.url()).searchParams.get('ids_json')), ['microbe']);
  assert.equal((await ego.json()).links[0].edge_type, 'PRODUCES');
  const evidenceResponse = page.waitForResponse(r => new URL(r.url()).pathname === `${prefix}/evidence`);
  await page.getByRole('button', { name: 'Inspect microbe PRODUCES butyrate' }).click();
  const evidence = await evidenceResponse;
  assert.match(evidence.headers()['x-public-snapshot-sha256'], /^[a-f0-9]{64}$/);
  const payload = await evidence.json();
  assert.deepEqual([payload.src, payload.dst], ['microbe', 'butyrate']);
  assert.deepEqual(payload.edges[0].ev_sentences, ['Permitted source words.', '']);
  assert.equal(payload.edges[0].public_receipts[1].permission_status, 'citation_only');
  await page.getByTestId('verbatim-sentence').filter({ hasText: 'Permitted source words.' }).waitFor();
  await page.getByTestId('withheld-notice').waitFor();
  assert.equal(await page.getByText('WITHHELD source words.', { exact: true }).count(), 0);
  assert.ok(await page.getByTestId('evidence-drawer').locator('a[href="https://pubmed.ncbi.nlm.nih.gov/456/"]').count() > 0);
  assert.ok(requests.every(url => url.origin === target.origin && (url.pathname.startsWith(prefix + '/') || url.pathname === '/healthz')));
  results.push('real search, exact Microbe identity, name-keyed neighborhood, directed permitted/citation-only evidence');

  await fresh();
  await page.getByRole('textbox', { name: 'Search fixture entities' }).fill('fixture-absent-identity');
  await page.getByText('No node matches that.', { exact: true }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Load verified neighborhood' }).isEnabled(), false);
  results.push('real absent search has no guessed substitute');

  for (const kind of ['ambiguous', 'wrong-class', 'wrong-curie', 'missing']) {
    await fresh();
    let neighborhoods = 0;
    page.on('request', req => { if (new URL(req.url()).pathname === `${prefix}/graph/ego`) neighborhoods++; });
    await page.route(`**${prefix}/entity/card?*`, async route => {
      const response = await route.fetch();
      const body = await response.json();
      if (kind === 'ambiguous') body.ambiguous = true;
      if (kind === 'wrong-class') body.cards[0].classes = ['Metabolite'];
      if (kind === 'wrong-curie') body.cards[0].grounding = 'NCBITaxon:2';
      if (kind === 'missing') { body.found = false; body.cards = []; }
      await route.fulfill({ response, json: body });
    });
    await selectMicrobe();
    await page.getByRole('alert').filter({ hasText: 'Identity could not be verified' }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Load verified neighborhood' }).isEnabled(), false);
    assert.equal(neighborhoods, 0);
  }
  results.push('injected ambiguous, wrong-class, wrong-CURIE and missing identity block traversal');

  for (const status of [429, 503]) {
    await fresh();
    await selectMicrobe();
    await page.getByRole('button', { name: 'Load verified neighborhood' }).click();
    await page.getByRole('button', { name: 'Inspect microbe PRODUCES butyrate' }).click();
    await page.getByTestId('withheld-notice').waitFor();
    await page.route(`**${prefix}/search?*`, route => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ error: status === 429 ? 'query_quota_exceeded' : 'public_disabled' }) }));
    await page.getByRole('textbox', { name: 'Search fixture entities' }).fill('microbe');
    await page.getByRole('heading', { name: 'Public access is paused' }).waitFor();
    assert.equal(await page.getByTestId('evidence-drawer').count(), 0);
  }
  results.push('injected 429/503 clear already-rendered evidence through existing fail-closed state');

  await fresh();
  await page.route(`**${prefix}/entity/card?*`, async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.cards[0].classes = null;
    await route.fulfill({ response, json: body });
  });
  await selectMicrobe();
  await page.getByRole('heading', { name: 'Public access is paused' }).waitFor();
  results.push('injected malformed identity preserves schema fail-closed behavior');

  await fresh();
  await selectMicrobe();
  await page.getByRole('button', { name: 'Load verified neighborhood' }).click();
  await page.route(`**${prefix}/evidence?*`, async route => {
    const response = await route.fetch();
    await route.fulfill({ response, headers: { ...response.headers(), 'x-public-snapshot-sha256': 'f'.repeat(64) } });
  });
  await page.getByRole('button', { name: 'Inspect microbe PRODUCES butyrate' }).click();
  await page.getByRole('heading', { name: 'Public access is paused' }).waitFor();
  assert.equal(await page.getByTestId('verbatim-sentence').count(), 0);
  results.push('injected snapshot change prevents mixed-release evidence');
  console.log(JSON.stringify({ url: target.href, api_prefix: prefix, passed: results }, null, 2));
} finally { await browser.close(); }
