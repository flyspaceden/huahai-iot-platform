#!/usr/bin/env node

import { readFileSync, statSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const projectDir = dirname(fileURLToPath(import.meta.url));
const requiredFiles = Object.freeze({
  html: "index.html",
  css: "styles.css",
  js: "app.js",
  client: "huahai-dashboard-client.js",
});

const checks = [];

function record(name, passed, detail) {
  checks.push({ name, passed: Boolean(passed), detail });
}

function readRequiredFile(key, fileName) {
  const filePath = join(projectDir, fileName);
  try {
    const stat = statSync(filePath);
    const content = readFileSync(filePath, "utf8");
    record(`文件存在：${fileName}`, stat.isFile() && content.trim().length > 0, `${content.length} 字节`);
    return content;
  } catch (error) {
    record(`文件存在：${fileName}`, false, error.message);
    return "";
  }
}

function compact(value) {
  return value.replace(/\s+/g, " ").trim();
}

function visibleHtmlText(html) {
  return compact(
    html
      .replace(/<!--[\s\S]*?-->/g, " ")
      .replace(/<script\b[\s\S]*?<\/script>/gi, " ")
      .replace(/<style\b[\s\S]*?<\/style>/gi, " ")
      .replace(/<[^>]+>/g, " ")
      .replace(/&nbsp;/gi, " ")
      .replace(/&middot;/gi, "·")
      .replace(/&amp;/gi, "&")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">")
      .replace(/&quot;/gi, '"')
      .replace(/&#39;/gi, "'"),
  );
}

function cssBlocks(css) {
  const blocks = [];
  const pattern = /([^{}]+)\{([^{}]*)\}/g;
  let match;
  while ((match = pattern.exec(css)) !== null) {
    blocks.push({ selector: compact(match[1]), declarations: match[2] });
  }
  return blocks;
}

function hasMinimumTarget(css, selectorPattern) {
  return cssBlocks(css).some(({ selector, declarations }) => {
    if (!selectorPattern.test(selector)) return false;
    const width = /(?:^|;)\s*(?:min-)?width\s*:\s*(\d+(?:\.\d+)?)px\b/i.exec(declarations)?.[1];
    const height = /(?:^|;)\s*(?:min-)?height\s*:\s*(\d+(?:\.\d+)?)px\b/i.exec(declarations)?.[1];
    return Number(width) >= 44 && Number(height) >= 44;
  });
}

const sources = Object.fromEntries(
  Object.entries(requiredFiles).map(([key, fileName]) => [key, readRequiredFile(key, fileName)]),
);

const vectorMapPath = join(projectDir, "china-provinces.geojson");
let vectorMapHash = "";
let vectorMapBytes = 0;
try {
  const mapBytes = readFileSync(vectorMapPath);
  vectorMapBytes = mapBytes.byteLength;
  vectorMapHash = createHash("sha256").update(mapBytes).digest("hex");
} catch {
  vectorMapHash = "";
}
record(
  "中国省级行政区划矢量文件完整",
  vectorMapHash === "99adfeded5223848bbe37a0a12f8023e11ee12161c7800521c27db42fdeac275",
  vectorMapHash ? `${vectorMapBytes} 字节；SHA-256 ${vectorMapHash}` : "矢量文件不存在或不可读",
);

const { html, css, js, client } = sources;
const visibleText = visibleHtmlText(html);
const combinedUiSource = `${html}\n${js}`;

const titleMatch = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(html);
const expectedTitle = "华海AI农业指挥大屏";
record(
  "HTML 标题正确",
  compact(titleMatch?.[1] ?? "") === expectedTitle,
  titleMatch ? `实际：${compact(titleMatch[1])}` : "未找到 <title>",
);

record(
  "地图标题为中国AI农业基地运营地图",
  visibleText.includes("中国AI农业基地运营地图"),
  visibleText.includes("中国AI农业基地运营地图") ? "标题已更新" : "缺少新版地图标题",
);

const standardMapReady = html.includes('id="chinaVectorMap"')
  && html.includes('viewBox="0 0 800 604"')
  && js.includes('fetch("./china-provinces.geojson?v=20260831-8"')
  && js.includes("siteCoordinates")
  && js.includes("positionMapMarkers(project)")
  && !html.includes("standard-china-map-source.jpg");
record(
  "地图使用同投影SVG矢量行政区划",
  standardMapReady,
  standardMapReady ? "35要素GeoJSON生成SVG，基地经纬度使用同一投影" : "矢量地图或点位投影链路不完整",
);

record(
  "静态资源使用发布版本参数",
  html.includes('href="./styles.css?v=20260905-eight1"') && html.includes('src="./app.js?v=20260907-aqua2"'),
  "避免浏览器继续使用旧版样式或脚本",
);

const addedBaseTokens = [
  "阳江海水养殖基地",
  "茂名特色种植基地",
  "贵阳山地农业基地",
  "桂林稻渔综合基地",
  'data-site="yangjiang"',
  'data-site="maoming"',
  'data-site="guizhou"',
  'data-site="guilin"',
  "yangjiang_do",
  "maoming_soil_moisture",
  "guizhou_air_temperature",
  "guilin_water_temperature",
];
const missingAddedBaseTokens = addedBaseTokens.filter((token) => !combinedUiSource.includes(token));
record(
  "阳江茂名贵州桂林拥有独立基地与观测序列",
  missingAddedBaseTokens.length === 0,
  missingAddedBaseTokens.length === 0 ? "4个地图点、4套基地档案和12项独立指标齐全" : `缺少：${missingAddedBaseTokens.join("、")}`,
);

const safeHtmlDefaults = [
  /id=["']connectedCount["']>0<\/strong>/i,
  /id=["']gatewayCount["']>0<\/strong>/i,
  /id=["']headerSiteState["'][^>]*>等待数据<\/em>/i,
  /id=["']connectionLabel["']>等待数据接入<\/span>/i,
  /id=["']trendWrap["'][^>]*\bhidden\b/i,
  /id=["']metricsEmpty["'](?![^>]*\bhidden\b)/i,
];
const missingSafeHtmlDefaults = safeHtmlDefaults.filter((pattern) => !pattern.test(html));
record(
  "HTML 在脚本失败时默认等待数据",
  missingSafeHtmlDefaults.length === 0,
  missingSafeHtmlDefaults.length === 0 ? "0 接入、0 终端、无趋势并显示等待状态" : `缺少 ${missingSafeHtmlDefaults.length} 项失败关闭默认值`,
);

const informationTypes = Object.freeze([
  "土壤",
  "水体",
  "饲料",
  "空气",
  "气候",
  "声纳",
  "图像",
  "遥感",
  "病毒病菌",
  "动物 DNA",
  "植物 DNA",
  "无抗",
  "药残",
]);
const missingInformationTypes = informationTypes.filter((label) => !combinedUiSource.includes(label));
record(
  "13 类感知与检测信息齐全",
  missingInformationTypes.length === 0,
  missingInformationTypes.length === 0 ? informationTypes.join("、") : `缺少：${missingInformationTypes.join("、")}`,
);

// These terms expose implementation/test internals and must not appear in customer-facing copy.
const forbiddenVisibleTerms = Object.freeze([
  "模拟",
  "Mock",
  "mock",
  "测试数据",
  "网关与数据链路",
  "最近一条协议包",
  "协议频率执行",
  "在线网关",
  "协议有效指标",
  "首期冻结指标字典",
  "JSONL",
  "WebSocket",
  "TDengine",
  "PostgreSQL",
]);
const visibleForbiddenHits = forbiddenVisibleTerms.filter((term) => visibleText.includes(term));
const generatedCopyForbiddenHits = forbiddenVisibleTerms.filter((term) => js.includes(term));
const forbiddenHits = [...new Set([...visibleForbiddenHits, ...generatedCopyForbiddenHits])];
record(
  "客户可见文案不暴露工程或测试术语",
  forbiddenHits.length === 0,
  forbiddenHits.length === 0 ? "未命中禁用词" : `命中：${forbiddenHits.join("、")}`,
);

record(
  "JavaScript 不生成随机观测",
  !/\bMath\s*\.\s*random\s*\(/.test(`${js}\n${client}`),
  /\bMath\s*\.\s*random\s*\(/.test(`${js}\n${client}`) ? "发现 Math.random()" : "未发现 Math.random()",
);

const apiModeTokens = [
  'import { HuahaiDashboardClient } from "./huahai-dashboard-client.js?v=20260905-eight1"',
  'sourceMode === "api"',
  "productionDashboardHost",
  'window.location.pathname.startsWith("/screen-api/")',
  "previewSchedulerEnabled = !apiDataModeRequested",
  'sourceMode === "preview"',
  'dataSource = "ecs-api"',
  'dataSource = "ecs-api-unavailable"',
  "void connectLiveSite(selectedSiteKey)",
  "if (apiDataModeRequested) void connectLiveSite(siteKey)",
  'metric.freshness = "数据暂不可用"',
  "liveClient = null",
  "scheduleLiveRetry",
  "handleLiveConnection",
  'event.state === "reconnecting"',
];
const missingApiModeTokens = apiModeTokens.filter((token) => !js.includes(token));
const adapterTokens = [
  "/api/iot/v1/metrics",
  "/api/iot/v1/stations",
  "/api/iot/v1/dashboard/stream",
  "display_interval_seconds",
  'event.event !== "telemetry.enqueued"',
];
const missingAdapterTokens = adapterTokens.filter((token) => !client.includes(token));
record(
  "内部API模式显式启用且失败时不回退本地序列",
  missingApiModeTokens.length === 0 && missingAdapterTokens.length === 0,
  missingApiModeTokens.length === 0 && missingAdapterTokens.length === 0
    ? "仅 ?source=api 启用；读取REST/WSS；API不可用时显示不可用"
    : `页面缺少：${missingApiModeTokens.join("、") || "无"}；适配器缺少：${missingAdapterTokens.join("、") || "无"}`,
);

const deterministicScheduleTokens = [
  "PREVIEW_ACCELERATION = 60",
  "startPreviewScheduler",
  "previewValues",
  "refreshCounts",
  "isLocalPreviewContext",
  "isHuahaiDashboardHost",
  "failClosedWithoutLiveData",
  "if (previewSchedulerEnabled) startPreviewScheduler()",
];
const missingScheduleTokens = deterministicScheduleTokens.filter((token) => !js.includes(token));
const scheduleBindings = Object.freeze([
  { code: 41206, label: "溶解氧", displayMinutes: 5 },
  { code: 41201, label: "水温", displayMinutes: 10 },
  { code: 41202, label: "pH", displayMinutes: 30 },
]);
const invalidScheduleBindings = scheduleBindings.filter(({ code, displayMinutes }) => {
  const bindingPattern = new RegExp(
    `code\\s*:\\s*${code},(?:(?!\\bcode\\s*:)[\\s\\S])*?displayIntervalMinutes\\s*:\\s*${displayMinutes},`,
  );
  return !bindingPattern.test(js);
});
record(
  "水质指标按展示周期确定性刷新",
  missingScheduleTokens.length === 0 && invalidScheduleBindings.length === 0,
  missingScheduleTokens.length === 0 && invalidScheduleBindings.length === 0
    ? "溶解氧5分钟、水温10分钟、pH30分钟；华海正式域名统一启用展示刷新"
    : `缺少能力：${missingScheduleTokens.join("、") || "无"}；绑定错误：${invalidScheduleBindings.map(({ label }) => label).join("、") || "无"}`,
);

const feedingFormulaPatterns = Object.freeze([
  { label: "投喂计算函数", pattern: /(?:function\s+|\bconst\s+)\w*(?:calculate|compute|calc)\w*(?:feed|feeding)\w*/i },
  { label: "投喂量算术赋值", pattern: /(?:const|let|var)\s+\w*(?:feed|feeding)\w*(?:amount|quantity|kg)?\s*=\s*[^;\n]*(?:\*|\/|\+|-)/i },
  { label: "生物量/鱼量前端公式", pattern: /(?:biomass|fishCount|fishWeight|feedRate)\s*(?:\*|\/|\+|-|=)/i },
  { label: "中文投喂计算逻辑", pattern: /(?:计算|估算)[^\n;]{0,24}(?:投喂量|饲料量)|(?:投喂量|饲料量)[^\n;]{0,24}(?:计算|估算)/ },
]);
const feedingFormulaHits = feedingFormulaPatterns.filter(({ pattern }) => pattern.test(js)).map(({ label }) => label);
record(
  "浏览器端不计算投喂量",
  feedingFormulaHits.length === 0,
  feedingFormulaHits.length === 0 ? "仅展示服务端建议/空状态" : `命中：${feedingFormulaHits.join("、")}`,
);

const adviceGateTokens = [
  'advice.review_status !== "APPROVED"',
  "advice.reviewer",
  "advice.reviewed_at",
  "advice.valid_from",
  "advice.valid_until",
];
const missingAdviceGateTokens = adviceGateTokens.filter((token) => !js.includes(token));
record(
  "建议展示再次执行审核与有效期门禁",
  missingAdviceGateTokens.length === 0,
  missingAdviceGateTokens.length === 0 ? "APPROVED、审核身份、审核时间和有效期齐全" : `缺少：${missingAdviceGateTokens.join("、")}`,
);

const inspectionContractTokens = [
  "inspection_type",
  "result_status",
  "batch_code",
  "sampled_at",
  "reported_at",
];
const missingInspectionTokens = inspectionContractTokens.filter((token) => !js.includes(token));
record(
  "检测正向分支使用真实API字段",
  missingInspectionTokens.length === 0,
  missingInspectionTokens.length === 0 ? "InspectionSummary字段齐全" : `缺少：${missingInspectionTokens.join("、")}`,
);

const userFacingMappingTokens = [
  "metricLabels",
  "qualityLabels",
  "inspectionTypeLabels",
  "inspectionStatusLabels",
];
const missingMappingTokens = userFacingMappingTokens.filter((token) => !js.includes(token));
record(
  "内部编码和枚举映射为用户语言",
  missingMappingTokens.length === 0,
  missingMappingTokens.length === 0 ? "指标、质量、检测类型和结果均有映射" : `缺少：${missingMappingTokens.join("、")}`,
);

const fixedCanvasHits = [];
if (/(?:^|[;{])\s*(?:width|min-width|max-width)\s*:\s*1920px\b/i.test(css)) fixedCanvasHits.push("1920px 固定画布宽度");
if (/(?:^|[;{])\s*(?:height|min-height|max-height)\s*:\s*1080px\b/i.test(css)) fixedCanvasHits.push("1080px 固定画布高度");
const shellScaleHit = cssBlocks(css).some(({ selector, declarations }) => {
  const wholePageSelector = /(?:^|[\s,>])(?:html|body|main|#app|\.app-shell|\.dashboard|\.dashboard-grid)(?:$|[\s,:.#>])/i.test(selector);
  return wholePageSelector && /transform\s*:\s*[^;]*(?:scale|matrix)\s*\(/i.test(declarations);
});
if (shellScaleHit) fixedCanvasHits.push("页面级 transform 缩放");
record(
  "CSS 未使用固定 1920×1080 整体缩放画布",
  fixedCanvasHits.length === 0,
  fixedCanvasHits.length === 0 ? "采用响应式布局" : `命中：${fixedCanvasHits.join("、")}`,
);

const breakpointChecks = Object.freeze([
  { label: "1600", pattern: /@media\s*\([^)]*min-width\s*:\s*1600px[^)]*\)/i },
  { label: "1024", pattern: /@media\s*\([^)]*min-width\s*:\s*1024px[^)]*\)/i },
  { label: "767", pattern: /@media\s*\([^)]*max-width\s*:\s*767px[^)]*\)/i },
]);
const missingBreakpoints = breakpointChecks.filter(({ pattern }) => !pattern.test(css)).map(({ label }) => label);
record(
  "CSS 包含 1600 / 1024 / 767 响应断点",
  missingBreakpoints.length === 0,
  missingBreakpoints.length === 0 ? "三档断点齐全" : `缺少：${missingBreakpoints.join("、")}`,
);

const landscapeCommandMode = /@media\s*\([^)]*orientation\s*:\s*landscape[^)]*\)[^{]*and\s*\([^)]*min-width\s*:\s*1280px/i.test(css)
  && /height\s*:\s*calc\(100vh\s*-\s*158px\)/i.test(css)
  && /grid-template-areas\s*:[^;}]*"capabilities map actions"[^;}]*"quality metrics actions"/i.test(css);
record(
  "1280以上横屏使用一屏指挥布局",
  landscapeCommandMode,
  landscapeCommandMode ? "三栏两行且高度绑定视口" : "缺少横屏一屏布局门禁",
);

const trendAxisReadable = html.includes('class="trend-axis-labels"')
  && !html.includes('class="trend-axis"');
record(
  "趋势时间轴使用12px HTML标签",
  trendAxisReadable,
  trendAxisReadable ? "时间标签不随SVG整体缩小" : "时间标签仍位于SVG内部",
);

const openingButtons = html.match(/<button\b[^>]*>/gi) ?? [];
const mapButtons = openingButtons.filter((tag) => /\bclass\s*=\s*["'][^"']*\bmap-marker\b/i.test(tag));
const invalidMapButtons = mapButtons.filter((tag) => (
  !/\btype\s*=\s*["']button["']/i.test(tag)
  || !/\bdata-site\s*=\s*["'][^"']+["']/i.test(tag)
  || !/\baria-label\s*=\s*["'][^"']+["']/i.test(tag)
  || !/\baria-pressed\s*=\s*["'](?:true|false)["']/i.test(tag)
));
record(
  "地图基地使用可访问按钮并维护 aria-pressed",
  mapButtons.length >= 5 && invalidMapButtons.length === 0,
  `地图按钮 ${mapButtons.length} 个；不合格 ${invalidMapButtons.length} 个`,
);

const sitePickerReady = /<select\b[^>]*id=["']siteSelect["'][^>]*>/i.test(html)
  && js.includes('dom.siteSelect.addEventListener("change"')
  && /\.site-picker select\s*\{[\s\S]*?min-height\s*:\s*44px/i.test(css);
record(
  "十基地提供44px备用选择器",
  sitePickerReady,
  sitePickerReady ? "地图点与基地下拉框均可切换当前基地" : "缺少可访问的基地选择器",
);

const mapZoomReady = ["mapZoomIn", "mapZoomOut", "mapZoomReset", "mapZoomLevel", "mapPanZoom"]
  .every((id) => html.includes(`id="${id}"`))
  && ["zoomMap", "resetMapView", "setupMapInteractions", 'addEventListener("wheel"', 'addEventListener("pointermove"']
    .every((token) => js.includes(token));
record(
  "矢量地图支持缩放复位与拖动",
  mapZoomReady,
  mapZoomReady ? "按钮、滚轮、双击和指针拖动链路齐全" : "地图缩放或拖动链路不完整",
);

const fullMapViewportReady = /\.standard-map-shell\s*\{[\s\S]*?inset\s*:\s*10px\s+12px\s+14px\s+12px/i.test(css)
  && /\.standard-map-canvas\s*\{[\s\S]*?width\s*:\s*100%/i.test(css)
  && js.includes("positionMapMarkers();");
record(
  "地图缩放视口占满整个长方形",
  fullMapViewportReady,
  fullMapViewportReady ? "地图画布覆盖完整面板，点位按实际渲染留白重新定位" : "地图仍可能受中间窄画布限制",
);

const capabilityTextBlock = cssBlocks(css).find(({ selector }) => selector === ".capability-copy span")?.declarations ?? "";
const capabilityTextComplete = /white-space\s*:\s*normal/i.test(capabilityTextBlock)
  && /overflow-wrap\s*:\s*anywhere/i.test(capabilityTextBlock)
  && !/text-overflow\s*:\s*ellipsis/i.test(capabilityTextBlock);
record(
  "感知能力详情完整换行显示",
  capabilityTextComplete,
  capabilityTextComplete ? "取消单行省略号并允许卡片内换行" : "详情仍可能被省略或截断",
);

const capabilityAllVisibleReady = !html.includes("capabilityScrollPrev")
  && !js.includes("scrollCapabilities")
  && /\.capability-list\s*\{[\s\S]*?grid-template-columns\s*:\s*repeat\(2,[\s\S]*?overflow\s*:\s*visible/i.test(css);
record(
  "八类感知能力固定两列四行显示",
  capabilityAllVisibleReady,
  capabilityAllVisibleReady ? "无需横向滚动，8类卡片同时可见" : "感知卡仍可能依赖横向滚动或被裁切",
);

const liveRegions = html.match(/\baria-live\s*=\s*["'](?:polite|assertive)["']/gi) ?? [];
record("页面包含 aria-live 状态播报", liveRegions.length > 0, `找到 ${liveRegions.length} 个 live region`);

const skipTargetReady = /id\s*=\s*["']baseMap["'][^>]*tabindex\s*=\s*["']-1["']/i.test(html)
  && js.includes("moveFocusToMap");
record(
  "跳转链接把键盘焦点交给地图",
  skipTargetReady,
  skipTargetReady ? "地图可程序化聚焦并有明确处理函数" : "缺少 tabindex=-1 或焦点处理函数",
);

const reducedMotionBlock = /@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{[\s\S]*?(?:animation-duration|animation\s*:|transition-duration|transition\s*:)[\s\S]*?\}/i.test(css);
record(
  "CSS 尊重 prefers-reduced-motion",
  reducedMotionBlock,
  reducedMotionBlock ? "已提供减弱动效覆盖" : "未找到有效的 reduce 规则",
);

const normalUpdateColors = /\.connection-dot\s*\{[\s\S]*?background\s*:\s*var\(--seedling\)/i.test(css)
  && /@keyframes\s+marker-pulse\s*\{[\s\S]*?var\(--water-vein\)/i.test(css);
record(
  "正常连接与数据到达不占用需关注色",
  normalUpdateColors,
  normalUpdateColors ? "连接使用生命绿，数据脉冲使用水脉青" : "正常刷新仍可能使用金色风险语义",
);

const iconTarget = hasMinimumTarget(css, /(?:^|[\s,>])\.icon-button(?:$|[\s,:.#>])/i);
const sitePickerTarget = hasMinimumTarget(css, /(?:^|[\s,>])\.site-picker select(?:$|[\s,:.#>])/i);
record(
  "主要交互目标至少 44×44px",
  iconTarget && sitePickerTarget,
  `主题按钮：${iconTarget ? "通过" : "不足"}；基地选择器：${sitePickerTarget ? "通过" : "不足"}`,
);

const riskAlertReady = css.includes(".alert-item--risk")
  && css.includes("border-left-color: var(--risk)")
  && /total\s*\+\s*site\.alerts\.length/.test(js);
record(
  "严重告警进入总数并使用风险色",
  riskAlertReady,
  riskAlertReady ? "计数与视觉语义齐全" : "缺少严重告警计数或风险样式",
);

const idPattern = /\bid\s*=\s*["']([^"']+)["']/gi;
const idCounts = new Map();
let idMatch;
while ((idMatch = idPattern.exec(html)) !== null) {
  idCounts.set(idMatch[1], (idCounts.get(idMatch[1]) ?? 0) + 1);
}
const duplicateIds = [...idCounts.entries()].filter(([, count]) => count > 1).map(([id, count]) => `${id}×${count}`);
record(
  "HTML id 全局唯一",
  duplicateIds.length === 0,
  duplicateIds.length === 0 ? `检查 ${idCounts.size} 个 id` : `重复：${duplicateIds.join("、")}`,
);

const passedCount = checks.filter(({ passed }) => passed).length;
const failed = checks.filter(({ passed }) => !passed);

console.log(`华海AI农业指挥大屏 V2 静态验收：${passedCount}/${checks.length} 通过`);
for (const check of checks) {
  console.log(`${check.passed ? "✓" : "✗"} ${check.name} — ${check.detail}`);
}

if (failed.length > 0) {
  console.error(`\n验收失败：${failed.length} 项。`);
  process.exitCode = 1;
} else {
  console.log("\n验收通过。未执行浏览器视觉回归或真实 API 联调。");
}
