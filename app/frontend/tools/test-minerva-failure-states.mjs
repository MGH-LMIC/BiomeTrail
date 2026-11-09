/** Actual-browser failure/recovery checks over one exclusive local runtime fixture.
 * Args: base URL, API prefix, exclusive scratch directory, fresh JSON output,
 *       Python executable, source root, optional private screenshot directory.
 * Only that fixture's enabled.json and quota.sqlite may be touched. No data writes,
 * synthetic responses, React setters, quota reset, remote hosts or production controls.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { chromium } from 'playwright';

const [baseArg, prefix, scratchArg, outputArg, pythonArg, sourceArg, shotsArg] = process.argv.slice(2);
assert.ok(baseArg && prefix && scratchArg && outputArg && pythonArg && sourceArg, 'Six arguments are required');
const base = new URL(baseArg);
assert.equal(base.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname));
assert.ok(base.port && base.pathname.endsWith('/'));
assert.ok(!base.username && !base.password && !base.search && !base.hash);
assert.match(prefix, /^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/);
const scratch = path.resolve(scratchArg), output = path.resolve(outputArg);
const python = path.resolve(pythonArg), source = path.resolve(sourceArg);
const shots = shotsArg ? path.resolve(shotsArg) : null;
assert.ok(!fs.existsSync(output), 'Preserve previous reports; provide a fresh output path');
assert.equal(fs.realpathSync(scratch), scratch, 'Scratch path/ancestors must not be symlinks');
assert.ok(fs.lstatSync(scratch).isDirectory());
const children = fs.readdirSync(scratch, { withFileTypes: true });
assert.ok(children.every(entry => !entry.isSymbolicLink()), 'No scratch symlinks are allowed');
const fixtures = children.filter(entry => entry.isDirectory() && /^minerva-real-check-[A-Za-z0-9_-]+$/.test(entry.name));
assert.equal(fixtures.length, 1, 'Use one exclusive live runtime fixture below scratch');
const fixture = path.join(scratch, fixtures[0].name);
assert.equal(fs.realpathSync(fixture), fixture);
const state = path.join(fixture, 'enabled.json'), ledger = path.join(fixture, 'quota.sqlite');
const heldLedger = path.join(fixture, 'quota.sqlite.failure-check-held');
assert.ok(!fs.existsSync(heldLedger));
function regular(file) {
  const info = fs.lstatSync(file);
  assert.ok(info.isFile() && !info.isSymbolicLink(), 'Expected a regular private fixture file');
  assert.equal(path.dirname(file), fixture);
  return info;
}
regular(state);
assert.equal(regular(ledger).mode & 0o777, 0o600);
const originalState = fs.readFileSync(state);
const originalStateValue = JSON.parse(originalState);
assert.deepEqual(Object.keys(originalStateValue).sort(), ['enabled', 'snapshot_sha256']);
assert.equal(originalStateValue.enabled, true);
assert.match(originalStateValue.snapshot_sha256, /^[a-f0-9]{64}$/);
const snapshot = originalStateValue.snapshot_sha256;
const digest = value => crypto.createHash('sha256').update(value).digest('hex');
const originalStateHash = digest(originalState);
const marker = path.join(fixture, 'failure-check-exclusive.json');
assert.ok(!fs.existsSync(marker), 'Another failure-state checker owns this fixture');
let ownsMarker = false;

function assertFixture() {
  assert.equal(fs.realpathSync(scratch), scratch);
  assert.equal(fs.realpathSync(fixture), fixture);
  assert.equal(path.dirname(fixture), scratch);
  assert.equal(JSON.parse(fs.readFileSync(marker, 'utf8')).pid, process.pid);
  if (fs.existsSync(state)) regular(state);
  if (fs.existsSync(ledger)) regular(ledger);
  if (fs.existsSync(heldLedger)) regular(heldLedger);
}
function writeState(bytes) {
  assertFixture();
  const temporary = path.join(fixture, `enabled.failure-check-${process.pid}.tmp`);
  fs.writeFileSync(temporary, bytes, { flag: 'wx', mode: 0o600 });
  fs.renameSync(temporary, state);
}
function restoreState() {
  writeState(originalState);
  assert.equal(digest(fs.readFileSync(state)), originalStateHash);
}

const cdp = new URL(process.env.MINERVA_BROWSER_CDP_URL ?? 'http://127.0.0.1:18922');
assert.equal(cdp.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(cdp.hostname));
assert.ok(cdp.port && cdp.pathname === '/' && !cdp.search && !cdp.hash && !cdp.username && !cdp.password);
const discovery = await fetch(new URL('json/version', cdp), { redirect: 'error', signal: AbortSignal.timeout(5000) });
assert.equal(discovery.status, 200);
const socket = new URL((await discovery.json()).webSocketDebuggerUrl);
assert.equal(socket.protocol, 'ws:');
assert.equal(socket.hostname, cdp.hostname);
assert.equal(socket.port, cdp.port);
assert.match(socket.pathname, /^\/devtools\/browser\/[A-Za-z0-9-]+$/);
assert.ok(!socket.search && !socket.hash && !socket.username && !socket.password);
const browser = await chromium.connectOverCDP(socket.href);
let context, page;
let report;
const checks = [], responses = [], pageErrors = [], requests = [];
const toolchain = { browser: browser.version(), node: process.version,
  playwright: createRequire(import.meta.url)('playwright/package.json').version };

function responseFor(suffix, status) {
  const pending = page.waitForResponse(r => new URL(r.url()).pathname === prefix + suffix && r.status() === status);
  void pending.catch(() => {});
  return pending;
}
async function assertCleared(label) {
  await page.getByRole('heading', { name: 'Public access is paused', exact: true }).waitFor();
  assert.equal(await page.getByTestId('evidence-drawer').count(), 0, label);
  assert.equal(await page.getByTestId('verbatim-sentence').count(), 0, label);
  assert.equal(await page.locator('canvas').count(), 0, label);
  assert.equal(await page.getByRole('textbox', { name: 'Search entities', exact: true }).count(), 0, label);
}
async function clickDirectedLink() {
  let previous, selected, stable = 0;
  for (let retry = 0; retry < 60; retry++) {
    selected = await page.evaluate(() => {
      for (const canvas of document.querySelectorAll('canvas')) {
        let host = canvas, fiber;
        while (host && !fiber) {
          const key = Object.keys(host).find(k => k.startsWith('__reactFiber$'));
          if (key) fiber = host[key];
          host = host.parentElement;
        }
        while (fiber && !(fiber.memoizedProps?.payload?.nodes && fiber.memoizedProps?.onPickLink)) fiber = fiber.return;
        if (!fiber) continue;
        const refs = [];
        for (let hook = fiber.memoizedState; hook; hook = hook.next) if (hook.memoizedState?.current) refs.push(hook.memoizedState.current);
        const renderer = refs.find(value => typeof value.camera === 'function');
        const batch = refs.find(value => typeof value.displayPositions === 'function' && typeof value.pick === 'function');
        if (!renderer || !batch) continue;
        const id = value => typeof value === 'object' ? value.id : value;
        const index = batch.links.findIndex(link => id(link.source) === 'a. muciniphila' && id(link.target) === 'acetate');
        if (index < 0) continue;
        const camera = renderer.camera(), rect = canvas.getBoundingClientRect();
        const { width, height } = fiber.memoizedProps;
        for (const line of batch.lineBatches) {
          const row = line.idx.indexOf(index);
          if (row < 0) continue;
          const stride = line.pos.length / line.idx.length;
          for (let segment = 6; segment < stride - 6; segment += 6) {
            const offset = row * stride + segment;
            const projected = camera.position.clone().set(
              (line.pos[offset] + line.pos[offset + 3]) / 2,
              (line.pos[offset + 1] + line.pos[offset + 4]) / 2,
              (line.pos[offset + 2] + line.pos[offset + 5]) / 2).project(camera);
            const x = (projected.x + 1) * width / 2, y = (1 - projected.y) * height / 2;
            if (x < 10 || x > width - 10 || y < 65 || y > height - 65) continue;
            if (document.elementFromPoint(rect.left + x, rect.top + y) !== canvas) continue;
            const hit = batch.pick(x, y, width, height, camera);
            if (hit?.type === 'link' && id(hit.link.source) === 'a. muciniphila' && id(hit.link.target) === 'acetate') {
              return { x: rect.left + x, y: rect.top + y };
            }
          }
        }
      }
      return null;
    });
    stable = selected && previous && Math.hypot(selected.x - previous.x, selected.y - previous.y) < 0.5 ? stable + 1 : 0;
    if (stable >= 3) break;
    previous = selected;
    await page.waitForTimeout(100);
  }
  assert.ok(selected && stable >= 3, 'The actual directed edge must be stably clickable');
  await page.mouse.move(selected.x, selected.y);
  await page.mouse.click(selected.x, selected.y);
}
async function openEvidence() {
  await page.getByRole('textbox', { name: 'Search entities', exact: true }).waitFor();
  await page.getByRole('combobox', { name: 'Atlas connections', exact: true }).selectOption('all');
  const evidence = responseFor('/evidence', 200);
  await clickDirectedLink();
  const result = await (await evidence).json();
  assert.deepEqual([result.src, result.dst], ['a. muciniphila', 'acetate']);
  await page.getByTestId('evidence-drawer').waitFor();
  await page.getByTestId('verbatim-sentence').first().waitFor();
  await page.getByTestId('withheld-notice').first().waitFor();
}
async function recover(label) {
  restoreState();
  const ego = responseFor('/graph/ego', 200);
  await page.getByRole('button', { name: 'Check availability', exact: true }).click();
  assert.equal((await ego).headers()['x-public-snapshot-sha256'], snapshot);
  await openEvidence();
  checks.push({ name: label, result: 'PASS', exact_state_restored: true, real_evidence_reopened: true });
}

try {
  fs.writeFileSync(marker, JSON.stringify({ pid: process.pid, base: base.href, state_sha256: originalStateHash }), { flag: 'wx', mode: 0o600 });
  ownsMarker = true;
  context = await browser.newContext({ viewport: { width: 1600, height: 1100 } });
  await context.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort('blockedbyclient'));
  page = await context.newPage();
  page.setDefaultTimeout(30000);
  await page.bringToFront();
  page.on('pageerror', error => pageErrors.push(error.message));
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  page.on('response', response => responses.push({ path: new URL(response.url()).pathname, status: response.status(), snapshot: response.headers()['x-public-snapshot-sha256'] ?? null }));
  const catalog = await context.request.get(base.origin + prefix + '/public/catalog');
  assert.equal(catalog.status(), 200);
  assert.equal(catalog.headers()['x-public-snapshot-sha256'], snapshot, 'The supplied state must bind this runtime snapshot');
  for (const [route, expected] of [
    [`${prefix}/graph/full?release=${'0'.repeat(64)}`, 400],
    [`${prefix}/ask`, 404], [`${prefix}/ask/options`, 404], [`${prefix}/ask/nl?q=forbidden`, 404],
    [`${base.pathname}data/graph.sqlite`, 404], [`${base.pathname}snapshot.json`, 404],
  ]) {
    const response = await context.request.get(base.origin + route);
    assert.equal(response.status(), expected, route);
    checks.push({ name: 'reference ingress refusal', route, expected, observed: response.status() });
  }
  const initial = new URL(base);
  initial.search = 'mode=ego&seeds=a.%20muciniphila&layout=atlas&sup=1&tier=all';
  await page.goto(initial.href);
  await openEvidence();
  checks.push({ name: 'baseline real evidence visible', result: 'PASS' });

  for (const fault of ['disabled', 'wrong-snapshot', 'malformed', 'missing']) {
    assertFixture();
    if (fault === 'disabled') writeState(JSON.stringify({ ...originalStateValue, enabled: false }));
    else if (fault === 'wrong-snapshot') writeState(JSON.stringify({ ...originalStateValue, snapshot_sha256: 'f'.repeat(64) }));
    else if (fault === 'malformed') writeState('{invalid-json');
    else fs.unlinkSync(state);
    // Existing browser health polling observes the real changed private state; no injected event.
    await assertCleared(fault);
    checks.push({ name: fault + ' enabled state clears real graph/evidence', result: 'PASS', observed_through: 'normal browser health polling' });
    if (shots) await page.screenshot({ path: path.join(shots, `failure-${base.port}-${fault}.png`) });
    await recover(fault + ' state recovery');
  }

  assertFixture();
  const ledgerIdentity = regular(ledger);
  fs.renameSync(ledger, heldLedger);
  const unavailable = responseFor('/search', 503);
  await page.getByRole('textbox', { name: 'Search entities', exact: true }).fill('muciniphila');
  await unavailable;
  await assertCleared('missing ledger');
  assert.ok(!fs.existsSync(ledger), 'Runtime must not recreate a missing quota ledger');
  checks.push({ name: 'missing private quota ledger', result: 'PASS', search_status: 503, graph_and_evidence_cleared: true, ledger_not_recreated: true });
  fs.renameSync(heldLedger, ledger);
  assert.equal(regular(ledger).ino, ledgerIdentity.ino, 'Restore the same ledger, never a new allowance');
  await recover('same quota ledger restored');

  assertFixture();
  const consumption = JSON.parse(execFileSync(python, ['-B', '-c', [
    'import json,sys,time',
    'sys.path.insert(0,sys.argv[1])',
    'from app.public.budget import PublicBudget',
    'b=PublicBudget(sys.argv[2],profile="public")',
    'before=b.remaining("127.0.0.1")',
    'assert before["hour"]["resets_at"]-time.time()>45, "Run after natural quota-window rollover, without resetting the ledger"',
    'spent=0',
    'while b.consume("127.0.0.1","/api/search"):',
    ' spent+=1',
    ' assert spent<=120, "Public profile must bound this loop"',
    'after=b.remaining("127.0.0.1")',
    'assert after["hour"]["remaining"]==0',
    'assert before["hour"]["resets_at"]==after["hour"]["resets_at"]',
    'print(json.dumps({"before":before,"consumed_units":spent,"after":after}))',
  ].join('\n'), source, ledger], { encoding: 'utf8', cwd: source, timeout: 10000 }));
  const denied = responseFor('/search', 429);
  await page.getByRole('textbox', { name: 'Search entities', exact: true }).fill('muciniphila');
  await denied;
  await assertCleared('exhausted quota');
  const stillDenied = responseFor('/graph/ego', 429);
  await page.getByRole('button', { name: 'Check availability', exact: true }).click();
  await stillDenied;
  await assertCleared('quota retry');
  const quota = await context.request.get(base.origin + prefix + '/quota');
  assert.equal(quota.status(), 200);
  const remaining = await quota.json();
  assert.equal(remaining.hour.remaining, 0);
  assert.equal(remaining.hour.resets_at, consumption.after.hour.resets_at);
  checks.push({ name: 'genuine public quota exhaustion persists through retry', result: 'PASS', search_status: 429,
    retry_ego_status: 429, graph_and_evidence_cleared: true, ledger_reset: false, consumption });
  if (shots) await page.screenshot({ path: path.join(shots, `failure-${base.port}-quota.png`) });
  assert.deepEqual(pageErrors, []);
  assert.equal(requests.filter(route => route.startsWith(prefix + '/ask')).length, 0);
  report = { result: 'PASS', base: base.href, api_prefix: prefix, snapshot_sha256: snapshot,
    toolchain, real_data: true, synthetic_responses: false, react_state_injection: false,
    fixture_scope: 'One explicitly supplied private minerva-real-check directory; only enabled state and private quota touched',
    original_state_sha256: originalStateHash, original_state_restored: true, quota_reset: false,
    quota_exhaustion_preserved_for_fixture_teardown: true, checks, responses, page_ask_requests: 0,
    limitations: ['Local reference ingress and shared loopback test identity; not production authentication/TLS/capacity.',
      'Only this fixture is intentionally left quota-exhausted; parent must stop its checker to remove the private fixture.'] };
} catch (error) {
  if (page && shots) await page.screenshot({ path: path.join(shots, `failure-${base.port}-unexpected.png`) }).catch(() => {});
  console.error('Failure-state check:', JSON.stringify({ url: page?.url(), completed_checks: checks, page_errors: pageErrors, responses: responses.slice(-20) }));
  throw error;
} finally {
  try {
    if (ownsMarker) {
      assertFixture();
      if (fs.existsSync(heldLedger)) {
        assert.ok(!fs.existsSync(ledger), 'Do not overwrite an unexpectedly recreated ledger');
        fs.renameSync(heldLedger, ledger);
      }
      restoreState();
      fs.unlinkSync(marker);
    }
  } finally {
    try { if (context) await context.close(); } finally { await browser.close(); }
  }
}
// Do not publish PASS until the original state and same ledger path are restored and context detached.
assert.ok(report);
fs.writeFileSync(output, JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
console.log(JSON.stringify({ result: report.result, output, checks: checks.length, report_sha256: digest(fs.readFileSync(output)) }));
