import { HuahaiDashboardClient } from "./huahai-dashboard-client.js?v=20260917-channel-read";

const LIVE_REFRESH_SECONDS = 30;

let metricRegistryCount = 48;
const PREVIEW_ACCELERATION = 60;
const PREVIEW_SCHEDULER_TICK_MS = 250;
const VECTOR_MAP_WIDTH = 800;
const VECTOR_MAP_HEIGHT = 604;
const VECTOR_MAP_PADDING = 26;
const sourceMode = new URLSearchParams(window.location.search).get("source");
const productionDashboardHost = ["huahainongke.com", "www.huahainongke.com"].includes(window.location.hostname);
const apiDataModeRequested = productionDashboardHost
  || sourceMode === "api"
  || window.location.pathname.startsWith("/screen-api/");

const apiStationSiteKeys = {
  aquaculture_station_01: "aquaculture",
  crop_station_01: "crop",
  livestock_station_01: "livestock",
  poultry_station_01: "poultry",
  mixed_station_01: "mixed",
  yangjiang_station_01: "yangjiang",
  maoming_station_01: "maoming",
  guizhou_station_01: "guizhou",
  guilin_station_01: "guilin",
  huizhou_station_01: "huizhou",
};
const siteApiStationIds = Object.fromEntries(
  Object.entries(apiStationSiteKeys).map(([stationId, siteKey]) => [siteKey, stationId]),
);
const liveMetricPriorities = Object.freeze({
  aquaculture: [41206, 41201, 41202],
  crop: [41302, 41301, 41105],
  livestock: [42203, 42216, 41102],
  poultry: [42301, 42310, 41102],
  mixed: [41206, 41302, 41101],
  yangjiang: [41206, 41201, 41202],
  maoming: [41302, 41301, 41105],
  guizhou: [41101, 41102, 41302],
  guilin: [41201, 41302, 41102],
  huizhou: [41201, 41302, 41102],
});
const liveMetricColors = Object.freeze(["var(--seedling)", "var(--water-vein)", "var(--grain-gold)"]);
const liveFreshnessLabels = Object.freeze({
  FRESH: "数据新鲜",
  DELAYED: "数据延迟",
  STALE: "数据过期",
  FUTURE: "时间异常",
  EVENT: "事件数据",
});

const siteCoordinates = {
  poultry: [75.9898, 39.4704],
  crop: [112.9388, 28.2282],
  livestock: [113.08, 28.37],
  aquaculture: [114.3055, 30.5928],
  mixed: [113.3841, 22.9350],
  yangjiang: [111.9826, 21.8579],
  maoming: [110.9255, 21.6627],
  guizhou: [106.6302, 26.6470],
  guilin: [110.2902, 25.2736],
  huizhou: [114.4162, 23.1115],
};

const capabilityCatalog = Object.freeze([
  { key: "soil", icon: "土", label: "土壤", detail: "温度 · 水分 · EC · pH" },
  { key: "water", icon: "水", label: "水体", detail: "溶氧 · 氨氮 · 浊度" },
  { key: "feed", icon: "料", label: "饲料", detail: "料位 · 重量 · 水分" },
  { key: "air", icon: "气", label: "空气", detail: "温湿度 · CO₂ · 氨气" },
  { key: "climate", icon: "候", label: "气候", detail: "风雨 · 光照 · 气压" },
  { key: "sonar", icon: "声", label: "声纳", detail: "密度 · 数量 · 游速" },
  { key: "image", icon: "像", label: "图像", detail: "长势 · 行为 · 病斑" },
  { key: "remote", icon: "遥", label: "遥感", detail: "覆盖 · 长势 · 热异常" },
]);

const recordCatalog = Object.freeze(["病毒病菌", "动物 DNA", "植物 DNA", "无抗", "药残"]);

const metricLabels = Object.freeze({
  41201: "水温",
  41202: "pH",
  41206: "溶解氧",
  41207: "氨氮",
  41208: "亚硝酸盐",
});

const qualityLabels = Object.freeze({
  GOOD: "数据正常",
  SUSPECT: "数据可疑",
  BAD: "数据异常",
  MISSING: "数据缺失",
});

const inspectionTypeLabels = Object.freeze({
  VIRUS_BACTERIA: "病毒病菌",
  DNA: "DNA",
  ANTIBIOTIC_FREE: "无抗检测",
  DRUG_RESIDUE: "药物残留",
  FEED: "饲料检测",
  OTHER: "其他检测",
});

const inspectionStatusLabels = Object.freeze({
  PENDING: "待出报告",
  PASS: "通过",
  FAIL: "不通过",
  INCONCLUSIVE: "结果不确定",
  CANCELLED: "已取消",
});

