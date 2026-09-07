import { species, stages, readingsFor } from './aquaculture-demo-data.js?v=20260907-aqua2';
import { evaluate, ruleFor } from './aquaculture-alert-engine.js?v=20260907-aqua2';

const $ = id => document.getElementById(id);
const labels = { normal: '正常', attention: '关注', candidate: '超限待确认', active: '持续预警', critical: '严重', recovering: '恢复观察', recovered: '已恢复', stale: '采样中断', quality: '数据质量异常' };
const states = new Map(species.map((fish, i) => [fish.id, { stage: i === 0 ? 2 : i === 1 ? 3 : i === 2 ? 2 : 0, run: 1, ack: null, log: [] }]));
let selected = species[0], timer = null, linking = false, opener = null;
let currentBase = $('siteSelect').value;
const make = (tag, className, text) => {
  const node = document.createElement(tag); node.className = className;
  if (text != null) node.textContent = text;
  return node;
};
const fmt = value => Number(value).toFixed(2).replace(/\.?0+$/, '');
const stamp = ms => {
  const minutes = 9 * 60 + Math.floor(ms / 60_000);
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`;
};
const range = metric => metric.min != null && metric.max != null ? `${metric.min}–${metric.max}` : metric.min != null ? `≥${metric.min}` : `≤${metric.max}`;
const stageTime = stage => (stage.end * 5 + (stage.stale ? 10 : 0)) * 60_000;
const result = fish => {
  const stage = stages[states.get(fish.id).stage];
  return evaluate(readingsFor(fish, stage.end), ruleFor(fish), stageTime(stage));
};
const baseName = key => [...$('siteSelect').options].find(option => option.value === key)?.textContent ?? '未绑定基地';

const entry = make('div', 'aqua-entry');
const intro = make('div', 'aqua-entry-copy');
intro.append(make('strong', '', '水产预警'), make('span', 'aqua-source', '演示数据'));
const launch = make('button', 'aqua-button', '查看四鱼种预警'); launch.type = 'button';
const previews = make('div', 'aqua-preview-list');
entry.append(intro, make('p', 'aqua-summary'), previews, launch);
document.querySelector('.alerts-panel').append(entry);
const top = make('button', 'aqua-button aqua-top', '水产预警演示'); top.type = 'button';
document.querySelector('.header-actions').prepend(top);
const dialog = make('dialog', 'aqua-dialog');
dialog.id = 'aquaDialog'; dialog.setAttribute('aria-labelledby', 'aquaTitle');
dialog.innerHTML = `<header class="aqua-heading"><div><p>华海农科 · 指挥大屏</p><h2 id="aquaTitle">水产预警与处置</h2></div><div class="aqua-heading-actions"><span class="aqua-source">演示数据</span><button type="button" class="aqua-button" id="aquaClose">返回大屏</button></div></header>
<p class="aqua-disclosure">四鱼种场景回放 · 读数与处置仅用于展示，不代表现场采样。时间轴为演示时间。</p>
<p id="aquaContext" class="aqua-context"></p>
<nav class="aqua-fish-tabs" aria-label="选择鱼种" id="aquaFishTabs"></nav>
<div class="aqua-workspace"><section class="aqua-observations"><div class="aqua-pond-heading"><div><h3 id="aquaPond"></h3><p id="aquaBase"></p></div><span class="aqua-status" id="aquaStatus" role="status" aria-live="polite"></span></div>
<section class="aqua-scenarios"><div class="aqua-chart-heading"><h3>演示场景</h3><span id="aquaRun"></span></div><div id="aquaStages" class="aqua-stage-buttons"></div><div class="aqua-playback"><button class="aqua-button" id="aquaPlay">完整回放（正常至恢复）</button><button class="aqua-button" id="aquaReset">重置当前鱼种</button><span>每 3 秒推进一个场景；采样中断单独查看</span></div></section>
<div class="aqua-metrics" id="aquaMetrics"></div><section class="aqua-chart-panel"><div class="aqua-chart-heading"><h3 id="aquaChartTitle"></h3><span id="aquaTime"></span></div><div id="aquaChart"></div><p class="aqua-muted">虚线为展演预警边界；恢复需重新进入范围并稳定 10 分钟。</p></section></section>
<aside class="aqua-response"><section><h3>预警证据</h3><p class="aqua-event-title" id="aquaEventTitle"></p><dl id="aquaEvidence"></dl></section><section><h3>分析与建议 <span class="aqua-muted">规则生成</span></h3><p id="aquaAdvice"></p><p class="aqua-muted">正式 AI 分析待接入；演示不发送外部通知或设备指令。</p></section><section><h3>处置记录</h3><button class="aqua-button" id="aquaAck">确认并记录巡检</button><p id="aquaAckState" role="status"></p><ol id="aquaTimeline"></ol></section><details><summary>规则依据与待补齐指标</summary><p id="aquaRuleSource"></p><p id="aquaRuleNote"></p><p>其余指标范围为展演参数，未发布为生产规则。总碱度、总硬度、钙、镁、钾：待核对单位并接入检测结果。</p></details></aside></div>`;
document.body.append(dialog);

function stop() {
  if (timer != null) clearInterval(timer);
  timer = null;
  $('aquaPlay').textContent = '完整回放（正常至恢复）';
}
function linkBase() {
  const select = $('siteSelect');
  if (select.value !== selected.site && [...select.options].some(option => option.value === selected.site)) {
    linking = true;
    try { select.value = selected.site; select.dispatchEvent(new Event('change', { bubbles: true })); }
    finally { linking = false; currentBase = select.value; }
  }
}
function syncBase() {
  const site = $('siteSelect').value;
  if (site !== currentBase) stop();
  currentBase = site;
  if (!linking && selected.site !== site) selected = species.find(fish => fish.site === site) ?? selected;
  render();
}
window.addEventListener('huahai:site-selected', syncBase);
function open(button) {
  opener = button ?? top;
  syncBase();
  if (!dialog.open) dialog.showModal();
}
launch.addEventListener('click', () => open(launch)); top.addEventListener('click', () => open(top));
$('aquaClose').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => { stop(); opener?.focus(); });
document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });

for (const fish of species) {
  const button = make('button', 'aqua-fish-tab'); button.type = 'button'; button.dataset.fish = fish.id;
  button.append(make('strong', '', fish.name), make('span', ''));
  button.addEventListener('click', () => { stop(); selected = fish; linkBase(); render(); });
  $('aquaFishTabs').append(button);
}
for (const [index, stage] of stages.entries()) {
  const button = make('button', 'aqua-stage', stage.label); button.type = 'button'; button.dataset.stage = stage.id;
  button.addEventListener('click', () => { stop(); setStage(index); });
  $('aquaStages').append(button);
}
function newRun(stage = 0) {
  const prior = states.get(selected.id);
  states.set(selected.id, { stage, run: prior.run + 1, ack: null, log: [] });
}
function setStage(index) {
  const state = states.get(selected.id), from = stages[state.stage], to = stages[index];
  if (to.end < from.end || stageTime(to) < stageTime(from) || (from.stale && !to.stale)) newRun(index);
  else state.stage = index;
  render();
}
$('aquaReset').addEventListener('click', () => { stop(); newRun(); render(); });
$('aquaPlay').addEventListener('click', () => {
  if (timer != null) { stop(); return; }
  newRun(); render();
  $('aquaPlay').textContent = '暂停回放';
  timer = setInterval(() => {
    const next = states.get(selected.id).stage + 1;
    setStage(next);
    if (stages[next].id === 'recovered') stop();
  }, 3000);
});
$('aquaAck').addEventListener('click', () => {
  const r = result(selected), state = states.get(selected.id);
  if (!r.eventId || state.ack === r.eventId || r.recoveredAt != null) return;
  state.ack = r.eventId;
  state.log.push({ at: stageTime(stages[state.stage]), eventId: r.eventId, text: '已确认：安排现场复测并巡查设备（演示操作）' });
  render();
});

function refreshEntry() {
  const relevant = species.filter(fish => fish.site === $('siteSelect').value);
  const active = relevant.filter(fish => ['active', 'critical', 'recovering', 'stale', 'quality'].includes(result(fish).status));
  entry.querySelector('.aqua-summary').textContent = relevant.length
    ? `${relevant.map(fish => fish.name).join('、')} · ${active.length} 个演示场景待处理`
    : '当前基地未配置水产演示；可查看其他基地的四鱼种场景';
  previews.replaceChildren();
  for (const fish of relevant) {
    const r = result(fish), metric = fish.metrics.find(item => item.key === fish.focus);
    const row = make('p', 'aqua-preview-row');
    row.append(make('span', '', `${fish.name} · ${metric.name} ${fmt(r.last.value)} ${metric.unit}`), make('span', '', labels[r.status]));
    previews.append(row);
  }
}
const eventText = {
  candidate: '首次越界，进入持续观察', triggered: '生成预警事件', escalated: '命中严重线，事件升级',
  recovering: '读数回到恢复范围，继续复测', recovered: '稳定恢复，保留事件记录',
  recovery_cancelled: '读数再次越界或退出恢复范围，恢复观察结束',
  recovery_interrupted: '连续采样中断，恢复观察重新计时', direction_changed: '异常方向改变，分别记录事件',
  quality: '采样质量异常，需复测', stale: '未收到有效新采样，核查数据链路',
};
function render() {
  const state = states.get(selected.id), stage = stages[state.stage], r = result(selected);
  const metric = selected.metrics.find(item => item.key === selected.focus);
  $('aquaContext').textContent = selected.site === $('siteSelect').value
    ? '演示与大屏基地选择联动；原始观测与正式提醒总数保持原数据来源。'
    : `当前大屏：${baseName($('siteSelect').value)}，未配置水产演示。下方为跨基地演示：${baseName(selected.site)}；选择鱼种可切换大屏基地。`;
  $('aquaPond').textContent = selected.pond;
  $('aquaBase').textContent = `${baseName(selected.site)} · ${selected.phase} · 展演绑定`;
  $('aquaRun').textContent = `第 ${state.run} 轮回放 · ${stamp(stageTime(stage))}`;
  $('aquaStatus').textContent = labels[r.status]; $('aquaStatus').dataset.status = r.status;
  for (const button of $('aquaFishTabs').children) {
    const fish = species.find(item => item.id === button.dataset.fish), fr = result(fish);
    button.setAttribute('aria-pressed', String(fish.id === selected.id));
    button.lastElementChild.textContent = labels[fr.status]; button.dataset.status = fr.status;
  }
  for (const [index, button] of [...$('aquaStages').children].entries()) button.setAttribute('aria-pressed', String(index === state.stage));
  $('aquaMetrics').replaceChildren();
  for (const m of selected.metrics) {
    const value = m.key === selected.focus ? r.last.value : m.value;
    const outside = (m.min != null && value < m.min) || (m.max != null && value > m.max);
    const attention = (m.idealMin != null && value < m.idealMin) || (m.idealMax != null && value > m.idealMax);
    const card = make('article', 'aqua-metric');
    card.dataset.status = r.stale ? 'stale' : outside ? 'active' : attention ? 'attention' : 'normal';
    card.append(make('span', '', m.name), make('strong', '', `${fmt(value)} ${m.unit}`), make('small', '', `展演范围 ${range(m)} ${m.unit}`));
    if (m.idealMin != null && m.idealMax != null) card.append(make('small', '', `最佳 ${m.idealMin}–${m.idealMax}${attention && !outside ? ' · 关注' : ''}`));
    if (r.stale) card.append(make('small', '', '最近读数 · 已过期'));
    $('aquaMetrics').append(card);
  }
  $('aquaChartTitle').textContent = `${metric.name}变化 · ${metric.unit || '无量纲'}`;
  $('aquaTime').textContent = `最近采样 ${stamp(r.last.at)}`;
  drawChart(selected, stage);
  const title = {
    normal: '当前演示读数在范围内', attention: '读数偏离最佳区间，继续关注',
    stale: r.eventId && r.recoveredAt == null ? '采样已中断，原预警尚未解除' : '采样已中断，当前状态待复测',
    quality: '最新采样质量异常，需复测', recovered: `${metric.name}预警已恢复`,
    recovering: '读数已回到恢复范围 · 恢复观察',
  };
  $('aquaEventTitle').textContent = title[r.status] ?? `${metric.name}${r.direction === 'low' ? '偏低' : '偏高'} · ${labels[r.status]}`;
  const rule = ruleFor(selected);
  const critical = [rule.criticalMin != null ? `≤${rule.criticalMin}` : '', rule.criticalMax != null ? `≥${rule.criticalMax}` : ''].filter(Boolean).join(' 或 ');
  const facts = [
    [r.stale ? '最后有效读数' : '当前读数', `${fmt(r.last.value)} ${metric.unit}`],
    ['预警边界', `${range(metric)} ${metric.unit}`], ['触发方式', '连续两点，覆盖至少 5 分钟'],
    ['严重展演线', critical ? `${critical} ${metric.unit}，首点触发` : '未配置'],
    ['异常历时', r.openedAt == null ? '尚未形成事件' : `${Math.round(r.durationMs / 60_000)} 分钟`],
    ['数据来源', '确定性场景回放'],
  ];
  $('aquaEvidence').replaceChildren(...facts.map(([key, value]) => {
    const row = make('div', ''); row.append(make('dt', '', key), make('dd', '', value)); return row;
  }));
  $('aquaAdvice').textContent = r.stale ? '先排查采集终端与网络，再安排人工复测。缺少新读数，不能确认水质恢复。'
    : r.status === 'normal' ? '当前演示指标未触发预警。继续按计划采样，缺少的检测项目仍需补齐。'
      : r.status === 'recovered' ? '连续复测已进入恢复范围并稳定 10 分钟，预警恢复。保留处置记录用于后续复盘。' : selected.advice;
  $('aquaAck').disabled = !r.eventId || state.ack === r.eventId || r.recoveredAt != null;
  $('aquaAckState').textContent = state.ack === r.eventId && r.eventId
    ? '已记录巡检 · 人工确认不改变水质状态' : '处置记录仅保留在本次页面会话';
  const history = [
    { at: 0, text: `开始第 ${state.run} 轮场景采样` },
    ...r.events.map(event => ({ at: event.at, text: eventText[event.type] ?? event.type })),
    ...state.log,
  ].sort((a, b) => a.at - b.at);
  $('aquaTimeline').replaceChildren(...history.map(item => make('li', '', `${stamp(item.at)} ${item.text}`)));
  $('aquaRuleSource').replaceChildren(make('span', '', selected.source));
  if (selected.url) {
    const link = make('a', '', '查看依据'); link.href = selected.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
    $('aquaRuleSource').append(document.createTextNode(' '), link);
  }
  $('aquaRuleNote').textContent = selected.note;
  refreshEntry();
}
function drawChart(fish, stage) {
  const metric = fish.metrics.find(item => item.key === fish.focus);
  const limit = fish.criticalMin != null ? metric.min : metric.max, values = fish.values;
  const lo = Math.min(...values, limit) - 0.3, hi = Math.max(...values, limit) + 0.3;
  const x = index => 40 + index * 65, y = value => 165 - (value - lo) / (hi - lo) * 135;
  const svgNode = (tag, attributes, text) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
    if (text != null) node.textContent = text;
    return node;
  };
  const svg = svgNode('svg', { viewBox: '0 0 610 210', role: 'img', 'aria-label': `${metric.name}演示趋势，当前${fmt(values[stage.end])}，预警边界${limit}` });
  svg.append(svgNode('line', { x1: 40, y1: y(limit), x2: 580, y2: y(limit), class: 'aqua-limit' }));
  svg.append(svgNode('text', { x: 580, y: y(limit) - 8, 'text-anchor': 'end' }, `边界 ${limit}`));
  svg.append(svgNode('polyline', { points: values.slice(0, stage.end + 1).map((value, i) => `${x(i)},${y(value)}`).join(' '), class: 'aqua-line' }));
  values.slice(0, stage.end + 1).forEach((value, i) => svg.append(svgNode('circle', { cx: x(i), cy: y(value), r: 4, class: 'aqua-point' })));
  for (const [at, pos, anchor] of [[0, 40, 'start'], [20, 300, 'middle'], [40, 560, 'end']]) svg.append(svgNode('text', { x: pos, y: 195, 'text-anchor': anchor }, stamp(at * 60_000)));
  $('aquaChart').replaceChildren(svg);
}
render();
if (new URLSearchParams(location.search).get('alerts') === 'demo') open(top);
