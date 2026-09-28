import { AquacultureSharedClient } from './aquaculture-shared-client.js?v=20260907-aqua3';

const $ = id => document.getElementById(id);
const make = (tag, cls, text) => { const node = document.createElement(tag); node.className = cls; if (text != null) node.textContent = text; return node; };
const labels = { normal: '正常', attention: '关注', candidate: '超限待确认', active: '持续预警', critical: '严重', recovering: '恢复观察', recovered: '已恢复', stale: '采样中断', quality: '采样质量异常' };
let snapshot = null, error = '', selectedId = null, currentSite = $('siteSelect').value, opener = null;
const pulsedEvents = new Set();
const range = rule => rule.min != null && rule.max != null ? `${rule.min}–${rule.max}` : rule.min != null ? `≥${rule.min}` : rule.max != null ? `≤${rule.max}` : '待配置';
const time = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
const playTime = seconds => { if (seconds == null) return '—'; const mins = 540 + Math.floor(seconds / 60); return `${String(Math.floor(mins / 60)).padStart(2, '0')}:${String(mins % 60).padStart(2, '0')}`; };
const adminUrl = 'https://iot-admin.huahainongke.com/';
const entry = make('div', 'aqua-entry');
entry.append(make('strong', '', '水产预警'), make('span', 'aqua-source', '数据库演示数据'));
const summary = make('p', 'aqua-summary', '正在读取共享预警…');
const launch = make('button', 'aqua-button', '查看水产预警'); launch.type = 'button';
entry.append(summary, launch); document.querySelector('.alerts-panel').append(entry);
const top = make('button', 'aqua-button aqua-top', '水产预警'); top.type = 'button';
document.querySelector('.header-actions').prepend(top);
const dialog = make('dialog', 'aqua-dialog'); dialog.id = 'aquaSharedDialog'; dialog.setAttribute('aria-labelledby', 'aquaSharedTitle');
dialog.innerHTML = `<header class="aqua-heading"><div><p>华海农科 · 指挥大屏</p><h2 id="aquaSharedTitle">水产预警</h2></div><div class="aqua-heading-actions"><span class="aqua-source">数据库演示数据</span><button class="aqua-button" id="aquaSharedClose">返回大屏</button></div></header>
<p class="aqua-disclosure">后台与大屏读取同一份数据库记录。当前为四鱼种演示，不代表现场采样；场景和规则请在后台管理。</p>
<div class="aqua-shared-toolbar"><label>查看基地 <select id="aquaSharedStation" aria-label="预警基地"></select></label><button class="aqua-button" id="aquaSharedRefresh">刷新预警</button><a class="aqua-button" target="_blank" rel="noopener noreferrer" id="aquaSharedAdmin">前往后台管理</a></div>
<p class="aqua-context" id="aquaSharedSync" role="status"></p><nav class="aqua-fish-tabs" id="aquaSharedUnits" aria-label="选择养殖水体"></nav>
<div id="aquaSharedEmpty" class="aqua-context"></div>
<div class="aqua-workspace" id="aquaSharedWorkspace"><section class="aqua-observations"><div class="aqua-pond-heading"><div><h3 id="aquaSharedPond"></h3><p id="aquaSharedVersion"></p></div><span class="aqua-status" id="aquaSharedStatus"></span></div><div class="aqua-metrics" id="aquaSharedMetrics"></div><section class="aqua-chart-panel"><h3>本轮读数与趋势</h3><div id="aquaSharedChart"></div><p class="aqua-muted">时间为演示回放时刻；数据库保存时间见上方。</p></section></section>
<aside class="aqua-response"><section><h3>预警证据</h3><dl id="aquaSharedEvidence"></dl></section><section><h3>确认记录</h3><p id="aquaSharedAck"></p><p class="aqua-muted">确认仅记录已知悉，水质恢复由规则判断。</p></section><section><h3>事件时间轴</h3><ol id="aquaSharedTimeline"></ol></section><section><h3>规则依据</h3><p id="aquaSharedBasis"></p><p class="aqua-muted">此规则仅应用于演示；正式 AI 分析、现场规则及设备动作尚未启用。</p></section></aside></div>`;
document.body.append(dialog);
$('aquaSharedAdmin').href = adminUrl;
for (const option of $('siteSelect').options) $('aquaSharedStation').append(option.cloneNode(true));