const sites = {
  aquaculture: {
    name: "武汉水产养殖基地",
    shortName: "武汉 · 水产",
    type: "水产养殖",
    location: "湖北 · 武汉",
    state: "online",
    stateLabel: "已接入",
    summary: "水质指标已进入当前基地档案。",
    updated: "最近观测 2 分钟前",
    gateways: 1,
    connectedCapabilities: ["water"],
    metrics: [
      {
        key: "do",
        code: 41206,
        label: "溶解氧",
        value: 6.82,
        digits: 2,
        unit: "mg/L",
        observed: "2分钟前",
        displayInterval: "5分钟",
        displayIntervalMinutes: 5,
        freshness: "数据新鲜",
        color: "var(--seedling)",
        previewValues: [6.82, 6.79, 6.86, 6.91, 6.88, 6.84],
        previewIndex: 0,
      },
      {
        key: "temperature",
        code: 41201,
        label: "水温",
        value: 24.6,
        digits: 1,
        unit: "℃",
        observed: "4分钟前",
        displayInterval: "10分钟",
        displayIntervalMinutes: 10,
        freshness: "数据新鲜",
        color: "var(--water-vein)",
        previewValues: [24.6, 24.7, 24.8, 24.7, 24.5, 24.6],
        previewIndex: 0,
      },
      {
        key: "ph",
        code: 41202,
        label: "pH",
        value: 7.42,
        digits: 2,
        unit: "",
        observed: "12分钟前",
        displayInterval: "30分钟",
        displayIntervalMinutes: 30,
        freshness: "数据新鲜",
        color: "var(--grain-gold)",
        previewValues: [7.42, 7.40, 7.43, 7.45, 7.41, 7.42],
        previewIndex: 0,
      },
    ],
    series: {
      do: [6.44, 6.51, 6.48, 6.63, 6.69, 6.76, 6.72, 6.81, 6.84, 6.79, 6.86, 6.82],
      temperature: [24.1, 24.2, 24.2, 24.3, 24.4, 24.4, 24.5, 24.7, 24.8, 24.7, 24.6, 24.6],
      ph: [7.31, 7.34, 7.36, 7.38, 7.41, 7.44, 7.46, 7.43, 7.39, 7.40, 7.41, 7.42],
    },
    advice: [],
    quality: [],
    alerts: [],
  },
  yangjiang: {
    name: "阳江海水养殖基地",
    shortName: "阳江 · 海养",
    type: "海水养殖",
    location: "广东 · 阳江",
    state: "online",
    stateLabel: "已接入",
    summary: "近岸水质与养殖环境已进入基地观测档案。",
    updated: "最近观测 3 分钟前",
    gateways: 1,
    connectedCapabilities: ["water", "sonar", "feed"],
    metrics: [
      { key: "yangjiang_do", code: 41206, label: "溶解氧", value: 7.18, digits: 2, unit: "mg/L", observed: "3分钟前", displayInterval: "5分钟", displayIntervalMinutes: 5, freshness: "数据新鲜", color: "var(--seedling)", previewValues: [7.18, 7.22, 7.16, 7.25, 7.20, 7.24], previewIndex: 0 },
      { key: "yangjiang_temperature", code: 41201, label: "水温", value: 26.4, digits: 1, unit: "℃", observed: "6分钟前", displayInterval: "10分钟", displayIntervalMinutes: 10, freshness: "数据新鲜", color: "var(--water-vein)", previewValues: [26.4, 26.5, 26.6, 26.5, 26.3, 26.4], previewIndex: 0 },
      { key: "yangjiang_ph", code: 41202, label: "pH", value: 8.02, digits: 2, unit: "", observed: "18分钟前", displayInterval: "30分钟", displayIntervalMinutes: 30, freshness: "数据新鲜", color: "var(--grain-gold)", previewValues: [8.02, 8.04, 8.01, 8.06, 8.03, 8.02], previewIndex: 0 },
    ],
    series: {
      yangjiang_do: [6.92, 6.98, 7.01, 7.04, 7.08, 7.11, 7.09, 7.15, 7.13, 7.19, 7.16, 7.18],
      yangjiang_temperature: [25.8, 25.9, 26.0, 26.1, 26.2, 26.2, 26.3, 26.5, 26.6, 26.5, 26.4, 26.4],
      yangjiang_ph: [7.94, 7.96, 7.98, 8.01, 8.03, 8.05, 8.04, 8.02, 8.00, 8.01, 8.03, 8.02],
    },
    advice: [], quality: [], alerts: [],
  },
  maoming: {
    name: "茂名特色种植基地",
    shortName: "茂名 · 种植",
    type: "特色种植",
    location: "广东 · 茂名",
    state: "online",
    stateLabel: "已接入",
    summary: "土壤墒情、温度与光照已进入特色作物档案。",
    updated: "最近观测 2 分钟前",
    gateways: 1,
    connectedCapabilities: ["soil", "climate", "image"],
    metrics: [
      { key: "maoming_soil_moisture", code: 41302, label: "土壤湿度", value: 58.6, digits: 1, unit: "%VWC", observed: "16分钟前", displayInterval: "30分钟", displayIntervalMinutes: 30, freshness: "数据新鲜", color: "var(--seedling)", previewValues: [58.6, 59.1, 58.8, 59.4, 59.0, 58.7], previewIndex: 0 },
      { key: "maoming_soil_temperature", code: 41301, label: "土壤温度", value: 25.2, digits: 1, unit: "℃", observed: "14分钟前", displayInterval: "30分钟", displayIntervalMinutes: 30, freshness: "数据新鲜", color: "var(--water-vein)", previewValues: [25.2, 25.4, 25.5, 25.3, 25.1, 25.2], previewIndex: 0 },
      { key: "maoming_light", code: 41105, label: "光照强度", value: 31.8, digits: 1, unit: "klux", observed: "2分钟前", displayInterval: "5分钟", displayIntervalMinutes: 5, freshness: "数据新鲜", color: "var(--grain-gold)", previewValues: [31.8, 32.4, 33.1, 32.7, 31.9, 31.5], previewIndex: 0 },
    ],
    series: {
      maoming_soil_moisture: [56.8, 57.1, 57.6, 57.9, 58.2, 58.5, 58.8, 59.0, 58.9, 58.7, 58.5, 58.6],
      maoming_soil_temperature: [24.4, 24.6, 24.7, 24.9, 25.1, 25.3, 25.5, 25.6, 25.4, 25.3, 25.2, 25.2],
      maoming_light: [18.2, 21.4, 24.8, 27.6, 30.1, 32.2, 34.1, 35.0, 34.3, 33.2, 32.4, 31.8],
    },
    advice: [], quality: [], alerts: [],
  },
  guizhou: {
    name: "贵阳山地农业基地",
    shortName: "贵州 · 山地",
    type: "山地农业",
    location: "贵州 · 贵阳",
    state: "online",
    stateLabel: "已接入",
    summary: "山地小气候、空气湿度与土壤墒情持续记录。",
    updated: "最近观测 4 分钟前",
    gateways: 1,
    connectedCapabilities: ["soil", "air", "climate", "remote"],
    metrics: [
      { key: "guizhou_air_temperature", code: 41101, label: "空气温度", value: 21.8, digits: 1, unit: "℃", observed: "4分钟前", displayInterval: "5分钟", displayIntervalMinutes: 5, freshness: "数据新鲜", color: "var(--seedling)", previewValues: [21.8, 21.9, 22.1, 22.0, 21.7, 21.8], previewIndex: 0 },
      { key: "guizhou_humidity", code: 41102, label: "相对湿度", value: 76.0, digits: 1, unit: "%", observed: "4分钟前", displayInterval: "5分钟", displayIntervalMinutes: 5, freshness: "数据新鲜", color: "var(--water-vein)", previewValues: [76.0, 75.6, 75.2, 75.8, 76.3, 76.0], previewIndex: 0 },
      { key: "guizhou_soil_moisture", code: 41302, label: "土壤湿度", value: 64.2, digits: 1, unit: "%VWC", observed: "17分钟前", displayInterval: "30分钟", displayIntervalMinutes: 30, freshness: "数据新鲜", color: "var(--grain-gold)", previewValues: [64.2, 64.6, 65.0, 64.8, 64.4, 64.2], previewIndex: 0 },
    ],
    series: {
      guizhou_air_temperature: [20.7, 20.9, 21.1, 21.3, 21.5, 21.7, 21.9, 22.0, 22.1, 22.0, 21.9, 21.8],
      guizhou_humidity: [79.0, 78.6, 78.1, 77.7, 77.2, 76.8, 76.4, 75.9, 75.5, 75.7, 75.9, 76.0],
      guizhou_soil_moisture: [62.8, 63.0, 63.2, 63.5, 63.7, 64.0, 64.3, 64.5, 64.6, 64.4, 64.3, 64.2],
    },
    advice: [], quality: [], alerts: [],
  },
  guilin: {
    name: "桂林稻渔综合基地",
    shortName: "桂林 · 稻渔",
    type: "稻渔综合",
    location: "广西 · 桂林",
    state: "online",
    stateLabel: "已接入",
    summary: "稻田水温、田间墒情与空气湿度联合观测。",
    updated: "最近观测 3 分钟前",
    gateways: 1,
    connectedCapabilities: ["soil", "water", "climate", "image"],
    metrics: [
      { key: "guilin_water_temperature", code: 41201, label: "水温", value: 23.8, digits: 1, unit: "℃", observed: "7分钟前", displayInterval: "10分钟", displayIntervalMinutes: 10, freshness: "数据新鲜", color: "var(--seedling)", previewValues: [23.8, 23.9, 24.0, 23.9, 23.7, 23.8], previewIndex: 0 },
      { key: "guilin_soil_moisture", code: 41302, label: "土壤湿度", value: 65.7, digits: 1, unit: "%VWC", observed: "18分钟前", displayInterval: "30分钟", displayIntervalMinutes: 30, freshness: "数据新鲜", color: "var(--water-vein)", previewValues: [65.7, 66.1, 66.4, 66.0, 65.8, 65.7], previewIndex: 0 },
      { key: "guilin_humidity", code: 41102, label: "相对湿度", value: 78.0, digits: 1, unit: "%", observed: "3分钟前", displayInterval: "5分钟", displayIntervalMinutes: 5, freshness: "数据新鲜", color: "var(--grain-gold)", previewValues: [78.0, 77.6, 77.2, 77.8, 78.3, 78.0], previewIndex: 0 },
    ],
    series: {
      guilin_water_temperature: [23.1, 23.2, 23.3, 23.4, 23.5, 23.6, 23.8, 23.9, 24.0, 23.9, 23.8, 23.8],
      guilin_soil_moisture: [63.9, 64.2, 64.5, 64.8, 65.0, 65.3, 65.6, 65.9, 66.1, 66.0, 65.8, 65.7],
      guilin_humidity: [80.2, 79.8, 79.5, 79.1, 78.8, 78.5, 78.1, 77.8, 77.5, 77.7, 77.9, 78.0],
    },
    advice: [], quality: [], alerts: [],
  },
  huizhou: {
    name: "惠州综合农业联调基地",
    shortName: "惠州 · 综合",
    type: "综合农业",
    location: "广东 · 惠州",
    state: "planned",
    stateLabel: "等待数据",
    summary: "水体、土壤与空气环境联合观测。",
    updated: "暂无实时观测",
    gateways: 0,
    connectedCapabilities: [],
    metrics: [], series: {}, advice: [], quality: [], alerts: [],
  },
  crop: {
    name: "长沙农作物种植基地",
    shortName: "长沙 · 种植",
    type: "农作物种植",
    location: "湖南 · 长沙",
    state: "planned",
    stateLabel: "规划中",
    summary: "基地档案已建立，实时传感器尚未接入。",
    updated: "暂无实时观测",
    gateways: 0,
    connectedCapabilities: [],
    metrics: [],
    series: {},
    advice: [],
    quality: [],
    alerts: [],
  },
  livestock: {
    name: "长沙畜类养殖基地",
    shortName: "长沙 · 畜牧",
    type: "畜类养殖",
    location: "湖南 · 长沙",
    state: "planned",
    stateLabel: "规划中",
    summary: "基地档案已建立，实时传感器尚未接入。",
    updated: "暂无实时观测",
    gateways: 0,
    connectedCapabilities: [],
    metrics: [],
    series: {},
    advice: [],
    quality: [],
    alerts: [],
  },
  poultry: {
    name: "喀什禽类养殖基地",
    shortName: "喀什 · 禽类",
    type: "禽类养殖",
    location: "新疆 · 喀什",
    state: "planned",
    stateLabel: "规划中",
    summary: "基地档案已建立，实时传感器尚未接入。",
    updated: "暂无实时观测",
    gateways: 0,
    connectedCapabilities: [],
    metrics: [],
    series: {},
    advice: [],
    quality: [],
    alerts: [],
  },
  mixed: {
    name: "番禺综合种养基地",
    shortName: "番禺 · 综合",
    type: "综合种养",
    location: "广东 · 番禺",
    state: "planned",
    stateLabel: "规划中",
    summary: "基地档案已建立，实时传感器尚未接入。",
    updated: "暂无实时观测",
    gateways: 0,
    connectedCapabilities: [],
    metrics: [],
    series: {},
    advice: [],
    quality: [],
    alerts: [],
  },
};

const dom = Object.freeze({
  headerSiteName: document.querySelector("#headerSiteName"),
  headerSiteState: document.querySelector("#headerSiteState"),
  selectedBaseType: document.querySelector("#selectedBaseType"),
  selectedBaseState: document.querySelector("#selectedBaseState"),
  selectedBaseName: document.querySelector("#selectedBaseName"),
  selectedBaseSummary: document.querySelector("#selectedBaseSummary"),
  selectedBaseLocation: document.querySelector("#selectedBaseLocation"),
  selectedBaseUpdated: document.querySelector("#selectedBaseUpdated"),
  continuousCapabilities: document.querySelector("#continuousCapabilities"),
  capabilitySummary: document.querySelector("#capabilitySummary"),
  metricCards: document.querySelector("#metricCards"),
  metricPager: document.querySelector("#metricPager"),
  metricPageLabel: document.querySelector("#metricPageLabel"),
  metricPrevious: document.querySelector("#metricPrevious"),
  metricNext: document.querySelector("#metricNext"),
  metricRotation: document.querySelector("#metricRotation"),
  metricsFreshness: document.querySelector("#metricsFreshness"),
  trendWrap: document.querySelector("#trendWrap"),
  trendLegend: document.querySelector("#trendLegend"),
  trendLines: document.querySelector("#trendLines"),
  metricsEmpty: document.querySelector("#metricsEmpty"),
  decisionBody: document.querySelector("#decisionBody"),
  feedingBody: document.querySelector("#feedingBody"),
  feedingState: document.querySelector("#feedingState"),
  alertList: document.querySelector("#alertList"),
  alertSummary: document.querySelector("#alertSummary"),
  qualityBody: document.querySelector("#qualityBody"),
  qualityBatch: document.querySelector("#qualityBatch"),
  siteAnnouncer: document.querySelector("#siteAnnouncer"),
  clock: document.querySelector("#clock"),
  themeToggle: document.querySelector("#themeToggle"),
  registeredCount: document.querySelector("#registeredCount"),
  connectedCount: document.querySelector("#connectedCount"),
  gatewayCount: document.querySelector("#gatewayCount"),
  metricCount: document.querySelector("#metricCount"),
  attentionCount: document.querySelector("#attentionCount"),
  connectionLabel: document.querySelector("#connectionLabel"),
  siteSelect: document.querySelector("#siteSelect"),
  mapCanvas: document.querySelector(".standard-map-canvas"),
  mapPanZoom: document.querySelector("#mapPanZoom"),
  mapZoomIn: document.querySelector("#mapZoomIn"),
  mapZoomOut: document.querySelector("#mapZoomOut"),
  mapZoomReset: document.querySelector("#mapZoomReset"),
  mapZoomLevel: document.querySelector("#mapZoomLevel"),
});

