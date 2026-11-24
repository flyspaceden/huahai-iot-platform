#!/usr/bin/env node
/*
 * 版面审计矩阵：用无头 Chrome（CDP，无 npm 依赖，需要 Node 22+ 自带 WebSocket）逐个打开后台本地样张，
 * 在 1920 / 1440 / 1280 / 1100 / 390 五个宽度下依次进入每个状态（页签、抽屉、对话框、手机导航……）并执行
 * scripts/dev/layout_audit.js，汇总 overflowing + clippedNoTitle + overlaps + pageScrollX。
 *
 * 前置（都只在本机地址）：
 *   cd admin-web && VITE_ADMIN_MODE=api VITE_FARM_LOCAL_TEST=true npx vite --host 127.0.0.1 --port 4561   # 样张
 *   cd admin-web && VITE_ADMIN_MODE=demo npx vite --host 127.0.0.1 --port 4562                            # 演示模式完整后台
 *   chrome --headless --remote-debugging-port=9461 --user-data-dir=<临时目录>
 * 运行：node scripts/dev/layout_audit_matrix.mjs [--only pond,device] [--widths 1920,390] [--json out.json] [--details 60] [--fn main] [--serial]
 * 环境变量：AUDIT_CDP（默认 http://127.0.0.1:9461）、AUDIT_API（默认 http://127.0.0.1:4561）、AUDIT_DEMO（默认 http://127.0.0.1:4562）。
 * 有任何问题时退出码为 1。
 * 自检：node scripts/dev/layout_audit_matrix.mjs --selftest   # 用 layout_audit_selftest.html 的植入用例核对审计脚本本身
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const auditSource = readFileSync(join(here, 'layout_audit.js'), 'utf8')
const statesSource = readFileSync(join(here, 'layout_audit_states.js'), 'utf8')
const CDP = process.env.AUDIT_CDP ?? 'http://127.0.0.1:9461'
const API = process.env.AUDIT_API ?? 'http://127.0.0.1:4561'
const DEMO = process.env.AUDIT_DEMO ?? 'http://127.0.0.1:4562'
const arg = name => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : undefined }
const only = arg('--only')?.split(',')
const widths = (arg('--widths')?.split(',').map(Number) ?? [1920, 1440, 1280, 1100, 390]).map(w => [w, w <= 640 ? 844 : w >= 1920 ? 1080 : w >= 1440 ? 900 : 800])

// 每个样张：名称、地址、在页内执行的状态函数（layout_audit_states.js 里的 window.__states[fn]）
const pages = [
  ['design', `${API}/design-local.html`, 'design'],
  ['shell', `${DEMO}/index.html`, 'shell'],
  ['pond', `${API}/pond-local.html?mock=1&company_id=org-mock-1`, 'pond'],
  ['device', `${API}/device-local.html?mock=1&company_id=org-mock-1`, 'device'],
  ['people', `${API}/people-local.html?mock=1&company_id=org-mock-1`, 'people'],
  ['access/overview', `${API}/access-local.html?mock=1&view=overview`, 'main'],
  ['access/overview-empty', `${API}/access-local.html?mock=1&view=overview&empty=1`, 'main'],
  ['access/organizations', `${API}/access-local.html?mock=1&view=organizations`, 'organizations'],
  ['access/permissions', `${API}/access-local.html?mock=1&view=permissions`, 'permissions'],
  ['access/roles', `${API}/access-local.html?mock=1&view=roles`, 'roles'],
  ['access/identity', `${API}/access-local.html?mock=1&view=identity`, 'identity'],
  ['alerts/list', `${API}/alerts-local.html?mock=1&company_id=org-mock-1`, 'alertList'],
  ['alerts/settings', `${API}/alerts-local.html?mock=1&company_id=org-mock-1&page=settings`, 'alertSettings'],
  ['farm', `${API}/farm-local.html?mock=1&company_id=org-mock-1`, 'farm'],
  ...['stations', 'gateways', 'mqtt', 'sensors', 'sensor-config', 'sensor-templates', 'gateway-apps', 'gateway-onboarding', 'template-editor', 'portal-gateway']
    .map(p => [`gateway/${p}`, `${API}/gateway-local.html?p=${p}`, 'gateway']),
  ['gateway/gateway-onboarding-initial', `${API}/gateway-local.html?p=gateway-onboarding&initial=1`, 'gateway'],
  ['gateway/install-wizard', `${API}/gateway-local.html?p=portal-gateway`, 'wizard'],
  ['gateway/add-probe', `${API}/gateway-local.html?p=add-probe`, 'addProbe'],
  // 现场接探头修复：二选一卡片、“查看为什么没数据”四种结果、“检查连接”两种提示、选串口提示与排查清单
  ['gateway/add-probe-resume', `${API}/gateway-local.html?p=add-probe&resume=1`, 'addProbeResume'],
  ['gateway/add-probe-resume-boxrow', `${API}/gateway-local.html?p=add-probe&resume=1&boxrow=1`, 'addProbeResume'],
  ...['ok', 'silent', 'offline', 'unsynced'].map(d => [`gateway/add-probe-check-${d}`, `${API}/gateway-local.html?p=add-probe&check=1&diag=${d}`, 'addProbeCheck']),
  ...['empty', 'unsynced'].map(c => [`gateway/probe-check-${c}`, `${API}/gateway-local.html?p=probe-check&config=${c}`, 'probeNotice']),
  ['gateway/install-wizard-serial', `${API}/gateway-local.html?p=portal-gateway`, 'wizardSerial'],
  ['gateway/portal-gateway-classic', `${API}/gateway-local.html?p=portal-gateway&classic=1`, 'gateway'],
  ...['approvals', 'advice', 'corrections', 'protocol', 'telemetry', 'inspections', 'ingress', 'advice-demo', 'corrections-demo', 'protocol-demo', 'pond-telemetry']
    .map(v => [`governance/${v}`, `${API}/governance-local.html?view=${v}`, 'governance']),
  ...['security', 'health', 'recovery', 'audit'].map(p => [`system/${p}`, `${API}/system-local.html?page=${p}`, 'system']),
  ...['dark', 'light'].flatMap(mode => [
    [`screen/${mode}/directory`, `${API}/screen-local.html?path=/screens&appearance=${mode}`, 'main'],
    [`screen/${mode}/overview`, `${API}/screen-local.html?path=/screens/overview&appearance=${mode}`, 'screen'],
    [`screen/${mode}/company`, `${API}/screen-local.html?path=/screens/company/org-yongxing&appearance=${mode}`, 'screen'],
    [`screen/${mode}/base`, `${API}/screen-local.html?path=/screens/base/base-1&appearance=${mode}`, 'screen'],
    [`screen/${mode}/base-pond`, `${API}/screen-local.html?pond=1&path=/screens/base/30000000-0000-4000-8000-000000000001&appearance=${mode}`, 'screen'],
    [`screen/${mode}/settings-station`, `${API}/screen-local.html?path=/screen-settings/stations/station-1&appearance=${mode}`, 'main'],
    [`screen/${mode}/settings-company`, `${API}/screen-local.html?path=/screen-settings/organizations/org-yongxing&appearance=${mode}`, 'main'],
  ]),
].filter(([name]) => !only || only.some(prefix => name.startsWith(prefix)))

let socket, nextId = 0
const waiting = new Map()
async function connect() {
  const version = await (await fetch(`${CDP}/json/version`)).json()
  socket = new WebSocket(version.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject })
  socket.onmessage = event => {
    const message = JSON.parse(event.data)
    if (message.id && waiting.has(message.id)) { const { resolve, reject } = waiting.get(message.id); waiting.delete(message.id); message.error ? reject(new Error(message.error.message)) : resolve(message.result) }
  }
}
function send(method, params = {}, sessionId) {
  const id = ++nextId
  socket.send(JSON.stringify({ id, method, params, sessionId }))
  return new Promise((resolve, reject) => waiting.set(id, { resolve, reject }))
}
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

async function evaluate(sessionId, expression, timeout = 180_000) {
  const result = await Promise.race([
    send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, sessionId),
    sleep(timeout).then(() => { throw new Error('evaluate timeout') }),
  ])
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text)
  return result.result.value
}

async function runPage([name, url, fn], [width, height]) {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' })
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true })
  try {
    await send('Page.enable', {}, sessionId)
    // 并行时其他标签在后台：模拟焦点、关掉后台节流，计时器按正常速度走
    await send('Emulation.setFocusEmulationEnabled', { enabled: true }, sessionId)
    await send('Page.setWebLifecycleState', { state: 'active' }, sessionId).catch(() => {})
    await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }, sessionId)
    // 页面脚本运行前清掉本机存储（侧栏固定状态等），保证每次从同一起点开始
    await send('Page.addScriptToEvaluateOnNewDocument', { source: 'try { localStorage.clear(); sessionStorage.clear() } catch {}' }, sessionId)
    await send('Page.navigate', { url }, sessionId)
    for (let i = 0; i < 100; i += 1) { if (await evaluate(sessionId, 'document.readyState') === 'complete') break; await sleep(100) }
    await sleep(1500)
    await evaluate(sessionId, `${auditSource}\n;${statesSource}\n;true`)
    const results = await evaluate(sessionId, `window.__runStates(${JSON.stringify(arg('--fn') ?? fn)})`)
    return results.map(r => ({ page: name, width, ...r }))
  } catch (error) {
    return [{ page: name, width, label: 'ERROR', n: 1, error: String(error.message ?? error) }]
  } finally {
    await send('Target.closeTarget', { targetId })
  }
}

await connect()
if (process.argv.includes('--selftest')) {
  // 每个 data-expect 元素：report = 必须出现在某条结果里（按文字匹配），quiet = 不得出现
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' })
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true })
  await send('Page.navigate', { url: 'file://' + join(here, 'layout_audit_selftest.html') }, sessionId)
  await sleep(800)
  await evaluate(sessionId, `${auditSource}\n;true`)
  const failures = await evaluate(sessionId, `(() => {
    const r = layoutAudit()
    const texts = [...r.overflowing, ...r.clippedNoTitle].map(x => x.text).concat(r.overlaps.map(x => x.text))
    return [...document.querySelectorAll('[data-expect]')].flatMap(el => {
      const key = (el.innerText || el.textContent).replace(/\\s+/g, ' ').trim().slice(0, 20)
      const hit = texts.some(t => t.includes(key))
      return (el.dataset.expect === 'report') === hit ? [] : [el.dataset.expect + ': ' + key]
    })
  })()`)
  await send('Target.closeTarget', { targetId })
  console.log(failures.length ? 'selftest FAILED:\n- ' + failures.join('\n- ') : 'selftest ok')
  socket.close()
  process.exit(failures.length ? 1 : 0)
}
const all = []
// 每个样张的五个宽度并行跑（--serial 关闭并行）
for (const page of pages) {
  const runs = process.argv.includes('--serial')
    ? await widths.reduce(async (acc, size) => [...await acc, await runPage(page, size)], Promise.resolve([]))
    : await Promise.all(widths.map(size => runPage(page, size)))
  const row = runs.map((results, i) => { all.push(...results); return `${widths[i][0]}:${results.reduce((s, r) => s + r.n, 0)}/${results.length}` })
  console.log(`${page[0].padEnd(40)} ${row.join('  ')}`)
}
const bad = all.filter(r => r.n)
console.log(`\nstates audited: ${all.length}, issues: ${bad.reduce((s, r) => s + r.n, 0)} in ${bad.length} states`)
for (const r of bad.slice(0, Number(arg('--details') ?? 60))) console.log(`- ${r.page} @${r.width} ${r.label}: ${r.error ?? JSON.stringify(r.detail)}`)
const out = arg('--json')
if (out) writeFileSync(out, JSON.stringify(all, null, 1))
socket.close()
process.exit(bad.length ? 1 : 0)
