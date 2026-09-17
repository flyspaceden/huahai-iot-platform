#!/usr/bin/env node

// Browser-free contract checks for the channel-first dashboard path.  All
// requests are fake/local; this script never contacts the deployed service.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import vm from "node:vm";
import { HuahaiDashboardClient } from "./huahai-dashboard-client.js";

const channel = (id, point, value, observedAt = 1_800_000_000_000) => ({
  gateway_id: "gateway-1",
  channel_id: id,
  channel_key: "temperature",
  asset_id: `probe-${id}`,
  point_id: `point-${id}`,
  point_label: point,
  metric_code: 41301,
  metric_name: "土壤温度",
  unit: "℃",
  value,
  observed_at_ms: observedAt,
  quality: "GOOD",
  source_type: "DEVICE",
  config_epoch: 1,
  config_revision: 1,
  binding_revision: 1,
  interval_seconds: 30,
});
const channelRead = {
  station_id: "aquaculture_station_01",
  latest: [channel("temperature-a", "一号棚", 28.2), channel("temperature-b", "二号棚", 29.1)],
  trends: [
    channel("temperature-a", "一号棚", 27.9, 1_799_999_940_000),
    channel("temperature-a", "一号棚", 28.2),
    channel("temperature-b", "二号棚", 28.8, 1_799_999_940_000),
    channel("temperature-b", "二号棚", 29.1),
  ],
  active_v2_nodes: ["crop-node-1"],
};
const clientChannelRead = { ...channelRead, station_id: "crop_station_01" };