const numberFormat = new Intl.NumberFormat("zh-CN");
const clockFormat = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
let selectedSiteKey = "aquaculture";
let liveClient = null;
let liveClientSiteKey = null;
let liveRetryTimer = null;
let liveRetryAttempt = 0;
let liveRetrySiteKey = null;
const liveLatestBySite = new Map();
const liveSeriesBySite = new Map();
const liveChannelLatestBySite = new Map();
const liveChannelSeriesBySite = new Map();
const liveActiveV2NodesBySite = new Map();
let liveMetricsByCode = new Map();
let activeMapProjection = null;
const mapViewState = {
  scale: 1,
  x: 0,
  y: 0,
  pointerId: null,
  startPointerX: 0,
  startPointerY: 0,
  startX: 0,
  startY: 0,
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function clear(node) {
  node.replaceChildren();
}

function geometryPoints(geometry) {
  const points = [];
  const stack = [geometry?.coordinates];
  while (stack.length > 0) {
    const value = stack.pop();
    if (!Array.isArray(value)) continue;
    if (value.length >= 2 && Number.isFinite(value[0]) && Number.isFinite(value[1])) {
      points.push(value);
      continue;
    }
    value.forEach((child) => stack.push(child));
  }
  return points;
}

function createMapProjection(features) {
  const points = features.flatMap((feature) => geometryPoints(feature.geometry));
  const meanLatitude = points.reduce((total, point) => total + point[1], 0) / Math.max(points.length, 1);
  const longitudeFactor = Math.cos((meanLatitude * Math.PI) / 180);
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  points.forEach(([longitude, latitude]) => {
    const x = longitude * longitudeFactor;
    const y = -latitude;
    minX = Math.min(minX, x);
    maxX = Math.max(maxX, x);
    minY = Math.min(minY, y);
    maxY = Math.max(maxY, y);
  });
  const scale = Math.min(
    (VECTOR_MAP_WIDTH - VECTOR_MAP_PADDING * 2) / Math.max(maxX - minX, 0.0001),
    (VECTOR_MAP_HEIGHT - VECTOR_MAP_PADDING * 2) / Math.max(maxY - minY, 0.0001),
  );
  const offsetX = (VECTOR_MAP_WIDTH - (maxX - minX) * scale) / 2;
  const offsetY = (VECTOR_MAP_HEIGHT - (maxY - minY) * scale) / 2;

  return ([longitude, latitude]) => [
    offsetX + (longitude * longitudeFactor - minX) * scale,
    offsetY + (-latitude - minY) * scale,
  ];
}

function ringToPath(ring, project) {
  return ring.map((point, index) => {
    const [x, y] = project(point);
    return `${index === 0 ? "M" : "L"}${x.toFixed(2)} ${y.toFixed(2)}`;
  }).join(" ") + " Z";
}

function geometryToPath(geometry, project) {
  if (geometry?.type === "Polygon") {
    return geometry.coordinates.map((ring) => ringToPath(ring, project)).join(" ");
  }
  if (geometry?.type === "MultiPolygon") {
    return geometry.coordinates.flatMap((polygon) => polygon.map((ring) => ringToPath(ring, project))).join(" ");
  }
  return "";
}

function positionMapMarkers(project) {
  if (project) activeMapProjection = project;
  if (!activeMapProjection) return;
  const canvasWidth = dom.mapCanvas.clientWidth;
  const canvasHeight = dom.mapCanvas.clientHeight;
  const renderScale = Math.min(canvasWidth / VECTOR_MAP_WIDTH, canvasHeight / VECTOR_MAP_HEIGHT);
  const offsetX = (canvasWidth - VECTOR_MAP_WIDTH * renderScale) / 2;
  const offsetY = (canvasHeight - VECTOR_MAP_HEIGHT * renderScale) / 2;
  document.querySelectorAll(".map-marker").forEach((marker) => {
    const coordinate = siteCoordinates[marker.dataset.site];
    if (!coordinate) return;
    const [x, y] = activeMapProjection(coordinate);
    marker.style.left = `${offsetX + x * renderScale}px`;
    marker.style.top = `${offsetY + y * renderScale}px`;
  });
}

async function loadVectorMap() {
  const layer = document.querySelector("#chinaProvinceLayer");
  const loading = document.querySelector("#vectorMapLoading");
  try {
    const response = await fetch("./china-provinces.geojson?v=20260831-8", { cache: "no-cache" });
    if (!response.ok) throw new Error(`map response ${response.status}`);
    const geojson = await response.json();
    const features = Array.isArray(geojson.features) ? geojson.features : [];
    if (features.length < 34) throw new Error("map features incomplete");
    const project = createMapProjection(features);
    clear(layer);
    features.forEach((feature, index) => {
      const pathData = geometryToPath(feature.geometry, project);
      if (!pathData) return;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("class", `vector-province vector-province--tone-${index % 4}`);
      path.setAttribute("d", pathData);
      path.setAttribute("data-name", feature.properties?.name ?? "行政区划");
      path.setAttribute("vector-effect", "non-scaling-stroke");
      layer.append(path);
    });
    positionMapMarkers(project);
    loading.setAttribute("display", "none");
    window.__dashboardV2Audit.vectorMapLoaded = true;
    window.__dashboardV2Audit.vectorFeatureCount = features.length;
  } catch {
    loading.textContent = "矢量地图暂不可用";
    window.__dashboardV2Audit.vectorMapLoaded = false;
  }
}

function clampMapView() {
  const width = dom.mapCanvas.clientWidth;
  const height = dom.mapCanvas.clientHeight;
  const minX = width * (1 - mapViewState.scale);
  const minY = height * (1 - mapViewState.scale);
  mapViewState.x = Math.min(0, Math.max(minX, mapViewState.x));
  mapViewState.y = Math.min(0, Math.max(minY, mapViewState.y));
}

function applyMapView() {
  clampMapView();
  dom.mapPanZoom.style.transform = `translate(${mapViewState.x.toFixed(1)}px, ${mapViewState.y.toFixed(1)}px) scale(${mapViewState.scale.toFixed(3)})`;
  const markerScale = (1 / mapViewState.scale).toFixed(4);
  document.querySelectorAll(".map-marker").forEach((marker) => {
    marker.style.setProperty("--marker-scale", markerScale);
  });
  dom.mapCanvas.classList.toggle("is-zoomed", mapViewState.scale > 1.001);
  dom.mapZoomLevel.textContent = `${mapViewState.scale.toFixed(1)}×`;
  dom.mapZoomOut.disabled = mapViewState.scale <= 1.001;
  dom.mapZoomReset.disabled = mapViewState.scale <= 1.001;
  dom.mapZoomIn.disabled = mapViewState.scale >= 3.999;
  if (window.__dashboardV2Audit) window.__dashboardV2Audit.mapZoomScale = mapViewState.scale;
}

function zoomMap(factor, centerX = dom.mapCanvas.clientWidth / 2, centerY = dom.mapCanvas.clientHeight / 2) {
  const previousScale = mapViewState.scale;
  const nextScale = Math.min(4, Math.max(1, previousScale * factor));
  if (Math.abs(nextScale - previousScale) < 0.001) return;
  const ratio = nextScale / previousScale;
  mapViewState.x = centerX - (centerX - mapViewState.x) * ratio;
  mapViewState.y = centerY - (centerY - mapViewState.y) * ratio;
  mapViewState.scale = nextScale;
  applyMapView();
}

function resetMapView() {
  mapViewState.scale = 1;
  mapViewState.x = 0;
  mapViewState.y = 0;
  applyMapView();
}

function finishMapDrag(event) {
  if (mapViewState.pointerId !== event.pointerId) return;
  mapViewState.pointerId = null;
  dom.mapCanvas.classList.remove("is-dragging");
  if (dom.mapCanvas.hasPointerCapture(event.pointerId)) dom.mapCanvas.releasePointerCapture(event.pointerId);
}

function setupMapInteractions() {
  dom.mapZoomIn.addEventListener("click", () => zoomMap(1.4));
  dom.mapZoomOut.addEventListener("click", () => zoomMap(1 / 1.4));
  dom.mapZoomReset.addEventListener("click", resetMapView);
  dom.mapCanvas.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = dom.mapCanvas.getBoundingClientRect();
    zoomMap(event.deltaY < 0 ? 1.18 : 1 / 1.18, event.clientX - rect.left, event.clientY - rect.top);
  }, { passive: false });
  dom.mapCanvas.addEventListener("dblclick", (event) => {
    if (event.target.closest(".map-marker, .map-zoom-controls")) return;
    const rect = dom.mapCanvas.getBoundingClientRect();
    zoomMap(1.5, event.clientX - rect.left, event.clientY - rect.top);
  });
  dom.mapCanvas.addEventListener("pointerdown", (event) => {
    if (mapViewState.scale <= 1.001 || event.target.closest(".map-marker, .map-zoom-controls")) return;
    mapViewState.pointerId = event.pointerId;
    mapViewState.startPointerX = event.clientX;
    mapViewState.startPointerY = event.clientY;
    mapViewState.startX = mapViewState.x;
    mapViewState.startY = mapViewState.y;
    dom.mapCanvas.setPointerCapture(event.pointerId);
    dom.mapCanvas.classList.add("is-dragging");
  });
  dom.mapCanvas.addEventListener("pointermove", (event) => {
    if (mapViewState.pointerId !== event.pointerId) return;
    mapViewState.x = mapViewState.startX + event.clientX - mapViewState.startPointerX;
    mapViewState.y = mapViewState.startY + event.clientY - mapViewState.startPointerY;
    applyMapView();
  });
  dom.mapCanvas.addEventListener("pointerup", finishMapDrag);
  dom.mapCanvas.addEventListener("pointercancel", finishMapDrag);
  window.addEventListener("resize", () => {
    positionMapMarkers();
    applyMapView();
  });
  applyMapView();
}

function setStatePill(node, site) {
  node.className = `state-pill ${site.state === "online" ? "state-online" : "state-planned"}`;
  node.textContent = site.stateLabel;
}

function renderOverview() {
  const allSites = Object.values(sites);
  const connected = allSites.filter((site) => site.state === "online");
  const gatewayCount = allSites.reduce((total, site) => total + site.gateways, 0);
  const attentionCount = connected.reduce((total, site) => total + site.alerts.length, 0);

  dom.registeredCount.textContent = String(allSites.length);
  dom.connectedCount.textContent = String(connected.length);
  dom.gatewayCount.textContent = String(gatewayCount);
  dom.metricCount.textContent = String(metricRegistryCount);
  dom.attentionCount.textContent = String(attentionCount);
  if (window.__dashboardV2Audit) {
    window.__dashboardV2Audit.registeredSites = allSites.length;
    window.__dashboardV2Audit.connectedSites = connected.length;
  }
}