const client = new AquacultureSharedClient({
  onData(value) { snapshot = value; error = ''; render(); },
  onError(cause) { error = cause.message; render(); },
});
function read() { const code = [...$('siteSelect').options].find(option => option.value === currentSite)?.dataset.stationCode ?? currentSite; return client.start(code, { poll: dialog.open && !document.hidden }); }
function syncSite() {
  const next = $('siteSelect').value;
  if (next !== currentSite) { currentSite = next; selectedId = null; snapshot = null; error = ''; render(); void read(); }
}
window.addEventListener('huahai:site-selected', syncSite);
$('aquaSharedStation').addEventListener('change', event => {
  $('siteSelect').value = event.target.value;
  $('siteSelect').dispatchEvent(new Event('change', { bubbles: true }));
  syncSite();
});
function open(button) { opener = button; if (!dialog.open) dialog.showModal(); void read(); }
launch.addEventListener('click', () => open(launch)); top.addEventListener('click', () => open(top));
$('aquaSharedClose').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => { client.stop(); opener?.focus(); });
$('aquaSharedRefresh').addEventListener('click', () => void read());
document.addEventListener('visibilitychange', () => { if (document.hidden) client.stop(); else if (dialog.open) void read(); });
const transitionNames = { candidate: '首次超限', triggered: '触发预警', escalated: '预警升级', recovering: '进入恢复观察', recovered: '稳定恢复', stale: '采样中断', quality: '质量异常', recovery_cancelled: '恢复观察中断' };
function render() {
  $('aquaSharedStation').value = currentSite;
  $('aquaSharedSync').textContent = error ? `${error}。${snapshot ? `保留上次结果（已过期），保存于 ${time(snapshot.updated_at)}` : '没有可用预警快照'}`
    : snapshot ? `数据库保存：${time(snapshot.updated_at)} · 每 15 秒刷新 · 后台修改后可手动刷新` : '正在读取数据库预警…';
  const units = snapshot?.units ?? [];
  if (!units.some(unit => unit.id === selectedId)) selectedId = units[0]?.id ?? null;
  const active = units.filter(unit => !['normal', 'attention', 'recovered'].includes(unit.evaluation.status));
  const severe = units.some(unit => unit.evaluation.status === 'critical' && !unit.ack);
  const warning = units.some(unit => ['candidate', 'active', 'critical'].includes(unit.evaluation.status));
  entry.dataset.risk = severe ? 'critical' : warning ? 'warning' : 'none';
  top.dataset.risk = entry.dataset.risk;
  summary.textContent = error ? '共享预警暂不可用，请查看状态' : !snapshot ? '正在读取共享预警…' : units.length ? `${units.length} 个演示水体 · ${active.length} 项需关注` : '当前基地未配置水产演示';
  $('aquaSharedUnits').replaceChildren();
  for (const unit of units) {
    const button = make('button', 'aqua-fish-tab'); button.type = 'button'; button.dataset.status = unit.evaluation.status;
    button.setAttribute('aria-pressed', String(unit.id === selectedId));
    button.append(make('strong', '', unit.species_name), make('span', '', error ? '结果已过期' : labels[unit.evaluation.status] ?? unit.evaluation.status));
    button.addEventListener('click', () => { selectedId = unit.id; render(); }); $('aquaSharedUnits').append(button);
  }
  const unit = units.find(item => item.id === selectedId);
  $('aquaSharedEmpty').textContent = unit ? '' : error || (snapshot ? '当前基地没有水产演示记录，请选择武汉、阳江或桂林查看。' : '等待数据库返回');
  $('aquaSharedWorkspace').hidden = !unit;
  if (!unit) return;
  const r = unit.evaluation;
  $('aquaSharedPond').textContent = `${unit.unit_name} · ${unit.growth_stage}`;
  $('aquaSharedVersion').textContent = `数据版本 ${unit.version} · 规则版本 ${unit.rule_version} · 回放 ${unit.run_id}`;
  $('aquaSharedStatus').textContent = error ? '结果已过期' : labels[r.status] ?? r.status;
  $('aquaSharedStatus').dataset.status = error ? 'stale' : r.status;
  const pulse = !error && r.status === 'critical' && !unit.ack && r.event_id && !pulsedEvents.has(r.event_id);
  if (pulse) pulsedEvents.add(r.event_id);
  $('aquaSharedMetrics').replaceChildren(...unit.metrics.map(metric => {
    const node = make('article', 'aqua-metric'); node.dataset.status = error || r.status === 'stale' ? 'stale' : metric.key === unit.rule.metric_key ? r.status : 'normal';
    node.dataset.pulse = pulse && metric.key === unit.rule.metric_key ? 'true' : 'false';
    node.append(make('span', '', metric.name), make('strong', '', `${metric.value ?? '—'} ${metric.unit}`), make('small', '', `演示范围 ${range(metric)}`)); return node;
  }));
  const facts = [['指标', unit.rule.metric_name], ['边界', `${range(unit.rule)} ${unit.rule.unit}`], ['持续要求', `${unit.rule.duration_seconds / 60} 分钟`], ['恢复要求', `${unit.rule.recovery_seconds / 60} 分钟`], ['触发时间', playTime(r.triggered_at_seconds)], ['事件 ID', r.event_id ?? '尚未形成事件']];
  $('aquaSharedEvidence').replaceChildren(...facts.map(([key, value]) => { const row = make('div', ''); row.append(make('dt', '', key), make('dd', '', value)); return row; }));
  $('aquaSharedAck').textContent = unit.ack ? `已确认 · ${time(unit.ack.at)}` : r.recovered_at_seconds != null ? '事件已恢复，未登记确认' : r.event_id ? '待后台确认' : '当前无已触发事件';
  $('aquaSharedTimeline').replaceChildren(...r.transitions.map(item => make('li', '', `${playTime(item.at_seconds)} ${transitionNames[item.type] ?? item.type}`)));
  $('aquaSharedBasis').textContent = unit.rule.basis_note || '演示参数，生产适用性待审核';
  draw(unit);
}
function draw(unit) {
  const records = unit.readings.filter(row => row.quality === 'GOOD' && Number.isFinite(row.value));
  if (!records.length) { $('aquaSharedChart').replaceChildren(make('p', 'aqua-muted', '暂无有效趋势读数')); return; }
  const values = records.map(row => row.value);
  const low = Math.min(...values) - .2, high = Math.max(...values) + .2;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 610 210'); svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', `${unit.rule.metric_name}数据库演示趋势，共${records.length}个读数`);
  const line = document.createElementNS(svg.namespaceURI, 'polyline'); line.setAttribute('class', 'aqua-line');
  line.setAttribute('points', records.map((row, i) => `${40 + i * 520 / Math.max(records.length - 1, 1)},${165 - (row.value - low) / (high - low) * 135}`).join(' ')); svg.append(line);
  for (const [x, row] of [[40, records[0]], [470, records.at(-1)]]) if (row) { const t = document.createElementNS(svg.namespaceURI, 'text'); t.setAttribute('x', x); t.setAttribute('y', '198'); t.textContent = playTime(row.offset_seconds); svg.append(t); }
  $('aquaSharedChart').replaceChildren(svg);
}
const params = new URLSearchParams(location.search);
const station = params.get('station');
const selectedOption = [...$('siteSelect').options].find(option => option.value === station || option.dataset.stationCode === station);
if (station && selectedOption) {
  $('siteSelect').value = selectedOption.value; $('siteSelect').dispatchEvent(new Event('change', { bubbles: true })); currentSite = $('siteSelect').value;
}
render(); void read();
if (['shared', 'demo'].includes(params.get('alerts'))) open(top);
