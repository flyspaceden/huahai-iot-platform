#!/usr/bin/env node
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';

const require = createRequire(new URL('../../admin-web/package.json', import.meta.url));
const { JSDOM } = require('jsdom');
const html = readFileSync(new URL('index.html', import.meta.url), 'utf8');
const js = readFileSync(new URL('app.js', import.meta.url), 'utf8').replace(/^import .*;\n/, '');
const dom = new JSDOM(html, { url: 'http://127.0.0.1/', runScripts: 'outside-only', pretendToBeVisual: true });
const { window } = dom;
const intervalCallbacks = [];
window.matchMedia = () => ({ matches: false });
window.setInterval = callback => { intervalCallbacks.push(callback); return intervalCallbacks.length; };
window.fetch = async () => ({ ok: false, status: 503 });
window.ResizeObserver = class { observe() {} disconnect() {} };
window.requestAnimationFrame = callback => callback();
vm.runInContext(js, dom.getInternalVMContext(), { filename: 'app.js' });
const run = source => vm.runInContext(source, dom.getInternalVMContext());
const codes = [41101,41102,41105,41107,41201,41202,41206,41207,41301,41302,41303,41304];
const records = codes.map((code, index) => ({ code, value: index + 1, unit: 'unit', freshness: 'FRESH', expected_interval_seconds: 300, age_seconds: 0 }));
window.testRecords = records;
run(`liveLatestBySite.set('huizhou', new Map(window.testRecords.map(record => [record.code, record])));
liveSeriesBySite.set('huizhou', new Map(window.testRecords.map(record => [record.code, [{value:record.value-1}, {value:record.value}]])));
applyLiveMetrics('huizhou'); renderSite('huizhou');`);
assert.equal(window.document.querySelectorAll('#siteSelect option[value="huizhou"]').length, 1);
assert.equal(window.document.querySelectorAll('.map-marker[data-site="huizhou"]').length, 1);
assert.equal(run('sites.huizhou.metrics.length'), 12);
assert.equal(run('sites.huizhou.connectedCapabilities.length'), 4);
assert.equal(run('sites.huizhou.connectedCapabilities.includes("image")'), false);
assert.equal(run('sites.huizhou.connectedCapabilities.includes("sonar")'), false);
assert.equal(window.document.querySelectorAll('#metricCards article').length, 3);
assert.match(window.document.querySelector('#metricPageLabel').textContent, /1\/4.*12/);
const observed = new Set();
for (let page = 0; page < 4; page += 1) {
  assert.equal(window.document.querySelectorAll('#trendLines .trend-line').length, 3);
  for (const element of window.document.querySelectorAll('#metricCards article')) observed.add(element.dataset.metricKey);
  window.document.querySelector('#metricNext').click();
}
assert.equal(observed.size, 12, 'all 12 readings reachable across four pages');
window.document.querySelector('#metricNext').click();
assert.equal(run('metricPage'), 1);
run(`applyLiveMetrics('huizhou'); renderSite('huizhou', false);`);
assert.equal(run('metricPage'), 1, 'live refresh does not reset selected page');
run(`renderSite('guilin'); renderSite('huizhou');`);
assert.equal(run('metricPage'), 0, 'station switch resets page');
run('metricRotationAfter = 0');
intervalCallbacks.at(-1)();
assert.equal(run('metricPage'), 1, 'automatic rotation advances page');
window.document.querySelector('#metricRotation').click();
run('metricRotationAfter = 0');
intervalCallbacks.at(-1)();
assert.equal(run('metricPage'), 1, 'paused rotation stays on page');
run(`sites.huizhou.metrics = sites.huizhou.metrics.slice(0, 4); metricPage = 3; renderMetrics(sites.huizhou);`);
assert.equal(run('metricPage'), 1, 'shrinking data clamps page');
assert.equal(window.document.querySelectorAll('#metricCards article').length, 1);
run(`sites.huizhou.metrics = []; renderMetrics(sites.huizhou);`);
assert.equal(window.document.querySelector('#metricPager').hidden, true);
// Eight persisted categories augment, rather than overwrite, original readings.
window.testCaps = ['soil','water','feed','air','climate','sonar','image','remote'].map(category => ({
  category,label:category,observed_at:new Date().toISOString(),interval_seconds:300,
  source_type:'TEST_GENERATOR',data_truth:'TEST_ONLY',scenario_only:true,summary:'联调示例',
  fields:[{key:`demo.${category}.sample`,label:`${category}扩展值`,unit:'%',value:42}],
  ...(category === 'image' ? {preview:{kind:'image_grid',values:[0.1,0.5,0.9]}} : {}),
}));
window.testCaps[3].fields.push({key:'protocol.41101',label:'空气温度',unit:'℃',protocol_code:41101,value:null});
run(`sites.huizhou.demoCapabilities = validatedCapabilities(window.testCaps); applyLiveMetrics('huizhou'); renderSite('huizhou');`);
assert.equal(run('sites.huizhou.connectedCapabilities.length'), 8);
assert.equal(window.document.querySelectorAll('#continuousCapabilities button').length, 8);
for (const button of window.document.querySelectorAll('#continuousCapabilities button')) {
  button.click();
  assert(window.document.querySelectorAll('#metricCards article').length > 0);
}
window.document.querySelector('[aria-label="查看图像联调记录"]').click();
assert.equal(window.document.querySelectorAll('#trendLines rect').length, 3);
assert.match(window.document.querySelector('#trendHeadingHint').textContent, /非现场/);
window.document.querySelector('[aria-label="查看空气联调记录"]').click();
assert(window.document.querySelector('#metricCards [data-metric-key="live-41101"]'));
assert.equal(run('sites.huizhou.metrics.find(item=>item.code===41101).value'), records[0].value);
window.document.querySelector('#metricShowAll').click();
assert.equal(run('selectedCapability'), null);
run(`renderSite('guilin');`);
assert.equal(window.document.querySelectorAll('#continuousCapabilities button').length, 0);
window.testCaps[0].source_type = 'DEVICE';
assert.equal(run('validatedCapabilities(window.testCaps).length'), 7);
window.close();

// Exercise the actual client: >12 existing Wuhan metrics must fetch every
// trend group without exceeding the API's 12-code request limit.
const clientCode = readFileSync(new URL('huahai-dashboard-client.js', import.meta.url), 'utf8').replace('export class ', 'class ');
const requests = [];
let snapshot;
const clientContext = vm.createContext({
  URL, URLSearchParams, AbortController, Date,
  window: { setTimeout: () => 1, clearTimeout() {}, location: { origin: 'http://localhost' } },
  WebSocket: class { close() {} },
  fetch: async path => {
    const url = new URL(path, 'http://localhost');
    requests.push(url);
    let data = [];
    if (url.pathname.endsWith('/latest')) data = Array.from({length:19}, (_,i) => ({code:41100+i}));
    if (url.pathname.endsWith('/series')) data = url.searchParams.get('codes').split(',').map(code => ({code:Number(code),value:1}));
    return {ok:true,json:async()=>data};
  },
  capture: value => {snapshot=value;},
});
await vm.runInContext(`${clientCode}; new HuahaiDashboardClient({stationId:'aquaculture_station_01', onSnapshot:capture}).start()`, clientContext);
assert.equal(snapshot.trends.length, 19);
assert.equal(requests.filter(url => url.pathname.endsWith('/series')).length, 2);
assert(requests.filter(url => url.pathname.endsWith('/series')).every(url => url.searchParams.get('codes').split(',').length <= 12));
console.log('PASS: pagination, live refresh stability, rotation, Huizhou mapping, all-metric history batching');