function renderMap(siteKey, site) {
  document.querySelectorAll(".map-marker").forEach((marker) => {
    const selected = marker.dataset.site === siteKey;
    const markerSite = sites[marker.dataset.site];
    const markerOnline = markerSite?.state === "online";
    marker.classList.toggle("map-marker--online", markerOnline);
    marker.classList.toggle("map-marker--planned", !markerOnline);
    marker.classList.toggle("is-selected", selected);
    marker.setAttribute("aria-pressed", String(selected));
    if (selected) {
      marker.classList.remove("data-pulse");
      void marker.offsetWidth;
      marker.classList.add("data-pulse");
    }
  });

  dom.headerSiteName.textContent = site.name;
  setStatePill(dom.headerSiteState, site);
  dom.selectedBaseType.textContent = site.type;
  setStatePill(dom.selectedBaseState, site);
  dom.selectedBaseName.textContent = site.name;
  dom.selectedBaseSummary.textContent = site.summary;
  dom.selectedBaseLocation.textContent = site.location;
  dom.selectedBaseUpdated.textContent = site.updated;
}

function renderCapabilities(site) {
  clear(dom.continuousCapabilities);
  const connectedSet = new Set(site.connectedCapabilities);

  capabilityCatalog.forEach((capability) => {
    const connected = connectedSet.has(capability.key);
    const snapshot = (site.demoCapabilities ?? []).find((item) => item.category === capability.key);
    const item = element(snapshot ? "button" : "div", `capability-item${connected ? "" : " is-planned"}${selectedCapability === capability.key ? " is-selected" : ""}`);
    if (snapshot) {
      item.type = "button";
      item.setAttribute("aria-pressed", String(selectedCapability === capability.key));
      item.addEventListener("click", () => {
        selectedCapability = capability.key;
        metricPage = 0;
        metricRotationAfter = Date.now() + 30_000;
        renderCapabilities(site);
        renderMetrics(site);
      });
    }
    const icon = element("span", "capability-icon", capability.icon);
    icon.setAttribute("aria-hidden", "true");
    const copy = element("div", "capability-copy");
    copy.append(
      element("strong", "", capability.label),
      element("span", "", capability.detail),
    );
    item.setAttribute("aria-label", snapshot ? `查看${capability.label}联调记录` : `${capability.label}，${capability.detail}，${connected ? "当前有观测" : "规划中"}`);
    item.append(icon, copy);
    dom.continuousCapabilities.append(item);
  });

  dom.capabilitySummary.textContent = site.demoCapabilities?.length
    ? `${connectedSet.size} 类联调` : `${connectedSet.size} 类有观测`;
}

function formatMetricValue(metric) {
  if (metric.digits === 0) return numberFormat.format(Math.round(metric.value));
  return Number(metric.value).toFixed(metric.digits);
}

const METRIC_PAGE_SIZE = 3;
const METRIC_ROTATION_MS = 12_000;
let metricPage = 0;
let selectedCapability = null;
let metricRotationPaused = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
let metricRotationAfter = Date.now() + METRIC_ROTATION_MS;

function selectedMetrics(site) {
  if (site.channelMode) return site.metrics;
  if (!selectedCapability) return site.metrics;
  const snapshot = (site.demoCapabilities ?? []).find(item => item.category === selectedCapability);
  if (!snapshot) return [];
  const keys = new Set(snapshot.fields.map(field => Number.isInteger(field.protocol_code) ? `live-${field.protocol_code}` : field.key));
  return site.metrics.filter(metric => keys.has(metric.key));
}

function visibleMetrics(site) {
  const metrics = selectedMetrics(site);
  const pages = Math.max(1, Math.ceil(metrics.length / METRIC_PAGE_SIZE));
  metricPage = Math.min(metricPage, pages - 1);
  return metrics.slice(metricPage * METRIC_PAGE_SIZE, (metricPage + 1) * METRIC_PAGE_SIZE);
}

function moveMetricPage(direction, manual = true) {
  const site = sites[selectedSiteKey];
  const pages = Math.ceil(selectedMetrics(site).length / METRIC_PAGE_SIZE);
  if (pages < 2) return;
  metricPage = (metricPage + direction + pages) % pages;
  metricRotationAfter = Date.now() + (manual ? 30_000 : METRIC_ROTATION_MS);
  renderMetrics(site);
}

function renderMetrics(site, updatedMetricKey = null) {
  const metrics = selectedMetrics(site);
  const hasMetrics = metrics.length > 0;
  const currentMetrics = visibleMetrics(site);
  const pages = Math.max(1, Math.ceil(metrics.length / METRIC_PAGE_SIZE));
  const selectedSnapshot = (site.demoCapabilities ?? []).find(item => item.category === selectedCapability);
  document.querySelector('#metricsTitle').textContent = selectedSnapshot ? `${selectedSnapshot.label}指标与联调记录` : '当前基地关键指标与趋势';
  document.querySelector('#metricsTitle').previousElementSibling.textContent = selectedSnapshot ? '联调场景' : site.demoCapabilities?.length ? '观测与联调' : '原始观测';
  document.querySelector('#metricShowAll').hidden = !selectedCapability;
  dom.metricPager.hidden = !hasMetrics;
  dom.metricPageLabel.textContent = `第 ${metricPage + 1}/${pages} 页 · 共 ${metrics.length} 项`;
  dom.metricPrevious.disabled = pages < 2;
  dom.metricNext.disabled = pages < 2;
  dom.metricRotation.disabled = pages < 2;
  dom.metricRotation.textContent = metricRotationPaused ? "继续轮换" : "暂停轮换";
  dom.metricRotation.setAttribute("aria-pressed", String(metricRotationPaused));
  dom.metricCards.hidden = !hasMetrics;
  dom.trendWrap.hidden = !hasMetrics;
  dom.metricsEmpty.hidden = hasMetrics;

  if (!hasMetrics) {
    clear(dom.metricCards);
    clear(dom.trendLegend);
    clear(dom.trendLines);
    dom.metricsFreshness.textContent = "尚未接入";
    return;
  }

  dom.metricsFreshness.textContent = metrics.every((metric) => ["数据新鲜", "联调快照"].includes(metric.freshness))
    ? "数据新鲜"
    : "存在延迟数据";

  clear(dom.metricCards);
  currentMetrics.forEach((metric) => {
    const card = element("article", `metric-card${metric.key === updatedMetricKey ? " is-updated" : ""}`);
    card.dataset.metricKey = metric.key;
    const value = element("strong", "");
    value.append(
      document.createTextNode(formatMetricValue(metric)),
      element("small", "", metric.unit),
    );
    const footer = document.createElement("footer");
    footer.append(
      element("span", "freshness", metric.freshness + (metric.qualityLabel ? ` · ${metric.qualityLabel}` : '')),
      element("span", "", `${metric.observed} · ${apiDataModeRequested ? '刷新周期' : '展示周期'}${metric.displayInterval}`),
    );
    card.append(element("span", "", metric.label), value, footer);
    dom.metricCards.append(card);
  });

  if (!renderCapabilityPreview(selectedSnapshot)) renderTrend(site, currentMetrics);
}

function pulseMapMarker(siteKey) {
  const marker = document.querySelector(`.map-marker[data-site="${siteKey}"]`);
  if (!marker) return;
  marker.classList.remove("data-pulse");
  void marker.offsetWidth;
  marker.classList.add("data-pulse");
}

function advancePreviewMetric(siteKey, site, metric, occurredAt) {
  if (!Array.isArray(metric.previewValues) || metric.previewValues.length < 2) return;

  metric.previewIndex = (metric.previewIndex + 1) % metric.previewValues.length;
  metric.value = metric.previewValues[metric.previewIndex];
  metric.observed = "刚刚";
  metric.freshness = "数据新鲜";

  const values = site.series[metric.key];
  if (Array.isArray(values) && values.length > 0) {
    values.shift();
    values.push(metric.value);
  }

  site.updated = "最近观测 刚刚";
  const occurredAtIso = occurredAt.toISOString();
  const audit = window.__dashboardV2Audit;
  const auditKey = `${siteKey}.${metric.key}`;
  audit.refreshCounts[auditKey] = (audit.refreshCounts[auditKey] ?? 0) + 1;
  audit.lastUpdated[auditKey] = occurredAtIso;

  if (selectedSiteKey === siteKey) {
    renderMetrics(site, metric.key);
    dom.selectedBaseUpdated.textContent = site.updated;
    dom.connectionLabel.textContent = `数据更新 ${clockFormat.format(occurredAt)}`;
  }
  pulseMapMarker(siteKey);
}

function startPreviewScheduler() {
  const schedules = [];
  const startedAt = performance.now();

  Object.entries(sites).forEach(([siteKey, site]) => {
    site.metrics.forEach((metric) => {
      if (!Number.isFinite(metric.displayIntervalMinutes) || metric.displayIntervalMinutes <= 0) return;
      const effectiveMs = (metric.displayIntervalMinutes * 60 * 1000) / PREVIEW_ACCELERATION;
      schedules.push({ siteKey, site, metric, effectiveMs, nextDue: startedAt + effectiveMs });
    });
  });

  setInterval(() => {
    const now = performance.now();
    schedules.forEach((schedule) => {
      if (now < schedule.nextDue) return;
      advancePreviewMetric(schedule.siteKey, schedule.site, schedule.metric, new Date());
      // If the page was backgrounded, resume with one fresh sample instead of replaying a burst.
      schedule.nextDue = now + schedule.effectiveMs;
    });
  }, PREVIEW_SCHEDULER_TICK_MS);
}

function isLocalPreviewContext() {
  const isLocalHost = ["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname);
  const isHuahaiDashboardHost = ["huahainongke.com", "www.huahainongke.com"].includes(window.location.hostname);
  return isLocalHost || isHuahaiDashboardHost;
}

function failClosedWithoutLiveData() {
  Object.values(sites).forEach((site) => {
    if (site.state !== "online") return;
    site.state = "unavailable";
    site.stateLabel = "等待数据";
    site.summary = "基地档案已建立，实时数据尚未接入。";
    site.updated = "暂无实时观测";
    site.gateways = 0;
    site.connectedCapabilities = [];
    site.metrics = [];
    site.series = {};
  });
}

function formatLiveAge(ageSeconds) {
  if (!Number.isFinite(ageSeconds) || ageSeconds < 0) return "时间待核验";
  if (ageSeconds < 60) return "刚刚";
  if (ageSeconds < 3600) return `${Math.floor(ageSeconds / 60)}分钟前`;
  return `${Math.floor(ageSeconds / 3600)}小时前`;
}

function formatLiveInterval(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "事件";
  if (seconds < 60) return `${Math.round(seconds)}秒`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}分钟`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}小时`;
  return `${Math.round(seconds / 86400)}天`;
}