async function verifyClient() {
  const timers = new Map();
  const requests = [];
  const deltas = [];
  const errors = [];
  let timerId = 0;
  globalThis.window = {
    location: { origin: "https://huahainongke.com" },
    setTimeout(callback, ms) {
      const id = ++timerId;
      timers.set(id, { callback, ms });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  globalThis.WebSocket = class { close() {} };
  globalThis.fetch = async (url) => {
    const path = String(url);
    requests.push(path);
    if (path.endsWith("/channels")) return { ok: true, json: async () => clientChannelRead };
    if (path.endsWith("/metrics")) return { ok: true, json: async () => [{ code: 41301, storage: ["tdengine"] }] };
    if (path.endsWith("/stations")) return { ok: true, json: async () => [] };
    if (path.endsWith("/latest")) return { ok: true, json: async () => [] };
    if (path.endsWith("/inspections") || path.endsWith("/decision-advice")) {
      return { ok: true, json: async () => [] };
    }
    throw new Error(`unexpected request ${path}`);
  };
  const client = new HuahaiDashboardClient({
    stationId: "crop_station_01",
    onDelta: (event) => deltas.push(event),
    onError: (error) => errors.push(error),
  });
  await client.start();
  assert.equal(client.channelMode, true);
  assert(requests.some((path) => path.endsWith("/channels")));
  assert(requests.some((path) => path.endsWith("/latest")));
  assert(!requests.some((path) => path.endsWith("/series")));
  assert.equal([...timers.values()].filter((timer) => timer.ms === 30_000).length, 1);
  const timer = [...timers.entries()].find(([, item]) => item.ms === 30_000);
  timers.delete(timer[0]);
  await timer[1].callback();
  assert.equal(deltas.at(-1).event, "channels.snapshot");
  assert.equal(errors.length, 0);
  client.stop();
  assert.equal(timers.size, 0);

  // Installing the v2 route globally must not hide a still-v1 station.
  globalThis.fetch = async (url) => ({ ok: true, json: async () => String(url).endsWith('/channels')
    ? { station_id: 'legacy_station', latest: [], trends: [], active_v2_nodes: [] } : [] });
  const legacy = new HuahaiDashboardClient({ stationId: 'legacy_station', onSnapshot() {} });
  await legacy.start();
  assert.equal(legacy.channelMode, false);
  legacy.stop();
}

async function verifyDashboardDom() {
  const require = createRequire(new URL("../../admin-web/package.json", import.meta.url));
  const { JSDOM } = require("jsdom");
  const dom = new JSDOM(readFileSync(new URL("./index.html", import.meta.url), "utf8"), {
    url: "https://huahainongke.com/screen-api/?source=api",
    runScripts: "outside-only",
    pretendToBeVisual: true,
  });
  const { window } = dom;
  const instances = [];
  const dashboardChannelRead = {
    ...channelRead,
    latest: [channel("temperature-a", "一号棚", 28.2, Date.now()), channel("temperature-b", "二号棚", 29.1, Date.now())],
    trends: [
      channel("temperature-a", "一号棚", 27.9, Date.now() - 60_000),
      channel("temperature-a", "一号棚", 28.2, Date.now()),
      channel("temperature-b", "二号棚", 28.8, Date.now() - 60_000),
      channel("temperature-b", "二号棚", 29.1, Date.now()),
    ],
  };
  window.matchMedia = () => ({ matches: false });
  window.setInterval = () => 1;
  window.clearInterval = () => {};
  window.ResizeObserver = class { observe() {} disconnect() {} };
  window.requestAnimationFrame = (callback) => callback();
  window.fetch = async () => ({ ok: false, status: 503 });
  window.HuahaiDashboardClient = class {
    constructor(options) { this.options = options; instances.push(this); }
    async start() {
      this.options.onSnapshot({
        metrics: [{ code: 41301, name: "土壤温度", unit: "℃", storage: ["tdengine"] }],
        stations: [{
          station_id: "aquaculture_station_01",
          name: "双棚试验基地",
          station_type: "CROP",
          status: "ACTIVE",
          active_gateways: 1,
          last_seen_at: new Date().toISOString(),
          source_type: "DEVICE",
          data_truth: "FIELD_UNVERIFIED",
          field_telemetry_verified: false,
        }],
        latest: [],
        trends: [],
        channelRead: dashboardChannelRead,
        inspections: [],
        inspectionsAvailable: true,
        advice: [],
        adviceAvailable: true,
      });
    }
    stop() {}
  };
  const code = readFileSync(new URL("./app.js", import.meta.url), "utf8")
    .replace(/^import .*;\n/gm, "");
  vm.runInContext(code, dom.getInternalVMContext(), { filename: "app.js" });
  await Promise.resolve();
  await Promise.resolve();
  const text = window.document.querySelector("#metricCards").textContent;
  assert.match(text, /一号棚/);
  assert.match(text, /二号棚/);
  assert.match(text, /28\.2/);
  assert.match(text, /29\.1/);
  assert.equal(window.document.querySelectorAll("#metricCards .metric-card").length, 2);
  assert.equal(window.document.querySelector("#metricCards .metric-card").dataset.metricKey, "channel-gateway-1:temperature-a");
  assert.equal(window.document.querySelector("#metricsFreshness").textContent, "数据新鲜");
  vm.runInContext(`liveLatestBySite.set("crop", new Map([
    ["active", {node_id:"crop-node-1", code:41301}],
    ["legacy", {node_id:"legacy-node", code:41301}],
  ])); clearLegacyCurrentForActiveNodes("crop", ["crop-node-1"]);`, dom.getInternalVMContext());
  assert.equal(window.eval("liveLatestBySite.get('crop').has('active')"), false);
  assert.equal(window.eval("liveLatestBySite.get('crop').has('legacy')"), true);

  const shared = [channel('shared', '盒子一', 25, Date.now()),
    { ...channel('shared', '盒子二', 26, Date.now()), gateway_id: 'gateway-2' }];
  vm.runInContext(`applyLiveChannelSnapshot('aquaculture', ${JSON.stringify({ ...dashboardChannelRead, latest: shared, trends: shared })});`, dom.getInternalVMContext());
  assert.equal(window.eval("sites.aquaculture.metrics.length"), 2);
  assert.equal(window.eval("new Set(sites.aquaculture.metrics.map(m => m.key)).size"), 2);
  // Keep another, unmigrated gateway's measurements at the same station.
  vm.runInContext(`liveLatestBySite.set('aquaculture', new Map([[41101, {node_id:'legacy-node', code:41101,
    value:24, age_seconds:0, freshness:'FRESH', quality:'GOOD', source_type:'DEVICE'}]]));
    applyLiveMetrics('aquaculture');`, dom.getInternalVMContext());
  assert.equal(window.eval("sites.aquaculture.metrics.length"), 3);
  assert.equal(window.eval("sites.aquaculture.metrics.find(m => m.key === 'live-41101').value"), 24);
  // Restore the original scenario for the stale-state assertion below.
  vm.runInContext(`liveLatestBySite.set('aquaculture', new Map()); applyLiveChannelSnapshot('aquaculture', ${JSON.stringify(dashboardChannelRead)}); renderSite('aquaculture', false);`, dom.getInternalVMContext());

  // A 503 keeps the already-rendered values and age text, while marking rows
  // unavailable. It must not synthesize a legacy/demo replacement.
  vm.runInContext('handleLiveError(new Error("channel read unavailable"), {channel:"rest"})', dom.getInternalVMContext());
  const stale = window.document.querySelector("#metricCards").textContent;
  assert.match(stale, /28\.2/);
  assert.match(stale, /29\.1/);
  assert.match(stale, /数据暂不可用/);
  assert.doesNotMatch(stale, /更新时间未知/);
  assert.match(window.document.querySelector("#selectedBaseUpdated").textContent, /最近观测/);
  assert(instances.length >= 1);
  window.close();
}

await verifyClient();
await verifyDashboardDom();
console.log("CHANNEL_READ_OK: stored channel RPC preference, same-code distinct cards, channel trends, explicit 503 stale state, and legacy compatibility probe");
