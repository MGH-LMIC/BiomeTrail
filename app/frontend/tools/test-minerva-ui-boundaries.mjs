/** Real-data UI boundaries, not a scientific or exhaustive correctness claim.
 * Args: loopback base URL, API prefix, fresh result.json, private screenshot directory,
 * [full|routing], [all|comma-separated profile IDs], [all|comma-separated scenario IDs].
 * Separate profiles may use fresh private ledgers; selected scenarios always retain real entry setup.
 * Requires an operator-owned loopback CDP browser. It reads renderer geometry only; UI state
 * changes exclusively through normal controls, navigation and real pointer/keyboard actions.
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
const scope = process.argv[6] ?? 'full';
const selectedProfiles = process.argv[7] ?? 'all';
const selectedScenarios = process.argv[8] ?? 'all';
const cdp = new URL(process.env.MINERVA_BROWSER_CDP_URL ?? 'http://127.0.0.1:18922');
assert.equal(base.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname));
assert.ok(base.pathname.endsWith('/'));
assert.match(prefix, /^\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*$/);
assert.ok(output && !fs.existsSync(output), 'Use a fresh report path');
assert.ok(['full', 'routing'].includes(scope));
assert.equal(cdp.protocol, 'http:');
assert.ok(['127.0.0.1', 'localhost'].includes(cdp.hostname));
assert.ok(cdp.port && cdp.pathname === '/' && !cdp.search && !cdp.hash && !cdp.username && !cdp.password);
const discovery = await fetch(new URL('json/version', cdp), { redirect: 'error', signal: AbortSignal.timeout(5000) });
assert.equal(discovery.status, 200);
const socket = new URL((await discovery.json()).webSocketDebuggerUrl);
assert.equal(socket.protocol, 'ws:');
assert.equal(socket.hostname, cdp.hostname); assert.equal(socket.port, cdp.port);
assert.match(socket.pathname, /^\/devtools\/browser\/[A-Za-z0-9-]+$/);
assert.ok(!socket.search && !socket.hash && !socket.username && !socket.password);
const browser = await chromium.connectOverCDP(socket.href);
const snapshot = '081a8af85f930c5a2f81e522bf11d8f6c19ea49e9f486574f31b74f250a756bc';
const viewModes = [['3D', '3d', 50], ['2D', 'blueprint', 9], ['Top', 'top', 28], ['Atlas', 'atlas', 30]];
const availableProfiles = scope === 'full' ? [
  { id: 'desktop', width: 1600, height: 1100, dpr: 1 },
  { id: 'laptop-retina', width: 1440, height: 900, dpr: 2 },
  { id: 'tablet-portrait', width: 768, height: 1024, dpr: 1 },
  { id: 'compact', width: 390, height: 844, dpr: 1, compact: true },
] : [{ id: 'subpath-routing', width: 1440, height: 900, dpr: 2, routing: true }];
const selection = selectedProfiles === 'all' ? availableProfiles.map(p => p.id) : selectedProfiles.split(',');
assert.ok(selection.length > 0 && new Set(selection).size === selection.length);
assert.ok(selection.every(id => availableProfiles.some(p => p.id === id)), 'Unknown profile selection');
const profiles = availableProfiles.filter(p => selection.includes(p.id));
const report = { result: 'RUNNING', scope, base: base.href, api_prefix: prefix, snapshot_sha256: snapshot,
  checker_sha256: crypto.createHash('sha256').update(fs.readFileSync(new URL(import.meta.url))).digest('hex'),
  toolchain: { chrome: browser.version(), node: process.version, playwright: createRequire(import.meta.url)('playwright/package.json').version },
  coverage: { available_profiles: availableProfiles.map(p => p.id), selected_profiles: profiles.map(p => p.id),
    excluded_profiles: availableProfiles.filter(p => !selection.includes(p.id)).map(p => p.id),
    all_profiles_requested: profiles.length === availableProfiles.length,
    scenario_selection: selectedScenarios,
    result_scope: 'Only the selected profiles and their explicit declared scenarios; aggregate every required profile before claiming complete matrix coverage.' },
  profiles: [], limitations: ['Bounded stated scenarios, not all possible edge cases.', 'Local HTTP/reference ingress only; production TLS, trust and capacity not certified.',
    'Immutable real data; stored identity consistency does not validate biology or taxonomy.', 'Read-only React/Three geometry inspection supplies camera measurements, never changes application state.'] };

const jsonObservers = new WeakMap();
function responseFor(page, suffix) {
  const waiting = page.waitForResponse(r => new URL(r.url()).pathname === prefix + suffix && r.status() === 200);
  void waiting.catch(() => {}); return waiting;
}
async function cameraMetrics(page) {
  return page.evaluate(() => {
    for (const canvas of document.querySelectorAll('canvas')) {
      let host = canvas, fiber;
      while (host && !fiber) { const key = Object.keys(host).find(k => k.startsWith('__reactFiber$')); if (key) fiber = host[key]; host = host.parentElement; }
      while (fiber && !(fiber.memoizedProps?.payload?.nodes && fiber.memoizedProps?.onPickLink)) fiber = fiber.return;
      if (!fiber) continue;
      const refs = [];
      for (let h = fiber.memoizedState; h; h = h.next) if (h.memoizedState?.current) refs.push(h.memoizedState.current);
      const renderer = refs.find(v => typeof v.camera === 'function');
      const batch = refs.find(v => typeof v.displayPositions === 'function' && typeof v.focusGeometry === 'function');
      if (!renderer || !batch) continue;
      const cam = renderer.camera(), controls = renderer.controls?.(), positions = batch.displayPositions();
      const { width, height, focusId } = fiber.memoizedProps;
      if (!cam?.position || !controls?.target || !(width > 0 && height > 0)) continue;
      const project = p => cam.position.clone().set(p.x, p.y, p.z).project(cam);
      let clipped = 0, minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const p of positions) {
        const v = project(p);
        if (![v.x, v.y, v.z].every(Number.isFinite) || Math.abs(v.x) > 1.000001 || Math.abs(v.y) > 1.000001 || Math.abs(v.z) > 1.000001) clipped++;
        minX = Math.min(minX, v.x); maxX = Math.max(maxX, v.x); minY = Math.min(minY, v.y); maxY = Math.max(maxY, v.y);
      }
      let focus = null;
      const geometry = focusId ? batch.focusGeometry(focusId) : null;
      if (geometry) {
        const c = geometry.position, radius = geometry.radius;
        const toward = cam.position.clone().sub(cam.position.clone().set(c.x, c.y, c.z));
        const distance = toward.length(); toward.normalize();
        const right = cam.position.clone().set(1, 0, 0).applyQuaternion(cam.quaternion);
        const up = cam.position.clone().set(0, 1, 0).applyQuaternion(cam.quaternion);
        const axial = radius * radius / distance;
        const lateral = radius * Math.sqrt(Math.max(0, 1 - radius * radius / (distance * distance)));
        const pts = [];
        for (let i = 0; i < 8; i++) {
          const angle = i * Math.PI / 4;
          const v = cam.position.clone().set(c.x, c.y, c.z).addScaledVector(toward, axial)
            .addScaledVector(right, lateral * Math.cos(angle)).addScaledVector(up, lateral * Math.sin(angle));
          pts.push(project(v));
        }
        const dx = (Math.max(...pts.map(v => v.x)) - Math.min(...pts.map(v => v.x))) * width / 2;
        const dy = (Math.max(...pts.map(v => v.y)) - Math.min(...pts.map(v => v.y))) * height / 2;
        const center = project(c);
        focus = { id: focusId, radius, distance, drawn_position: { ...c },
          target_error_world: Math.hypot(controls.target.x-c.x, controls.target.y-c.y, controls.target.z-c.z),
          diameter_css: Math.max(dx, dy),
          diameter_fraction_shorter_canvas: Math.max(dx, dy) / Math.min(width, height), center_ndc: { x: center.x, y: center.y, z: center.z } };
      }
      let group = null;
      const highlights = fiber.memoizedProps.highlightIds;
      if (highlights?.size && typeof batch.highlightCentroid === 'function') {
        const center = batch.highlightCentroid();
        if (center) {
          const selected = positions.filter(p => highlights.has(p.id));
          const projected = selected.map(project);
          group = { count: selected.length, ids: selected.map(p => p.id), center,
            target_error_world: Math.hypot(controls.target.x-center.x, controls.target.y-center.y, controls.target.z-center.z),
            center_clip_count: projected.filter(v => Math.abs(v.x)>1.000001 || Math.abs(v.y)>1.000001 || Math.abs(v.z)>1.000001).length };
        }
      }
      const rect = canvas.getBoundingClientRect();
      return { width, height, inner_width: innerWidth, inner_height: innerHeight, dpr: devicePixelRatio,
        visual_viewport_scale: visualViewport?.scale ?? null, visibility: document.visibilityState,
        node_count: positions.length, center_clip_count: clipped,
        center_bounds_ndc: { minX, maxX, minY, maxY },
        center_fill_fraction: { x: (maxX-minX)/2, y: (maxY-minY)/2, long_axis: Math.max((maxX-minX)/2,(maxY-minY)/2) },
        camera: { fov: cam.fov, aspect: cam.aspect, far: cam.far, controls_max_distance: controls.maxDistance,
          position: { x: cam.position.x, y: cam.position.y, z: cam.position.z },
          target: { x: controls.target.x, y: controls.target.y, z: controls.target.z }, up: { x: cam.up.x, y: cam.up.y, z: cam.up.z } },
        canvas_rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height }, focus, group };
    }
    return null;
  });
}
async function stableCamera(page, { settled = true, expectedFocus = null, expectedGroup = false } = {}) {
  const settling = page.getByText('settling layout', { exact: true });
  let prior, stable = 0, value;
  for (let attempt = 0; attempt < 200; attempt++) {
    value = await cameraMetrics(page);
    const hasDrawnExtent = value && (value.center_bounds_ndc.maxX-value.center_bounds_ndc.minX > 1e-6
      || value.center_bounds_ndc.maxY-value.center_bounds_ndc.minY > 1e-6);
    const focusReady = !expectedFocus || (value?.focus?.id === expectedFocus && value.focus.target_error_world < 0.001);
    const groupReady = !expectedGroup || (value?.group?.count > 0 && value.group.target_error_world < 0.001);
    if (value?.node_count > 0 && hasDrawnExtent && focusReady && groupReady && (!settled || !(await settling.isVisible()))) {
      const signature = JSON.stringify([value.width, value.height, value.camera]);
      stable = signature === prior ? stable + 1 : 0; prior = signature;
      if (stable >= 3) return value;
    } else { stable = 0; prior = undefined; }
    await page.waitForTimeout(100);
  }
  throw new Error('Camera did not reach a stable rendered pose');
}
function assertFrame(m, stage = 'frame') {
  try {
    assert.ok(m && m.node_count > 0);
    assert.equal(m.visibility, 'visible');
    assert.equal(m.visual_viewport_scale, 1);
    assert.ok(Math.abs(m.camera.aspect - m.width / m.height) < 1e-5, 'Camera/canvas aspect mismatch');
    assert.ok(Math.abs(m.width - m.canvas_rect.width) <= 1 && Math.abs(m.height - m.canvas_rect.height) <= 1);
    assert.equal(m.center_clip_count, 0, `${m.center_clip_count}/${m.node_count} rendered node centers outside frame`);
    if(m.node_count>=6000) assert.ok(m.center_fill_fraction.long_axis>=0.2,'Full-map fit must retain visible occupancy, not merely avoid clipping by zooming away');
  } catch(error) { error.camera_frame = m; error.camera_stage = stage; throw error; }
}
async function noPaused(page) {
  assert.equal(await page.getByRole('heading', { name: 'Public access is paused' }).count(), 0);
  assert.equal(await page.getByRole('button', { name: 'Ask the map', exact: true }).count(), 0);
  await page.getByRole('textbox', { name: 'Search entities' }).waitFor();
}
async function search(page, query) {
  const field = page.getByRole('textbox', { name: 'Search entities' });
  await field.fill('');
  // Wait for the real controlled field/effect to clear its old suggestions before a new query.
  // In particular, mode remounts can leave the previous same-query dropdown until this commit.
  assert.equal(await field.inputValue(),'');
  const box=field.locator('xpath=..');
  await box.locator('button.row-hover').first().waitFor({state:'hidden'});
  await box.getByText('No node matches that.',{exact:true}).waitFor({state:'hidden'});
  const waiting = jsonObservers.get(page)('/search', params=>params.get('query')===query); await field.fill(query);
  return (await waiting).payload;
}
async function selectMicrobe(page) {
  const result = await search(page, 'muciniphila');
  const hit = result.results.find(r => r.name === 'a. muciniphila' && r.label === 'Microbe');
  assert.ok(hit && hit.id === 'NCBITaxon:239935');
  await page.getByRole('button', { name: /^a\. muciniphila Microbe/ }).click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get('focus') === 'a. muciniphila');
  return hit;
}
async function clickFocusedNode(page, id) {
  await stableCamera(page,{expectedFocus:id});
  const point=await page.evaluate(id=>{
    for(const canvas of document.querySelectorAll('canvas')){
      let host=canvas,fiber;
      while(host&&!fiber){const key=Object.keys(host).find(k=>k.startsWith('__reactFiber$'));if(key)fiber=host[key];host=host.parentElement;}
      while(fiber&&!(fiber.memoizedProps?.payload?.nodes&&fiber.memoizedProps?.onPickLink))fiber=fiber.return;
      if(!fiber)continue;
      const refs=[];for(let h=fiber.memoizedState;h;h=h.next)if(h.memoizedState?.current)refs.push(h.memoizedState.current);
      const renderer=refs.find(v=>typeof v.camera==='function'),batch=refs.find(v=>typeof v.focusGeometry==='function'&&typeof v.pick==='function');
      const geometry=batch?.focusGeometry(id),cam=renderer?.camera();if(!geometry||!cam)continue;
      const {width,height}=fiber.memoizedProps,q=cam.position.clone().set(geometry.position.x,geometry.position.y,geometry.position.z).project(cam);
      const local={x:(q.x+1)*width/2,y:(1-q.y)*height/2};const rect=canvas.getBoundingClientRect();
      const hit=batch.pick(local.x,local.y,width,height,cam),x=rect.x+local.x,y=rect.y+local.y;
      if(hit?.type==='node'&&hit.node.id===id&&document.elementFromPoint(x,y)===canvas)return{x,y,id};
    }
    return null;
  },id);
  assert.ok(point,'Focused real node must be visible and selectable at its rendered center');
  await page.mouse.move(point.x,point.y);await page.mouse.click(point.x,point.y);return point;
}
async function openSection(page, title, control) {
  if (!(await control.isVisible())) await page.getByRole('button', { name: title, exact: true }).click();
  await control.waitFor();
}
async function dashboardCycle(page, iteration, { compact = false } = {}) {
  const start = Date.now();
  await page.getByRole('button', { name: 'Breakdown', exact: true }).click();
  const panel = page.getByTestId('dashboard'); await panel.waitFor({ timeout: 15000 });
  const elapsed = Date.now() - start;
  assert.equal(await panel.getByRole('tab', { name: 'Where studies disagree', exact: true }).isDisabled(), true);
  if (compact) {
    const box = await panel.boundingBox(); const width = await page.evaluate(() => innerWidth);
    assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1, 'Compact Dashboard overflows viewport');
  }
  const tabs = [
    ["What's in here", 'Which connections carry the evidence'],
    ['Best covered', 'Where this graph is strongest'],
    ['Evidence & trust', 'How much of the evidence can be quoted'],
    ['Where this comes from', 'How much of the corpus produced evidence'],
  ];
  for (const [tab, heading] of tabs) {
    const button = panel.getByRole('tab', { name: tab, exact: true }); await button.click();
    assert.equal(await button.getAttribute('aria-selected'), 'true');
    await panel.getByRole('heading', { name: heading, exact: true }).waitFor();
  }
  await panel.getByRole('button', { name: 'Close', exact: true }).click(); await panel.waitFor({ state: 'hidden' });
  await noPaused(page);
  return { iteration, open_ms: elapsed, enabled_tabs: tabs.map(t => t[0]), disagreement_disabled: true };
}

async function runProfile(profile) {
  const planned = ['full-atlas-entry-and-fit', 'full-map-dashboard-tabs-and-repeat',
    ...(profile.compact ? ['compact-microbe-card-and-fit', 'compact-controls-and-about'] : [
      'no-result-literal-and-short-search',
      ...(profile.id==='desktop' ? ['theme-roundtrip','keyboard-search-escape'] : []),
      ...(!profile.routing ? [...viewModes.map(([, mode]) => `view-tier-focus-reset:${mode}`), 'zoom-controls-and-responsive-reset'] : []),
      'exact-identity-ego-clear-overview', 'named-chain-selection-and-overview',
      ...(profile.id === 'desktop' ? ['real-local-causal-path-and-group-framing'] : []),
    ]), 'direct-links-history-reload-and-ask-exclusion', 'network-release-and-layout-boundaries'];
  const selected = selectedScenarios === 'all' ? planned : [...new Set(['full-atlas-entry-and-fit', ...selectedScenarios.split(',')])];
  assert.ok(selected.every(id => planned.includes(id)), 'Unknown/inapplicable scenario selection');
  const record = { profile, result: 'RUNNING', declared_scenarios: planned, planned: planned.filter(id=>selected.includes(id)),
    excluded_scenarios: planned.filter(id=>!selected.includes(id)), full_profile_requested: selected.length===planned.length, scenarios: [] };
  let context, page, network;
  let current = 'setup', navigationIntent = null, navigationSerial = 0;
  const requests = [], responses = [], pageErrors = [], external = [], navigations = [], requestFailures = [];
  const jsonRequests = new Map(); let jsonSerial = 0;
  try {
  context = await browser.newContext({ viewport: { width: profile.width, height: profile.height }, deviceScaleFactor: profile.dpr });
  page = await context.newPage(); await page.bringToFront(); page.setDefaultTimeout(20000);
  // Observe actual completed UI requests. In this Chrome/CDP setup Playwright body handles
  // sometimes disappear despite the UI rendering the response; no replacement request is made.
  network = await context.newCDPSession(page);
  network.on('Page.frameNavigated', event => {
    if(!event.frame.parentId) navigations.push({url:event.frame.url,loader_id:event.frame.loaderId,type:event.type??null,
      scenario:current,intent:navigationIntent?{...navigationIntent}:null});
  });
  network.on('Network.requestWillBeSent', event => {
    const route=new URL(event.request.url).pathname;
    if ((!route.startsWith(prefix+'/') && route!=='/healthz') || route===prefix+'/graph/full') return;
    let resolve, reject;
    const body = new Promise((yes, no) => { resolve = yes; reject = no; }); void body.catch(()=>{});
    jsonRequests.set(event.requestId,{serial:++jsonSerial,id:event.requestId,url:event.request.url,started:event.timestamp,wall_time:event.wallTime,
      chunks:[],streamReady:false,body,resolve,reject});
  });
  const completeJSON = (item,bytes,method) => {
    if(item.capture)return;
    const headers=Object.fromEntries(Object.entries(item.response?.headers??{}).map(([k,v])=>[k.toLowerCase(),v]));
    const expected=Number(headers['content-length']);
    assert.ok(Number.isSafeInteger(expected)&&expected>=0,'Exact JSON Content-Length is required for observed byte completion');
    assert.ok(!headers['content-encoding']||headers['content-encoding']==='identity','JSON byte proof expects this reference service’s uncompressed JSON');
    const cap=new URL(item.url).pathname===prefix+'/graph'?2*1024*1024:1024*1024;
    assert.ok(bytes.length<=cap,'JSON body exceeded public contract');
    if(bytes.length<expected)return;
    assert.equal(bytes.length,expected);assert.equal(item.response.status,200);
    if(!new URL(item.url).pathname.endsWith('/healthz'))assert.equal(headers['x-public-snapshot-sha256'],snapshot);
    const payload=JSON.parse(bytes.toString('utf8'));
    if(new URL(item.url).pathname.endsWith('/healthz'))assert.deepEqual(payload,{enabled:true});
    item.capture={bytes:bytes.length,sha256:crypto.createHash('sha256').update(bytes).digest('hex'),method,complete_body_proven:true,observed_at_ms:Date.now()};
    if(item.failure==='net::ERR_ABORTED'&&!item.abort_classification)
      item.abort_classification='Exact-length valid JSON/status/release body observed for this same request despite terminal inspector ERR_ABORTED; UI readiness checked separately';
    clearTimeout(item.abortTimer);
    item.resolve({payload,...item.capture});
  };
  const completeStream = item => {
    if(!item.streamReady||item.capture)return;
    try{completeJSON(item,Buffer.concat([item.buffered,...item.chunks]),'CDP Network.streamResourceContent/dataReceived on the actual UI request');}
    catch(error){item.capture_error=String(error);item.reject(error);}
  };
  network.on('Network.responseReceived', async event => {
    const item=jsonRequests.get(event.requestId);if(!item)return;item.response=event.response;item.headers_at=event.timestamp;
    try{
      const stream=await network.send('Network.streamResourceContent',{requestId:event.requestId});
      item.buffered=Buffer.from(stream.bufferedData,'base64');item.streamReady=true;completeStream(item);
    }catch(error){item.stream_error=String(error);}
  });
  network.on('Network.dataReceived', event => {
    const item=jsonRequests.get(event.requestId);if(!item||!event.data)return;
    item.chunks.push(Buffer.from(event.data,'base64'));item.last_data_at=event.timestamp;completeStream(item);
  });
  network.on('Network.loadingFailed', event => {
    const item=jsonRequests.get(event.requestId);if(!item)return;
    item.failed_at=event.timestamp;item.failed_observed_ms=Date.now();item.failure=event.errorText;
    item.failure_navigation_intent=navigationIntent?{...navigationIntent}:null;
    if(event.errorText==='net::ERR_ABORTED'&&navigationIntent){
      item.abort_classification='Expected cancellation during an explicitly requested document navigation';
      item.reject(new Error('Observed request cancelled by explicit document navigation'));return;
    }
    if(event.errorText==='net::ERR_ABORTED'&&item.capture?.complete_body_proven){
      item.abort_classification='Exact-length valid JSON/status/release body observed before terminal inspector ERR_ABORTED; UI readiness checked separately';
    }else if(event.errorText==='net::ERR_ABORTED'){
      // A stream command reply may be queued behind the terminal event. Give that one observer
      // reply time to deliver actual buffered bytes; never retry the HTTP request or reuse old data.
      item.abortTimer=setTimeout(()=>{if(!item.capture)item.reject(new Error(`Browser request failed before complete body proof: ${event.errorText}`));},1000);
    }else item.reject(new Error(`Browser request failed before complete body proof: ${event.errorText}`));
  });
  network.on('Network.loadingFinished', async event => {
    const item=jsonRequests.get(event.requestId);if(!item)return;
    item.finished_at=event.timestamp;
    if(item.capture)return;
    try {
      const captured=await network.send('Network.getResponseBody',{requestId:event.requestId});
      const bytes=Buffer.from(captured.body,captured.base64Encoded?'base64':'utf8');
      completeJSON(item,bytes,'CDP Network.loadingFinished/getResponseBody on the actual UI request');
      assert.ok(item.capture,'Finished JSON response was not byte-complete');
    } catch(error){item.capture_error=String(error);item.reject(error);}
  });
  await network.send('Network.enable',{maxTotalBufferSize:32*1024*1024,maxResourceBufferSize:8*1024*1024});
  await network.send('Page.enable');
  const navigate = async (operation,url=null) => {
    assert.equal(navigationIntent,null);
    const intent={id:++navigationSerial,operation,target_url:url};navigationIntent=intent;
    try {
      if(operation==='goto')return await page.goto(url);
      if(operation==='back')return await page.goBack();
      if(operation==='reload')return await page.reload();
      throw Error('Unknown navigation intent');
    } finally { navigationIntent=null; }
  };
  const nextJSON = (suffix, predicate = () => true) => {
    const after=jsonSerial;
    const pending=(async()=>{
      const deadline=Date.now()+20000;
      while(Date.now()<deadline){
        const item=[...jsonRequests.values()].find(r=>r.serial>after&&new URL(r.url).pathname===prefix+suffix&&predicate(new URL(r.url).searchParams));
        if(item){
          let timeout;
          try {
            const result=await Promise.race([item.body,new Promise((_,reject)=>{timeout=setTimeout(()=>reject(new Error('Timed out capturing completed browser JSON response')),Math.max(1,deadline-Date.now()));})]);
            assert.equal(item.response?.status,200);const headers=Object.fromEntries(Object.entries(item.response.headers).map(([k,v])=>[k.toLowerCase(),v]));
            assert.equal(headers['x-public-snapshot-sha256'],snapshot);
            return {...result,url:item.url,request_id:item.id,capture:item.capture.method};
          }finally{clearTimeout(timeout);}
        }
        await new Promise(resolve=>setTimeout(resolve,25));
      }
      throw new Error(`UI request was not observed: ${suffix}`);
    })();void pending.catch(()=>{});return pending;
  };
  jsonObservers.set(page,nextJSON);
  const nextGraph = traversal => nextJSON('/graph', params=>!traversal||params.get('traversal')===traversal);
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === base.origin) return route.continue();
    external.push(url.origin); return route.abort('blockedbyclient');
  });
  page.on('request', r => requests.push(new URL(r.url()).pathname));
  page.on('requestfailed',r=>requestFailures.push({url:r.url(),error:r.failure()?.errorText,observed_at_ms:Date.now(),scenario:current,navigation_intent:navigationIntent?{...navigationIntent}:null}));
  page.on('response', r => responses.push(r)); page.on('pageerror', e => pageErrors.push(e.message));
  const check = async (id, run) => {
    assert.ok(planned.includes(id) && !record.scenarios.some(s => s.id === id), `Unplanned/repeated scenario: ${id}`);
    if (!selected.includes(id)) return;
    current = id; const started = Date.now();
    const details = await run(); record.scenarios.push({ id, result: 'PASS', elapsed_ms: Date.now() - started, details });
  };
    await check('full-atlas-entry-and-fit', async () => {
      const wait = responseFor(page, '/graph/full');
      await navigate('goto',`${base.href}?layout=atlas&tier=all&sup=1`); const response = await wait;
      assert.equal(response.headers()['x-public-snapshot-sha256'], snapshot);
      assert.equal(response.headers()['content-encoding'], 'gzip'); await noPaused(page);
      const metrics = await stableCamera(page); assertFrame(metrics);
      assert.equal(metrics.node_count, 16523, 'Full-map cases must use the complete actual node population');
      assert.equal(metrics.dpr, profile.dpr); return metrics;
    });
    await check('full-map-dashboard-tabs-and-repeat', async () => {
      const cycles=[]; for (let i=0;i<(profile.compact ? 1 : 3);i++) cycles.push(await dashboardCycle(page,i,{compact:profile.compact})); return cycles;
    });
    if (profile.compact) {
      await check('compact-microbe-card-and-fit', async () => {
        const hit=await selectMicrobe(page),pending=nextJSON('/entity/card',params=>params.get('idx')===String(hit.idx)||params.get('curie')==='NCBITaxon:239935');
        const pointer=await clickFocusedNode(page,`#${hit.idx}`);const identity=(await pending).payload;
        assert.equal(identity.found,true);assert.equal(identity.ambiguous,false);assert.equal(identity.cards.length,1);
        assert.equal(identity.cards[0].grounding,'NCBITaxon:239935');assert.ok(identity.cards[0].classes.includes('Microbe'));assert.equal(identity.cards[0].taxon_rank,null);
        await page.getByRole('link',{name:/NCBITaxon:239935/}).waitFor();
        const close=page.getByRole('button',{name:'close',exact:true}),card=close.locator('xpath=../..');const box=await card.boundingBox();
        const viewport=await page.evaluate(()=>({width:innerWidth,height:innerHeight}));
        assert.ok(box&&box.x>=-1&&box.y>=-1&&box.x+box.width<=viewport.width+1&&box.y+box.height<=viewport.height+1,'Compact entity card must fit viewport');
        if(shots){fs.mkdirSync(shots,{recursive:true});await page.screenshot({path:path.join(shots,`${path.basename(output,'.json')}-${profile.id}-identity.png`)});}
        await close.click();await card.waitFor({state:'hidden'});
        await page.getByRole('button',{name:'reset',exact:true}).click();await page.waitForFunction(()=>!new URL(location.href).searchParams.has('focus'));assertFrame(await stableCamera(page));
        return {grounding:identity.cards[0].grounding,taxon_rank:null,pointer,card_bounds:box,viewport,closed_and_reset:true};
      });
      await check('compact-controls-and-about', async () => {
        await page.getByRole('button',{name:'Show controls',exact:true}).click();
        await page.getByRole('navigation',{name:'Controls'}).waitFor();
        await page.getByRole('button',{name:'Close controls',exact:true}).click();
        await page.getByRole('button',{name:'About',exact:true}).click();
        await page.getByText('About BiomeTrail',{exact:true}).waitFor();
        assert.equal(await page.getByRole('button',{name:/^Ask a question/}).count(),0);
        await page.getByRole('button',{name:'Explore the graph →',exact:true}).click();
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
        await noPaused(page); return { horizontal_overflow: false, controls_and_about: 'usable' };
      });
    } else {
      await check('no-result-literal-and-short-search', async () => {
        for (const q of ['minerva-no-such-entity-20261108','%muciniphila%']) {
          const result=await search(page,q); assert.deepEqual(result.results,[]); await page.getByText('No node matches that.',{exact:true}).waitFor();
        }
        const count=requests.filter(x=>x===prefix+'/search').length;
        await page.getByRole('textbox',{name:'Search entities'}).fill('a'); await page.waitForTimeout(350);
        assert.equal(requests.filter(x=>x===prefix+'/search').length,count,'One-character search should remain local');
        await page.getByRole('textbox',{name:'Search entities'}).fill(''); await noPaused(page); return { queries: 2, short_query_network: 0 };
      });
      if(profile.id==='desktop') {
        await check('theme-roundtrip', async () => {
          const theme=()=>page.evaluate(()=>({name:document.documentElement.dataset.theme,
            background:getComputedStyle(document.getElementById('root').firstElementChild).backgroundColor}));
          const before=await theme();await page.getByRole('button',{name:/^(Light|Dark)$/}).click();
          await page.waitForFunction(previous=>document.documentElement.dataset.theme!==previous,before.name);
          const changed=await theme();assert.notEqual(changed.background,before.background);
          await page.getByRole('button',{name:/^(Light|Dark)$/}).click();await page.waitForFunction(previous=>document.documentElement.dataset.theme===previous,before.name);
          const restored=await theme();assert.deepEqual(restored,before);await noPaused(page);
          return {before,changed,restored};
        });
        await check('keyboard-search-escape', async () => {
          const result=await search(page,'muciniphila'),first=result.results[0];assert.equal(first.id,'NCBITaxon:239935');assert.equal(first.label,'Microbe');
          const row=page.getByRole('button',{name:/^a\. muciniphila Microbe/});await row.waitFor();
          const field=page.getByRole('textbox',{name:'Search entities'});await field.press('ArrowDown');await field.press('ArrowUp');await field.press('Enter');
          await page.waitForFunction(name=>new URL(location.href).searchParams.get('focus')===name,first.name);
          await stableCamera(page,{expectedFocus:`#${first.idx}`});await row.waitFor({state:'hidden'});
          await search(page,'muciniphila');await row.waitFor();await field.press('Escape');await row.waitFor({state:'hidden'});
          assert.equal(new URL(page.url()).searchParams.get('focus'),first.name,'Escape closes results without replacing selection');
          await field.fill('');await page.getByRole('button',{name:'reset',exact:true}).click();await page.waitForFunction(()=>!new URL(location.href).searchParams.has('focus'));assertFrame(await stableCamera(page));await noPaused(page);
          return {selected:first.name,grounding:first.id,keys:['ArrowDown','ArrowUp','Enter','Escape'],selection_preserved_on_escape:true};
        });
      }
      if (!profile.routing) {
        for (const [label, mode, fov] of viewModes) {
          await check(`view-tier-focus-reset:${mode}`, async () => {
            await page.getByRole('button',{name:label,exact:true}).click();
            let m=await stableCamera(page); assert.equal(m.camera.fov,fov); assertFrame(m);
            const tier=page.getByLabel(/^edge tier/); await openSection(page,'Filters',tier);
            await tier.selectOption('mechanistic'); let filtered=await stableCamera(page);
            assert.equal(filtered.camera.fov,fov); assert.equal(await page.getByRole('button',{name:label,exact:true}).getAttribute('aria-pressed'),'true'); assertFrame(filtered);
            await tier.selectOption('all'); await stableCamera(page);
            const hit=await selectMicrobe(page); const focused=await stableCamera(page,{expectedFocus:`#${hit.idx}`});
            assert.equal(focused.focus?.id,`#${hit.idx}`); assert.equal(focused.camera.fov,fov);
            assert.ok(focused.focus.diameter_fraction_shorter_canvas<=0.12+1/Math.min(focused.width,focused.height), JSON.stringify(focused.focus));
            assert.ok(Math.abs(focused.focus.center_ndc.x)<0.03 && Math.abs(focused.focus.center_ndc.y)<0.03,'Focus must target the drawn position');
            if(shots && mode==='blueprint') {
              fs.mkdirSync(shots,{recursive:true});
              await page.screenshot({path:path.join(shots,`${path.basename(output,'.json')}-${profile.id}-2d-focused.png`)});
            }
            await page.getByRole('button',{name:'reset',exact:true}).click();
            await page.waitForFunction(()=>!new URL(location.href).searchParams.has('focus'));
            const reset=await stableCamera(page); assert.equal(reset.focus,null); assert.equal(reset.camera.fov,mode==='atlas'?30:50); assertFrame(reset);
            if(shots && mode==='blueprint') await page.screenshot({path:path.join(shots,`${path.basename(output,'.json')}-${profile.id}-reset-fit.png`)});
            return { original:m, filtered, focused, reset };
          });
        }
        await check('zoom-controls-and-responsive-reset', async () => {
          await page.getByRole('button',{name:'Atlas',exact:true}).click();const original=await stableCamera(page);
          const distance=m=>Math.hypot(m.camera.position.x-m.camera.target.x,m.camera.position.y-m.camera.target.y,m.camera.position.z-m.camera.target.z);
          await page.getByTitle('Zoom in',{exact:true}).click();const closer=await stableCamera(page);assert.ok(distance(closer)<distance(original));
          await page.getByTitle('Zoom out',{exact:true}).click();const farther=await stableCamera(page);assert.ok(distance(farther)>distance(closer));
          await page.getByRole('button',{name:'reset',exact:true}).click();assertFrame(await stableCamera(page),'after zoom reset');
          const resized={width:Math.max(700,profile.width-240),height:Math.max(700,profile.height-180)};
          await page.setViewportSize(resized); const resizedMetrics=await stableCamera(page);assertFrame(resizedMetrics,'after viewport resize');
          await page.getByRole('button',{name:'Hide controls',exact:true}).click();const hidden=await stableCamera(page);assertFrame(hidden,'after hiding controls');
          await page.getByRole('button',{name:'Show controls',exact:true}).click();assertFrame(await stableCamera(page),'after showing controls');
          await page.setViewportSize({width:profile.width,height:profile.height});assertFrame(await stableCamera(page),'after restoring viewport');
          return { original_distance:distance(original),zoom_in_distance:distance(closer),zoom_out_distance:distance(farther),resized:resizedMetrics,sidebar_hidden:hidden };
        });
      }
      await check('exact-identity-ego-clear-overview', async () => {
        await page.getByRole('button',{name:'Atlas',exact:true}).click();
        const hit=await selectMicrobe(page); await stableCamera(page,{expectedFocus:`#${hit.idx}`});
        const response=await context.request.get(base.origin+prefix+'/entity/card?curie=NCBITaxon%3A239935');assert.equal(response.status(),200);const identity=await response.json();
        assert.equal(identity.found,true);assert.equal(identity.ambiguous,false);assert.equal(identity.cards[0].grounding,'NCBITaxon:239935');assert.ok(identity.cards[0].classes.includes('Microbe'));assert.equal(identity.cards[0].taxon_rank,null);
        const egoButton=page.getByRole('button',{name:'Entity Focus',exact:true});await openSection(page,'View',egoButton);await egoButton.click();
        await page.getByText('Pick a starting entity',{exact:true}).waitFor();
        const result=await search(page,'muciniphila');assert.ok(result.results.some(x=>x.idx===hit.idx));
        const waiting=nextJSON('/graph/ego',params=>params.get('ids_json')===JSON.stringify(['a. muciniphila']));await page.getByRole('button',{name:/^a\. muciniphila Microbe/}).click();const ego=(await waiting).payload;
        assert.equal(ego.meta.unresolved.length,0);assert.ok(ego.nodes.length>0&&ego.links.length>0&&ego.links.length<=1500);assert.equal(ego.meta.truncated,true);
        await page.getByRole('combobox',{name:'Atlas connections',exact:true}).selectOption('all');
        const bounded=await stableCamera(page);assert.equal(bounded.node_count,ego.nodes.length);
        await page.getByRole('button',{name:'clear all',exact:true}).click();await page.getByText('Pick a starting entity',{exact:true}).waitFor();
        await page.getByRole('button',{name:'Overview',exact:true}).click();const overview=await stableCamera(page);assert.equal(overview.node_count,16523);assertFrame(overview);
        return { identity:{grounding:identity.cards[0].grounding,taxon_rank:null},ego:{nodes:ego.nodes.length,links:ego.links.length,truncated:ego.meta.truncated},overview_nodes:overview.node_count };
      });
      await check('named-chain-selection-and-overview', async () => {
        const button=page.getByRole('button',{name:'Causal Path',exact:true});await openSection(page,'View',button);
        const first=nextGraph();await button.click();await first;
        const selector=page.getByLabel(/^or walk a named chain/);await selector.waitFor();
        const options=await selector.locator('option').evaluateAll(nodes=>nodes.map(n=>({value:n.value,label:n.textContent})));
        const current=await selector.inputValue(),choice=options.find(o=>o.value&&o.value!==current);assert.ok(choice,'Need an actual alternate named-chain option');
        const pending=nextGraph(choice.value);
        await selector.selectOption(choice.value);const captured=await pending,payload=captured.payload;
        assert.ok(Array.isArray(payload.nodes)&&Array.isArray(payload.links)&&payload.links.length<=5000);
        let rendered;
        if(payload.nodes.length){rendered=await stableCamera(page);assert.equal(rendered.node_count,payload.nodes.length);assertFrame(rendered);}
        else{await page.getByText('No edges — and that is the expected result',{exact:true}).waitFor();rendered={honest_empty_notice:true};}
        await page.getByRole('button',{name:'Overview',exact:true}).click();await page.getByRole('button',{name:'reset',exact:true}).click();const overview=await stableCamera(page);assert.equal(overview.node_count,16523);assertFrame(overview);
        return {available_options:options,selected:choice.value,nodes:payload.nodes.length,links:payload.links.length,
          actual_browser_response:{url:captured.url,request_id:captured.request_id,bytes:captured.bytes,sha256:captured.sha256,capture:captured.capture},rendered,returned_to_overview:true};
      });
      if(profile.id==='desktop') await check('real-local-causal-path-and-group-framing', async () => {
        const hit=await selectMicrobe(page);await stableCamera(page,{expectedFocus:`#${hit.idx}`});
        const causal=page.getByRole('button',{name:'Causal Path',exact:true});await openSection(page,'View',causal);
        const pending=nextGraph();await causal.click();await pending;
        await page.getByLabel(/^route/).selectOption('shortest');await page.getByLabel(/^max hops/).selectOption('1');
        await page.getByLabel('from',{exact:true}).fill('a. muciniphila');await page.getByLabel('to',{exact:true}).fill('acetate');
        await page.getByText(/^1 hop\s*·\s*[1-9][0-9,]* routes?$/).waitFor();
        const group=await stableCamera(page,{expectedGroup:true});assert.ok(group.group.count>=2);assert.equal(group.group.center_clip_count,0);
        assert.ok(group.group.ids.includes(`#${hit.idx}`),'Path must include the selected real microbe');
        const before=group;
        await page.setViewportSize({width:1440,height:900});const resized=await stableCamera(page,{expectedGroup:true});assert.equal(resized.group.center_clip_count,0);
        await page.setViewportSize({width:profile.width,height:profile.height});await stableCamera(page,{expectedGroup:true});
        await page.getByRole('button',{name:'clear path',exact:true}).click();assert.equal(await page.getByLabel('from',{exact:true}).inputValue(),'');assert.equal(await page.getByLabel('to',{exact:true}).inputValue(),'');
        await page.getByRole('button',{name:'Overview',exact:true}).click();await page.getByRole('button',{name:'reset',exact:true}).click();assertFrame(await stableCamera(page));
        return {from:'a. muciniphila',to:'acetate',hops:1,mode:'shortest',before,resized,claim:'Connectivity of the actual display graph only; no biological causal-validation claim.'};
      });
    }
    await check('direct-links-history-reload-and-ask-exclusion', async () => {
      const first=new URL(base);first.search='layout=atlas&tier=all&sup=1&panel=ask&ask=1';
      await navigate('goto',first.href);await noPaused(page);await page.waitForFunction(()=>!new URL(location.href).searchParams.has('ask')&&new URL(location.href).searchParams.get('panel')!=='ask');
      const accepted=page.url(); const second=new URL(base);second.search='layout=atlas&tier=all&sup=1&panel=about';
      await navigate('goto',second.href);await page.getByText('About BiomeTrail',{exact:true}).waitFor();
      await navigate('back');await noPaused(page);assert.equal(page.url(),accepted);
      await navigate('reload');await noPaused(page);assert.equal(new URL(page.url()).pathname,base.pathname);
      const result=await search(page,'muciniphila');assert.ok(result.results.some(r=>r.name==='a. muciniphila'&&r.label==='Microbe'));
      assert.equal(requests.filter(x=>x.startsWith(prefix+'/ask')).length,0);assert.equal(requests.filter(x=>x.includes('/QueryPanel-')).length,0);
      return { back_url:accepted,subsequent_search_results:result.results.length,ask_requests:0,query_panel_requests:0 };
    });
    await check('network-release-and-layout-boundaries', async () => {
      assert.deepEqual(pageErrors,[]);assert.deepEqual(external,[]);
      assert.deepEqual(navigations.filter(n=>n.url.startsWith(base.origin)&&!n.intent),[],'Unplanned main-frame navigation/reload');
      for(const id of new Set(navigations.filter(n=>n.intent).map(n=>n.intent.id)))
        assert.equal(navigations.filter(n=>n.intent?.id===id).length,1,'One explicit navigation must not conceal an extra document reload');
      assert.deepEqual(responses.filter(r=>r.status()>=400).map(r=>({status:r.status(),path:new URL(r.url()).pathname})),[]);
      const assets=[...new Set(requests.filter(x=>x.includes('/assets/')))];
      const dashboardRequired=selected.includes('full-map-dashboard-tabs-and-repeat');
      assert.ok(assets.length>=(dashboardRequired?3:2)&&assets.every(x=>x.startsWith(base.pathname+'assets/')));
      const data=responses.filter(r=>r.status()===200&&(new URL(r.url()).pathname.startsWith(prefix+'/')||new URL(r.url()).pathname.includes('/assets/'))&&!new URL(r.url()).pathname.endsWith('/healthz'));
      assert.ok(data.length>0&&data.every(r=>r.headers()['x-public-snapshot-sha256']===snapshot));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflows horizontally');
      return { assets,lazy_dashboard_required:dashboardRequired,release_headers_checked:data.length,unexpected_http_errors:0,page_errors:0,external_origins:0 };
    });
    assert.equal(record.scenarios.length, record.planned.length, 'Every selected declared scenario must execute');
    record.result='PASS';
  } catch(error) {
    record.result='FAIL';record.failure={scenario:current,message:String(error),url:page?.url()??null,camera_stage:error.camera_stage??null,camera_frame:error.camera_frame??null,
      page_errors:pageErrors,responses:responses.slice(-15).map(r=>({status:r.status(),url:r.url()}))};
  } finally {
    const releaseResponses=responses.filter(r=>r.status()===200&&(new URL(r.url()).pathname.startsWith(prefix+'/')||new URL(r.url()).pathname.includes('/assets/'))&&!new URL(r.url()).pathname.endsWith('/healthz'));
    record.page_network_observations={scope:'This run only; direct context.request checks are reported in their scenarios, not page network events.',
      ask_requests:requests.filter(x=>x.startsWith(prefix+'/ask')).length,query_panel_requests:requests.filter(x=>x.includes('/QueryPanel-')).length,
      page_errors:pageErrors,external_origins:external,
      main_frame_navigations:navigations,request_failures:requestFailures,
      json_response_captures:[...jsonRequests.values()].map(r=>({request_id:r.id,url:r.url,status:r.response?.status??null,
        method:r.capture?.method??null,duration_ms:r.finished_at!=null?(r.finished_at-r.started)*1000:null,
        failure:r.failure??null,failure_after_ms:r.failed_at!=null?(r.failed_at-r.started)*1000:null,
        failure_navigation_intent:r.failure_navigation_intent??null,
        abort_classification:r.abort_classification??null,stream_error:r.stream_error??null,
        ...(r.capture??{}),...(r.capture_error?{capture_error:r.capture_error}:{})})),
      unexpected_http:responses.filter(r=>r.status()>=400).map(r=>({status:r.status(),path:new URL(r.url()).pathname})),
      release_headers_observed:releaseResponses.length,
      release_mismatches:releaseResponses.filter(r=>r.headers()['x-public-snapshot-sha256']!==snapshot).map(r=>new URL(r.url()).pathname)};
    try {
      if(record.result==='PASS')await noPaused(page);
      const net=record.page_network_observations;
      assert.ok(requests.length>0&&releaseResponses.length>0,'Page network telemetry is required');
      assert.equal(net.ask_requests,0);assert.equal(net.query_panel_requests,0);
      assert.deepEqual(net.page_errors,[]);assert.deepEqual(net.external_origins,[]);
      assert.deepEqual(net.unexpected_http,[]);assert.deepEqual(net.release_mismatches,[]);
      assert.deepEqual([...jsonRequests.values()].filter(r=>r.failure&&!r.abort_classification).map(r=>({request_id:r.id,url:r.url,error:r.failure})),[],'Unexplained JSON transport failure');
      const unexplained=requestFailures.filter(f=>!f.navigation_intent&&!([...jsonRequests.values()].some(r=>r.url===f.url&&r.abort_classification&&Math.abs(r.failed_observed_ms-f.observed_at_ms)<200)));
      assert.deepEqual(unexplained,[],'Unexplained page request failure');
      assert.deepEqual(navigations.filter(n=>n.url.startsWith(base.origin)&&!n.intent),[],'Unplanned main-frame navigation/reload');
      for(const id of new Set(navigations.filter(n=>n.intent).map(n=>n.intent.id)))
        assert.equal(navigations.filter(n=>n.intent?.id===id).length,1,'Unexpected extra document reload');
      record.network_invariants={result:'PASS',mandatory_for_every_selected_run:true};
      record.ui_ready_at_end=record.result==='PASS';
    } catch(error) {
      record.result='FAIL';record.network_invariants={result:'FAIL',mandatory_for_every_selected_run:true,error:String(error)};
    }
    if(shots&&page){fs.mkdirSync(shots,{recursive:true});await page.screenshot({path:path.join(shots,`${path.basename(output,'.json')}-${profile.id}-${record.result.toLowerCase()}.png`)}).catch(()=>{});}
    for(const item of jsonRequests.values())clearTimeout(item.abortTimer);
    try{if(context)await context.close();}catch(error){record.cleanup_error=String(error);record.result='FAIL';}
    finally{report.profiles.push(record);}
  }
}
try { for(const profile of profiles) await runProfile(profile); report.result=report.profiles.length===profiles.length&&report.profiles.every(x=>x.result==='PASS')?'PASS':'FAIL'; }
catch(error){report.result='FAIL';report.setup_or_driver_error=String(error);}
finally {
  try{await browser.close();}catch(error){report.result='FAIL';report.disconnect_error=String(error);}
  fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n',{flag:'wx'});
  console.log(JSON.stringify({result:report.result,output,profiles:report.profiles.map(p=>({id:p.profile.id,result:p.result,completed:p.scenarios.length,failure:p.failure?.scenario}))}));
}
if(report.result!=='PASS')process.exitCode=1;