function liveMetricDigits(code, value) {
  if ([42203, 42301, 42305, 42402, 42403].includes(code)) return 0;
  if ([41202, 41206, 42401].includes(code)) return 2;
  if ([41207, 41208, 42404].includes(code)) return 3;
  return Number.isInteger(value) ? 0 : 1;
}

function liveCapabilities(records) {
  const available = new Set();
  for (const record of records) {
    const code = Number(record.code);
    if (code >= 41200 && code < 41300) available.add("water");
    if (code >= 41300 && code < 41400) available.add("soil");
    if ([41101, 41102, 41107, 41108].includes(code)) available.add("air");
    if (code === 41105) available.add("climate");
    if ([42410, 42411].includes(code)) available.add("feed");
  }
  // Stock counts alone do not prove a sonar/image/remote sensing device.
  return [...available];
}

function validatedCapabilities(value) {
  if (!Array.isArray(value)) return [];
  const categories = new Set(capabilityCatalog.map(item => item.key));
  const seen = new Set();
  return value.slice(0, 8).filter(item => {
    if (!item || !categories.has(item.category) || seen.has(item.category)
      || item.source_type !== 'TEST_GENERATOR' || item.data_truth !== 'TEST_ONLY'
      || item.scenario_only !== true || !Number.isFinite(Date.parse(item.observed_at))
      || !Array.isArray(item.fields) || !item.fields.length || item.fields.length > 20) return false;
    if (!item.fields.every(field => field && typeof field.key === 'string' && typeof field.label === 'string'
      && ((Number.isInteger(field.protocol_code) && field.value === null)
        || (field.key.startsWith('demo.') && typeof field.value === 'number' && Number.isFinite(field.value))))) return false;
    seen.add(item.category);
    return true;
  });
}

function registerLiveStation(station) {
  const id = station?.station_id;
  if (typeof id !== 'string' || !/^[A-Za-z0-9_.:-]{1,64}$/.test(id)) return null;
  let key = Object.prototype.hasOwnProperty.call(apiStationSiteKeys, id) ? apiStationSiteKeys[id] : null;
  if (!key) {
    key = `api-${id}`;
    Object.defineProperty(apiStationSiteKeys, id, { value: key, enumerable: true, writable: true, configurable: true });
    siteApiStationIds[key] = id;
    sites[key] = {
      name: station.name || id, type: '现场基地', location: '', state: 'planned',
      stateLabel: '等待数据', summary: '', updated: '暂无实时观测', gateways: 0,
      connectedCapabilities: [], metrics: [], series: {}, alerts: [], quality: [], advice: [],
      qualityAvailable: false, adviceAvailable: false, demoCapabilities: [], channelMode: false,
    };
    const option = document.createElement('option');
    option.value = key;
    option.dataset.stationCode = id;
    option.textContent = sites[key].name;
    dom.siteSelect.append(option);
  }
  const option = [...dom.siteSelect.options].find(item => item.value === key);
  if (option) option.textContent = station.name || sites[key].name;
  return key;
}

function applyLiveStationCatalog(stations) {
  stations.forEach(registerLiveStation);
  Object.keys(siteApiStationIds).forEach((siteKey) => {
    const site = sites[siteKey];
    const channelMode = site.channelMode === true;
    site.demoCapabilities = [];
    site.state = "planned";
    site.stateLabel = "规划中";
    site.summary = "基地档案已建立，实时数据尚未接入。";
    site.updated = "暂无实时观测";
    site.gateways = 0;
    site.connectedCapabilities = [];
    site.metrics = [];
    site.series = {};
    site.channelMode = channelMode;
    site.activeV2Nodes = channelMode ? (site.activeV2Nodes ?? []) : [];
  });

  stations.forEach((station) => {
    const siteKey = apiStationSiteKeys[station.station_id];
    if (!siteKey || !sites[siteKey]) return;
    const site = sites[siteKey];
    site.demoCapabilities = station.data_truth === 'TEST_ONLY' ? validatedCapabilities(station.demo_capabilities) : [];
    const hasGovernedStatus = typeof station.status === "string"
      && Number.isFinite(Number(station.active_gateways));
    const hasLatest = (liveLatestBySite.get(siteKey)?.size ?? 0) > 0;
    const connected = hasGovernedStatus
      ? station.status === "ACTIVE"
        && Number(station.active_gateways) > 0
        && Boolean(station.last_seen_at)
      : hasLatest;
    site.name = station.name || site.name;
    site.type = site.type || station.station_type;
    site.location = [station.province, station.city, station.district].filter(Boolean).join(" · ");
    if (station.longitude != null && station.latitude != null
      && Number.isFinite(Number(station.longitude)) && Number.isFinite(Number(station.latitude))
      && Math.abs(Number(station.longitude)) <= 180 && Math.abs(Number(station.latitude)) <= 90) {
      siteCoordinates[siteKey] = [Number(station.longitude), Number(station.latitude)];
    }
    if (siteKey.startsWith('api-') && !siteCoordinates[siteKey]) {
      site.location += ' · 地图坐标未设置';
    }
    const latestRecords = [...(liveLatestBySite.get(siteKey)?.values() ?? [])];
    const generatedOnly = station.data_truth === "TEST_ONLY"
      || (latestRecords.length > 0
        && latestRecords.every((record) => record.source_type === "TEST_GENERATOR"));
    const fieldVerified = station.source_type === "DEVICE"
      && station.data_truth === "FIELD_VERIFIED"
      && station.field_telemetry_verified === true;
    site.state = connected ? "online" : "planned";
    site.stateLabel = connected
      ? (generatedOnly ? "联调数据" : (fieldVerified ? "已接入" : "数据待验收"))
      : "规划中";
    site.summary = connected
      ? (generatedOnly
        ? "基地正在使用明确标识的联调数据，尚未完成现场设备验收。"
        : (fieldVerified
          ? "基地数据已通过现场验收并进入物联网数据服务。"
          : "基地数据已进入系统，现场来源与标定仍待验收。"))
      : "基地档案已建立，实时数据尚未接入。";
    site.updated = station.last_seen_at
      ? `最近观测 ${formatLiveAge((Date.now() - Date.parse(station.last_seen_at)) / 1000)}`
      : "暂无实时观测";
    site.gateways = connected ? (Number(station.active_gateways) || 1) : 0;
    site.connectedCapabilities = connected ? liveCapabilities(latestRecords) : [];
    site.apiStationType = station.station_type;
  });
  liveLatestBySite.forEach((_, siteKey) => applyLiveMetrics(siteKey));
  renderOverview();
}

function normalizeChannelRecord(record) {
  if (!record || typeof record !== "object"
    || typeof record.gateway_id !== "string" || !record.gateway_id
    || typeof record.channel_id !== "string" || !record.channel_id
    || typeof record.channel_key !== "string" || !record.channel_key
    || typeof record.metric_name !== "string" || !record.metric_name
    || typeof record.unit !== "string"
    || !Number.isInteger(record.metric_code) || !Number.isFinite(Number(record.value))
    || !Number.isInteger(record.observed_at_ms) || record.observed_at_ms <= 0
    || !Number.isInteger(record.interval_seconds) || record.interval_seconds <= 0
    || typeof record.quality !== "string" || typeof record.source_type !== "string") return null;
  return { ...record, streamKey: `${record.gateway_id}:${record.channel_id}`, code: record.metric_code, value: Number(record.value) };
}

function applyLiveChannelMetrics(siteKey) {
  const site = sites[siteKey];
  const latestByChannel = liveChannelLatestBySite.get(siteKey) ?? new Map();
  const selected = [...latestByChannel.values()].sort((left, right) => (
    String(left.channel_id).localeCompare(String(right.channel_id))
  ));
  site.connectedCapabilities = liveCapabilities(selected);
  site.metrics = selected.map((record, index) => {
    const ageSeconds = (Date.now() - record.observed_at_ms) / 1000;
    const interval = Number(record.interval_seconds) || LIVE_REFRESH_SECONDS;
    const freshness = ageSeconds < -300
      ? "时间异常"
      : ageSeconds > interval * 3
        ? "数据过期"
        : "数据新鲜";
    const point = record.point_label || record.point_id || record.asset_id || record.channel_id;
    return {
      key: `channel-${record.streamKey}`,
      streamKey: record.streamKey,
      channelId: record.channel_id,
      channelKey: record.channel_key,
      code: record.code,
      label: `${point} · ${record.metric_name}`,
      value: record.value,
      digits: liveMetricDigits(record.code, record.value),
      unit: record.unit === "—" ? "" : record.unit,
      observedAtMs: record.observed_at_ms,
      observed: formatLiveAge(ageSeconds),
      displayInterval: formatLiveInterval(interval),
      displayIntervalMinutes: interval / 60,
      freshness,
      qualityLabel: record.quality === "GOOD" ? "" : (qualityLabels[record.quality] || "数据待核验"),
      color: liveMetricColors[index % liveMetricColors.length],
    };
  });
  const seriesByChannel = liveChannelSeriesBySite.get(siteKey) ?? new Map();
  site.series = Object.fromEntries(site.metrics.map((metric) => [
    metric.key,
    (seriesByChannel.get(metric.streamKey) ?? []).map((record) => Number(record.value)),
  ]));
  if (selected.length > 0) {
    const newest = Math.max(...selected.map((record) => record.observed_at_ms));
    site.updated = `最近观测 ${formatLiveAge((Date.now() - newest) / 1000)}`;
    site.state = "online";
    const generatedOnly = selected.every((record) => record.source_type === "TEST_GENERATOR");
    if (generatedOnly) site.stateLabel = "联调数据";
    else if (site.stateLabel !== "已接入") site.stateLabel = "数据待验收";
  }
}

function applyLiveChannelSnapshot(siteKey, channelRead) {
  if (!channelRead || typeof channelRead !== "object"
    || !Array.isArray(channelRead.latest) || !Array.isArray(channelRead.trends)
    || !Array.isArray(channelRead.active_v2_nodes)
    || channelRead.station_id !== siteApiStationIds[siteKey]) {
    throw new Error("channel read snapshot is invalid");
  }
  const latestByChannel = new Map();
  channelRead.latest.forEach((raw) => {
    const record = normalizeChannelRecord(raw);
    if (!record || latestByChannel.has(record.streamKey)) throw new Error("channel read latest is invalid");
    latestByChannel.set(record.streamKey, record);
  });
  const seriesByChannel = new Map();
  channelRead.trends.forEach((raw) => {
    const record = normalizeChannelRecord(raw);
    if (!record) throw new Error("channel read trend is invalid");
    const values = seriesByChannel.get(record.streamKey) ?? [];
    values.push(record);
    if (values.length <= 120) seriesByChannel.set(record.streamKey, values);
  });
  if (!channelRead.active_v2_nodes.every((node) => typeof node === "string" && node.length > 0)) {
    throw new Error("channel read active nodes are invalid");
  }
  liveChannelLatestBySite.set(siteKey, latestByChannel);
  liveChannelSeriesBySite.set(siteKey, seriesByChannel);
  liveActiveV2NodesBySite.set(siteKey, [...new Set(channelRead.active_v2_nodes)]);
  sites[siteKey].channelMode = true;
  sites[siteKey].activeV2Nodes = [...new Set(channelRead.active_v2_nodes)];
  applyLiveMetrics(siteKey);
}

function clearLegacyCurrentForActiveNodes(siteKey, activeNodes) {
  const legacy = liveLatestBySite.get(siteKey);
  if (!legacy || !Array.isArray(activeNodes)) return;
  const active = new Set(activeNodes);
  for (const [key, record] of legacy.entries()) {
    if (record && active.has(record.node_id)) legacy.delete(key);
  }
}

function applyLiveMetrics(siteKey) {
  const site = sites[siteKey];
  if (!site.channelMode) return applyLegacyMetrics(siteKey);
  clearLegacyCurrentForActiveNodes(siteKey, site.activeV2Nodes);
  applyLegacyMetrics(siteKey);
  const legacyMetrics = site.metrics;
  const legacySeries = site.series;
  const legacyCapabilities = site.connectedCapabilities;
  applyLiveChannelMetrics(siteKey);
  site.metrics.push(...legacyMetrics);
  site.series = { ...legacySeries, ...site.series };
  site.connectedCapabilities = [...new Set([...legacyCapabilities, ...site.connectedCapabilities])];
}

function applyLegacyMetrics(siteKey) {
  const site = sites[siteKey];
  const latestByCode = liveLatestBySite.get(siteKey) ?? new Map();
  const priority = liveMetricPriorities[siteKey] ?? [];
  const codes = [...new Set([...priority, ...[...latestByCode.keys()].sort((a, b) => a - b)])];
  const selected = codes.map((code) => latestByCode.get(code)).filter(Boolean);
  site.connectedCapabilities = liveCapabilities(selected);
  site.metrics = selected.map((record, index) => {
    const definition = liveMetricsByCode.get(record.code) ?? {};
    return {
      key: `live-${record.code}`,
      code: record.code,
      label: definition.name || record.metric_name || metricLabels[record.code] || `指标${record.code}`,
      value: Number(record.value),
      digits: liveMetricDigits(record.code, Number(record.value)),
      unit: record.unit === "—" ? "" : (record.unit || definition.unit || ""),
      observed: formatLiveAge(Number(record.age_seconds)),
      displayInterval: formatLiveInterval(LIVE_REFRESH_SECONDS),
      displayIntervalMinutes: LIVE_REFRESH_SECONDS / 60,
      freshness: record.source_type === 'DEVICE' && siteApiStationIds[siteKey] === 'yangjiang_field_01'
        && [41301, 41302].includes(Number(record.code))
        && Number(record.age_seconds) > LIVE_REFRESH_SECONDS * 3
        ? '数据过期' : liveFreshnessLabels[record.freshness] || "状态待核验",
      qualityLabel: record.quality === 'SUSPECT' ? '数据待核验' : '',
      color: liveMetricColors[index % liveMetricColors.length],
    };
  });
  for (const snapshot of site.demoCapabilities ?? []) {
    const age = (Date.now() - Date.parse(snapshot.observed_at)) / 1000;
    const interval = Number(snapshot.interval_seconds);
    let hasRecord = false;
    for (const field of snapshot.fields) {
      if (Number.isInteger(field.protocol_code)) {
        hasRecord ||= site.metrics.some(metric => metric.code === field.protocol_code);
        continue;
      }
      hasRecord = true;
      site.metrics.push({key:field.key,label:field.label,unit:field.unit ?? '',value:field.value,
        digits:Number.isInteger(field.value) ? 0 : 2,observed:formatLiveAge(age),
        displayInterval:formatLiveInterval(LIVE_REFRESH_SECONDS),displayIntervalMinutes:LIVE_REFRESH_SECONDS / 60,
        freshness:age < -300 ? '时间异常' : age > interval * 3 ? '联调记录过期' : '联调快照',
        color:liveMetricColors[site.metrics.length % liveMetricColors.length]});
    }
    if (hasRecord && !site.connectedCapabilities.includes(snapshot.category)) site.connectedCapabilities.push(snapshot.category);
  }
  const seriesByCode = liveSeriesBySite.get(siteKey) ?? new Map();
  site.series = Object.fromEntries(
    site.metrics.map((metric) => [
      metric.key,
      (seriesByCode.get(metric.code) ?? []).map((record) => Number(record.value)),
    ]),
  );
  if (site.metrics.length > 0) {
    const newest = [...latestByCode.values()]
      .map((record) => {
        if (Number.isFinite(Number(record.received_at))) return Number(record.received_at) * 1000;
        const parsed = Date.parse(record.received_at);
        return Number.isFinite(parsed) ? parsed : Number(record.timestamp) * 1000;
      })
      .filter(Number.isFinite)
      .sort((a, b) => b - a)[0];
    site.updated = Number.isFinite(newest)
      ? `最近观测 ${formatLiveAge((Date.now() - newest) / 1000)}`
      : "最近观测已更新";
  }
}

function applyLiveSnapshot(siteKey, snapshot) {
  metricRegistryCount = snapshot.metrics.length;
  liveMetricsByCode = new Map(snapshot.metrics.map((metric) => [metric.code, metric]));
  applyLiveStationCatalog(snapshot.stations);
  liveLatestBySite.set(siteKey, new Map(snapshot.latest.map((record) => [record.code, record])));
  if (snapshot.channelRead) {
    clearLegacyCurrentForActiveNodes(siteKey, snapshot.channelRead.active_v2_nodes);
    applyLiveChannelSnapshot(siteKey, snapshot.channelRead);
  }
  const groupedSeries = new Map();
  {
    snapshot.trends.forEach((record) => {
      const values = groupedSeries.get(record.code) ?? [];
      values.push(record);
      groupedSeries.set(record.code, values);
    });
    liveSeriesBySite.set(siteKey, groupedSeries);
  }
  sites[siteKey].quality = snapshot.inspections;
  sites[siteKey].advice = snapshot.advice;
  sites[siteKey].qualityAvailable = snapshot.inspectionsAvailable !== false;
  sites[siteKey].adviceAvailable = snapshot.adviceAvailable !== false;
  applyLiveMetrics(siteKey);
  window.__dashboardV2Audit.dataSource = "ecs-api";
  window.__dashboardV2Audit.lastError = null;
  liveRetryAttempt = 0;
  if (liveRetryTimer) window.clearTimeout(liveRetryTimer);
  liveRetryTimer = null;
  liveRetrySiteKey = null;
  renderSite(selectedSiteKey, false);
}

function handleLiveDelta(siteKey, event) {
  if (event.event === "channels.snapshot") {
    if (Array.isArray(event.legacyLatest)) {
      liveLatestBySite.set(siteKey, new Map(event.legacyLatest.map(record => [record.code, record])));
    }
    clearLegacyCurrentForActiveNodes(siteKey, event.channels?.active_v2_nodes);
    applyLiveChannelSnapshot(siteKey, event.channels);
    window.__dashboardV2Audit.dataSource = "ecs-api";
    window.__dashboardV2Audit.lastError = null;
    if (selectedSiteKey === siteKey) renderSite(siteKey, false);
    return;
  }
  if (event.event === "stations.snapshot") {
    applyLiveStationCatalog(event.stations);
    renderSite(selectedSiteKey, false);
    return;
  }
  if (event.event === "telemetry.snapshot") {
    if (sites[siteKey].channelMode) return;
    const latestByCode = liveLatestBySite.get(siteKey) ?? new Map();
    event.latest.forEach((record) => latestByCode.set(record.code, record));
    liveLatestBySite.set(siteKey, latestByCode);
    if (event.latest.length > 0) {
      sites[siteKey].state = "online";
      const generatedOnly = event.latest.every((record) => record.source_type === "TEST_GENERATOR");
      sites[siteKey].stateLabel = generatedOnly
        ? "联调数据"
        : (sites[siteKey].stateLabel === "已接入" ? "已接入" : "数据待验收");
      sites[siteKey].connectedCapabilities = liveCapabilities([...latestByCode.values()]);
      window.__dashboardV2Audit.dataSource = "ecs-api";
      window.__dashboardV2Audit.lastError = null;
    }
    applyLiveMetrics(siteKey);
    if (selectedSiteKey === siteKey) renderSite(siteKey, false);
    return;
  }
  if (event.event === "telemetry.persisted") {
    if (sites[siteKey].channelMode) return;
    const seriesByCode = liveSeriesBySite.get(siteKey) ?? new Map();
    const values = seriesByCode.get(event.code) ?? [];
    values.push(event);
    seriesByCode.set(event.code, values.slice(-120));
    liveSeriesBySite.set(siteKey, seriesByCode);
    void liveClient?.refresh([event.code]);
    return;
  }
  if (event.event === "advice.snapshot") {
    sites[siteKey].advice = event.advice;
    sites[siteKey].adviceAvailable = event.adviceAvailable !== false;
    if (selectedSiteKey === siteKey) renderDecision(sites[siteKey]);
  }
}

function handleLiveConnection(siteKey, event) {
  if (event.state === "reconnecting") {
    window.__dashboardV2Audit.dataSource = "ecs-api-reconnecting";
    if (selectedSiteKey === siteKey) dom.connectionLabel.textContent = "实时连接正在恢复";
    return;
  }
  if (event.state === "open") {
    window.__dashboardV2Audit.dataSource = "ecs-api";
    window.__dashboardV2Audit.lastError = null;
    if (selectedSiteKey === siteKey) dom.connectionLabel.textContent = "实时连接已恢复";
  }
}

function handleLiveError(error, context = { channel: "rest" }) {
  if (context.channel === "websocket") {
    window.__dashboardV2Audit.dataSource = "ecs-api-reconnecting";
    window.__dashboardV2Audit.lastError = error?.message || "realtime connection unavailable";
    dom.connectionLabel.textContent = "实时连接正在恢复";
    return;
  }
  window.__dashboardV2Audit.dataSource = "ecs-api-unavailable";
  window.__dashboardV2Audit.lastError = error?.message || "data service unavailable";
  const affectedSite = liveClientSiteKey ? sites[liveClientSiteKey] : null;
  if (affectedSite) {
    affectedSite.state = "unavailable";
    affectedSite.stateLabel = "等待数据";
    const observedTimes = affectedSite.metrics
      .map((metric) => Number(metric.observedAtMs))
      .filter(Number.isFinite);
    affectedSite.updated = observedTimes.length > 0
      ? `最近观测 ${formatLiveAge((Date.now() - Math.max(...observedTimes)) / 1000)}`
      : "数据连接中断";
    affectedSite.metrics.forEach((metric) => {
      metric.freshness = "数据暂不可用";
    });
    if (selectedSiteKey === liveClientSiteKey) renderSite(selectedSiteKey, false);
  }
  dom.connectionLabel.textContent = "数据暂不可用";
}

function scheduleLiveRetry(siteKey) {
  if (selectedSiteKey !== siteKey) return;
  if (liveRetryTimer && liveRetrySiteKey === siteKey) return;
  if (liveRetryTimer) window.clearTimeout(liveRetryTimer);
  liveRetryTimer = null;
  liveRetrySiteKey = siteKey;
  const delay = Math.min(30_000, 1_000 * (2 ** liveRetryAttempt));
  liveRetryAttempt += 1;
  liveRetryTimer = window.setTimeout(() => {
    liveRetryTimer = null;
    liveRetrySiteKey = null;
    if (selectedSiteKey === siteKey) void connectLiveSite(siteKey);
  }, delay);
}

async function connectLiveSite(siteKey) {
  const stationId = siteApiStationIds[siteKey];
  if (!stationId) {
    if (liveRetryTimer) window.clearTimeout(liveRetryTimer);
    liveRetryTimer = null;
    liveRetrySiteKey = null;
    liveRetryAttempt = 0;
    liveClient?.stop();
    liveClient = null;
    liveClientSiteKey = null;
    return;
  }
  if (liveClient && liveClientSiteKey === siteKey) return;
  if (liveRetryTimer && liveRetrySiteKey !== siteKey) {
    window.clearTimeout(liveRetryTimer);
    liveRetryTimer = null;
    liveRetrySiteKey = null;
    liveRetryAttempt = 0;
  }
  liveClient?.stop();
  liveClientSiteKey = siteKey;
  dom.connectionLabel.textContent = "正在连接数据服务";
  const candidate = new HuahaiDashboardClient({
    stationId,
    refreshSeconds: LIVE_REFRESH_SECONDS,
    onSnapshot: (snapshot) => applyLiveSnapshot(siteKey, snapshot),
    onDelta: (event) => handleLiveDelta(siteKey, event),
    onError: handleLiveError,
    onConnection: (event) => handleLiveConnection(siteKey, event),
  });
  liveClient = candidate;
  try {
    await candidate.start();
  } catch (error) {
    if (liveClient === candidate) {
      candidate.stop();
      liveClient = null;
      liveClientSiteKey = null;
      handleLiveError(error, { channel: "initial" });
      scheduleLiveRetry(siteKey);
    }
  }
}

function normalizeSeries(values, index) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = Math.max(max - min, 0.0001);
  const rowTop = 27 + index * 45;
  const rowHeight = 31;
  return values.map((value, pointIndex) => ({
    x: 38 + (700 * pointIndex) / Math.max(values.length - 1, 1),
    y: rowTop + rowHeight - ((value - min) / range) * rowHeight,
  }));
}

function pathFromPoints(points) {
  return points.map((point, index) => `${index === 0 ? "M" : "L"}${point.x.toFixed(2)} ${point.y.toFixed(2)}`).join(" ");
}

function renderCapabilityPreview(snapshot) {
  const preview = snapshot?.preview;
  if (!preview || !['image_grid', 'remote_grid', 'sonar_points'].includes(preview.kind)
    || !Array.isArray(preview.values) || !preview.values.length || preview.values.length > 100
    || !preview.values.every(value => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1)) return false;
  clear(dom.trendLegend);
  clear(dom.trendLines);
  document.querySelector('#trendHeadingLabel').textContent = `${snapshot.label}联调示意（非现场${snapshot.category === 'sonar' ? '采集' : '影像'}）`;
  document.querySelector('#trendHeadingHint').textContent = '结构化示例 · 非现场影像或检测结论';
  document.querySelector('.trend-grid').style.display = 'none';
  document.querySelector('.trend-axis-labels').style.visibility = 'hidden';
  dom.trendLegend.append(element('span', '', snapshot.summary ?? '联调示例'));
  const columns = 10;
  const rows = Math.ceil(preview.values.length / columns);
  preview.values.forEach((value, index) => {
    const sonar = preview.kind === 'sonar_points';
    const shape = document.createElementNS('http://www.w3.org/2000/svg', sonar ? 'circle' : 'rect');
    const x = 40 + (index % columns) * 68;
    const y = 12 + Math.floor(index / columns) * (144 / rows);
    const attrs = sonar ? {cx:x + value * 30, cy:y + 12, r:3 + value * 7}
      : {x,y,width:64,height:Math.max(6, 144 / rows - 4),rx:4};
    Object.entries(attrs).forEach(([key, v]) => shape.setAttribute(key, String(v)));
    shape.setAttribute('fill', value > 0.75 ? 'var(--grain-gold)' : 'var(--water-vein)');
    shape.setAttribute('opacity', String(0.25 + value * 0.75));
    dom.trendLines.append(shape);
  });
  return true;
}

function renderTrend(site, currentMetrics = visibleMetrics(site)) {
  document.querySelector('#trendHeadingLabel').textContent = '近 6 小时趋势';
  document.querySelector('#trendHeadingHint').textContent = '各指标独立量程 · 原始观测';
  document.querySelector('.trend-grid').style.display = '';
  document.querySelector('.trend-axis-labels').style.visibility = '';
  clear(dom.trendLegend);
  clear(dom.trendLines);

  currentMetrics.forEach((metric, index) => {
    const values = site.series[metric.key] ?? [];
    const legend = element("span", "", values.length
      ? `${metric.label} ${formatMetricValue(metric)}${metric.unit}`
      : `${metric.label} · 近6小时无观测`);
    const swatch = element("i", "");
    swatch.style.setProperty("--series-color", metric.color);
    legend.prepend(swatch);
    dom.trendLegend.append(legend);
    if (values.length === 0) return;

    const points = normalizeSeries(values, index);
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("class", "trend-line");
    path.setAttribute("d", pathFromPoints(points));
    path.style.setProperty("--series-color", metric.color);
    const latest = points.at(-1);
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("class", "trend-dot");
    dot.setAttribute("cx", String(latest.x));
    dot.setAttribute("cy", String(latest.y));
    dot.setAttribute("r", "4");
    dot.style.setProperty("--series-color", metric.color);
    dom.trendLines.append(path, dot);
  });
}

function renderDecision(site) {
  clear(dom.decisionBody);

  if (site.adviceAvailable === false) {
    const unavailable = element("div", "empty-decision");
    unavailable.append(
      element("span", "empty-symbol", "○"),
      element("strong", "", "建议服务暂未接入"),
      element("p", "", "原始监测数据仍正常展示；当前不能判断是否存在已审核建议。"),
    );
    dom.decisionBody.append(unavailable);
    return;
  }

  if (site.state !== "online") {
    const empty = element("div", "empty-decision");
    empty.append(
      element("span", "empty-symbol", "○"),
      element("strong", "", "基地尚未接入"),
      element("p", "", "实时数据接入后，已审核且有效的建议将在这里展示。"),
    );
    dom.decisionBody.append(empty);
    return;
  }

  const now = Date.now();
  const adviceItems = (Array.isArray(site.advice) ? site.advice : []).filter((advice) => {
    if (advice.review_status !== "APPROVED") return false;
    if (!advice.reviewer || !advice.reviewed_at) return false;
    const reviewedAt = Date.parse(advice.reviewed_at);
    const validFrom = Date.parse(advice.valid_from ?? "");
    const validUntil = Date.parse(advice.valid_until ?? "");
    return Number.isFinite(reviewedAt)
      && Number.isFinite(validFrom)
      && Number.isFinite(validUntil)
      && reviewedAt <= now
      && validFrom <= now
      && now <= validUntil;
  });

  if (adviceItems.length === 0) {
    const empty = element("div", "empty-decision");
    empty.append(
      element("span", "empty-symbol", "✓"),
      element("strong", "", "暂无已审核建议"),
      element("p", "", "原始监测数据正常展示；待审核内容不会进入客户大屏。"),
    );
    dom.decisionBody.append(empty);
    return;
  }

  const currentAdvice = adviceItems[0];
  const advice = element("article", "approved-advice");
  const heading = element("div", "approved-advice-heading");
  heading.append(
    element("span", "state-pill state-online", "已审核"),
    element("time", "", currentAdvice.reviewed_at ?? "审核时间未提供"),
  );
  const evidence = element("ul", "advice-evidence");
  (currentAdvice.evidence ?? []).forEach((item) => {
    if (!item || typeof item !== "object") return;
    const value = item.value === null || item.value === undefined ? "无值" : String(item.value);
    const unit = item.unit ? ` ${item.unit}` : "";
    const metric = metricLabels[item.code] ?? "监测指标";
    const quality = item.quality ? ` · ${qualityLabels[item.quality] ?? "质量待确认"}` : "";
    evidence.append(element("li", "", `${metric}：${value}${unit}${quality}`));
  });
  const meta = element("div", "advice-meta");
  meta.append(
    element("span", "", `有效至 ${currentAdvice.valid_until ?? "未提供"}`),
    element("span", "", "仅提供决策建议"),
  );
  advice.append(
    heading,
    element("h3", "", currentAdvice.title ?? "已审核建议"),
    element("p", "", currentAdvice.content ?? "建议详情暂不可用"),
    evidence,
    meta,
  );
  dom.decisionBody.append(advice);
}

function renderFeeding(site) {
  clear(dom.feedingBody);
  dom.feedingState.className = "state-pill state-disabled";
  dom.feedingState.textContent = site.state === "online" ? "自动执行未启用" : "等待基地接入";

  const primary = element("div", "feeding-primary");
  primary.append(
    element("span", "", "建议投喂量"),
    element("strong", "", "—"),
    element("small", "", site.state === "online" ? "暂无有效且已审核的投喂建议" : "基地尚未接入实时数据"),
  );

  const statusList = element("dl", "feeding-status-list");
  const states = site.state === "online"
    ? [["安全校验", "等待建议"], ["审核状态", "暂无记录"], ["命令状态", "未下发"], ["设备回执", "未接入"]]
    : [["安全校验", "不可用"], ["审核状态", "暂无记录"], ["命令状态", "未下发"], ["设备回执", "未接入"]];

  states.forEach(([label, value]) => {
    const row = document.createElement("div");
    row.append(element("dt", "", label), element("dd", "", value));
    statusList.append(row);
  });
  dom.feedingBody.append(primary, statusList);
}

function renderAlerts(site) {
  clear(dom.alertList);
  dom.alertSummary.textContent = site.alerts.length > 0 ? `${site.alerts.length} 项待处置` : "当前无待处置提醒";

  if (site.alerts.length === 0) {
    const empty = element("div", "empty-decision");
    empty.append(
      element("span", "empty-symbol", "✓"),
      element("strong", "", site.state === "online" ? "当前无待处置提醒" : "基地尚未接入"),
      element("p", "", site.state === "online" ? "新的提醒将按严重程度和发生时间排序。" : "接入实时数据后显示告警与处置记录。"),
    );
    dom.alertList.append(empty);
    return;
  }

  site.alerts.forEach((alert) => {
    const item = element("article", `alert-item alert-item--${alert.severity}`);
    const copy = element("div", "alert-copy");
    copy.append(element("strong", "", alert.title), element("span", "", alert.detail));
    item.append(
      element("span", "alert-level", alert.level),
      copy,
      element("time", "alert-time", alert.time),
    );
    dom.alertList.append(item);
  });
}

function renderQuality(site) {
  clear(dom.qualityBody);
  if (site.qualityAvailable === false) {
    dom.qualityBatch.textContent = "检测服务暂未接入";
    const unavailable = element("div", "quality-empty");
    const copy = document.createElement("div");
    copy.append(
      element("strong", "", "检测档案暂不可用"),
      element("p", "", "实时指标仍正常展示；当前无法读取检测报告。"),
    );
    unavailable.append(element("span", "", "◇"), copy);
    dom.qualityBody.append(unavailable);
    return;
  }
  dom.qualityBatch.textContent = site.quality.length > 0 ? "当前批次" : "当前无活动报告";

  if (site.quality.length === 0) {
    const empty = element("div", "quality-empty");
    const copy = document.createElement("div");
    copy.append(
      element("strong", "", site.state === "online" ? "暂无检测记录" : "基地尚未接入"),
      element("p", "", site.state === "online"
        ? "检测建档后展示批次、机构、采样时间、报告状态与结论。"
        : "基地接入并建立生产批次后展示检测档案。"),
    );
    empty.append(element("span", "", "◇"), copy);
    const types = element("div", "quality-types");
    recordCatalog.forEach((label) => types.append(element("span", "", label)));
    dom.qualityBody.append(empty, types);
    return;
  }

  const records = element("div", "quality-record-list");
  site.quality.forEach((record) => {
    const item = element("article", "quality-record");
    const heading = element("div", "quality-record-heading");
    const resultLabel = record.result ?? inspectionStatusLabels[record.result_status] ?? "待确认";
    const resultClass = record.result_status === "PASS"
      ? "state-online"
      : record.result_status === "FAIL"
        ? "state-risk"
        : record.result_status === "PENDING"
          ? "state-planned"
          : "state-attention";
    heading.append(
      element("strong", "", inspectionTypeLabels[record.inspection_type] ?? "检测记录"),
      element("span", `state-pill ${resultClass}`, resultLabel),
    );
    const details = element("dl", "quality-record-meta");
    [
      ["批次", record.batch_code ?? "未提供"],
      ["机构", record.laboratory ?? "未提供"],
      ["采样时间", record.sampled_at ?? "未提供"],
      ["报告时间", record.reported_at ?? "未提供"],
    ].forEach(([label, value]) => {
      const row = document.createElement("div");
      row.append(element("dt", "", label), element("dd", "", value));
      details.append(row);
    });
    item.append(heading, details);
    records.append(item);
  });
  dom.qualityBody.append(records);
}

function renderSite(siteKey, announce = true) {
  const site = sites[siteKey];
  if (!site) return;
  if (selectedSiteKey !== siteKey) {
    metricPage = 0;
    selectedCapability = null;
    metricRotationAfter = Date.now() + METRIC_ROTATION_MS;
  }
  selectedSiteKey = siteKey;
  dom.siteSelect.value = siteKey;
  for (const option of dom.siteSelect.options) option.dataset.stationCode = siteApiStationIds[option.value] ?? option.value;
  renderMap(siteKey, site);
  renderCapabilities(site);
  renderMetrics(site);
  renderDecision(site);
  renderFeeding(site);
  renderAlerts(site);
  renderQuality(site);
  if (site.state !== "online") {
    dom.connectionLabel.textContent = "当前基地等待接入";
  } else {
    const latestIso = Object.entries(window.__dashboardV2Audit.lastUpdated)
      .filter(([key, value]) => key.startsWith(`${siteKey}.`) && value)
      .map(([, value]) => value)
      .sort()
      .at(-1);
    dom.connectionLabel.textContent = latestIso
      ? `数据更新 ${clockFormat.format(new Date(latestIso))}`
      : "数据按周期更新";
  }

  if (announce) {
    dom.siteAnnouncer.textContent = `当前查看已切换为${site.name}，状态${site.stateLabel}`;
  }
  window.__dashboardV2Audit.selectedSite = selectedSiteKey;
  window.dispatchEvent(new CustomEvent("huahai:site-selected", { detail: { siteKey } }));
}

function updateClock() {
  const now = new Date();
  dom.clock.dateTime = now.toISOString();
  dom.clock.textContent = clockFormat.format(now);
}

function toggleTheme() {
  const root = document.documentElement;
  const next = root.dataset.theme === "dark" ? "light" : "dark";
  root.dataset.theme = next;
  dom.themeToggle.setAttribute("aria-label", next === "dark" ? "切换到浅色主题" : "切换到深色主题");
}

document.querySelectorAll(".map-marker").forEach((marker) => {
  marker.addEventListener("click", () => {
    const siteKey = marker.dataset.site;
    renderSite(siteKey);
    if (apiDataModeRequested) void connectLiveSite(siteKey);
  });
  marker.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    const siteKey = marker.dataset.site;
    renderSite(siteKey);
    if (apiDataModeRequested) void connectLiveSite(siteKey);
  });
});

function moveFocusToMap() {
  const target = document.querySelector("#baseMap");
  if (!target) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: "start", behavior: "auto" });
  history.replaceState(null, "", "#baseMap");
}

const skipLink = document.querySelector(".skip-link");
skipLink?.addEventListener("click", (event) => {
  event.preventDefault();
  moveFocusToMap();
});
skipLink?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  moveFocusToMap();
});

dom.themeToggle.addEventListener("click", toggleTheme);
dom.metricPrevious.addEventListener("click", () => moveMetricPage(-1));
dom.metricNext.addEventListener("click", () => moveMetricPage(1));
document.querySelector('#metricShowAll').addEventListener('click', () => {
  selectedCapability = null;
  metricPage = 0;
  renderCapabilities(sites[selectedSiteKey]);
  renderMetrics(sites[selectedSiteKey]);
});
dom.metricRotation.addEventListener("click", () => {
  metricRotationPaused = !metricRotationPaused;
  metricRotationAfter = Date.now() + METRIC_ROTATION_MS;
  renderMetrics(sites[selectedSiteKey]);
});
dom.siteSelect.addEventListener("change", (event) => {
  const siteKey = event.target.value;
  renderSite(siteKey);
  if (apiDataModeRequested) void connectLiveSite(siteKey);
});

const previewSchedulerEnabled = !apiDataModeRequested
  && sourceMode === "preview"
  && isLocalPreviewContext();
if (apiDataModeRequested || !previewSchedulerEnabled) failClosedWithoutLiveData();

const previewMetricEntries = Object.entries(sites).flatMap(([siteKey, site]) => (
  site.metrics.map((metric) => ({ siteKey, metric }))
));

window.__dashboardV2Audit = {
  dataSource: apiDataModeRequested
    ? "ecs-api-pending"
    : (previewSchedulerEnabled ? "deterministic-preview" : "not-connected"),
  selectedSite: selectedSiteKey,
  registeredSites: Object.keys(sites).length,
  connectedSites: Object.values(sites).filter((site) => site.state === "online").length,
  usesRandomValues: false,
  usesWholeCanvasScale: false,
  previewSchedulerEnabled,
  acceleration: PREVIEW_ACCELERATION,
  vectorMapLoaded: false,
  vectorFeatureCount: 0,
  mapZoomScale: 1,
  refreshCounts: Object.fromEntries(previewMetricEntries.map(({ siteKey, metric }) => [`${siteKey}.${metric.key}`, 0])),
  lastUpdated: {},
  lastError: null,
  schedules: Object.fromEntries(previewMetricEntries.map(({ siteKey, metric }) => [
    `${siteKey}.${metric.key}`,
    {
      code: metric.code,
      displayMinutes: metric.displayIntervalMinutes,
      effectiveMs: (metric.displayIntervalMinutes * 60 * 1000) / PREVIEW_ACCELERATION,
    },
  ])),
};

renderOverview();
renderSite(selectedSiteKey, false);
setupMapInteractions();
loadVectorMap();
updateClock();
setInterval(updateClock, 1000);
setInterval(() => {
  if (metricRotationPaused || document.hidden || Date.now() < metricRotationAfter) return;
  if (dom.metricPager.matches(":hover") || dom.metricPager.contains(document.activeElement)) return;
  moveMetricPage(1, false);
}, 1000);
if (previewSchedulerEnabled) startPreviewScheduler();
if (apiDataModeRequested) void connectLiveSite(selectedSiteKey);
