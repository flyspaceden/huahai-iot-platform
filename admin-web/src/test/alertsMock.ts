// 仅本机开发样张使用（alerts-local.html 加 ?mock=1；pond-local.html 的塘卡片红点和“提醒”页签也借用这里的预警数据）：
// 不连真实业务服务，用超长中文名称的假数据渲染预警列表 / 详情抽屉 / 提醒设置，供人工检查和 scripts/dev/layout_audit.js 版面审计。
// 不进入生产构建（本地入口本身也不在构建入口里）。

const ORG = 'org-mock-1'
const LONG_COMPANY = '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）'
const LONG_STATION = '永兴基地东区高位养殖区（含三号育苗车间与循环水处理站）'
const LONG_POND = '永兴基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）'
const LONG_PERSON = '王师傅（东区夜班值班长，兼管三号育苗车间与循环水处理站）'
const iso = (minutesAgo: number) => new Date(Date.now() - minutesAgo * 60_000).toISOString()

const units = [
  { unit_id: 'u-1', station_id: 'st-1', name: LONG_POND, status: 'ACTIVE' },
  { unit_id: 'u-2', station_id: 'st-1', name: '2 号塘', status: 'ACTIVE' },
  { unit_id: 'u-3', station_id: 'st-2', name: '育苗车间 A-07 循环水池', status: 'ACTIVE' },
]
const permissions = ['iot.alerts.read', 'iot.alerts.configure', 'iot.telemetry.read', 'photos.submit', 'photos.read', 'members.read', 'collection.read']

const row = (over: Record<string, unknown>) => ({
  alert_id: 'a-1', unit_id: 'u-1', unit_name: LONG_POND, unit_code: 'YX-E-03', station_name: LONG_STATION, kind: 'WATER', metric_code: 41206,
  metric_name: '溶解氧', unit: 'mg/L', severity: 'CRITICAL', condition: 'ACTIVE', handling: 'NONE', display_state: 'OPEN',
  last_value: '2.8', peak_value: '2.61', threshold_text: '低于严重下限 3 mg/L（持续 5 分钟），探头未校准，数据仅供参考', opened_at: iso(12), recovered_at: null,
  duration_minutes: 12, claimed_by_name: null, claimed_at: null, handled_by_name: null, handled_at: null, revision: 2, ...over,
})
const active = [
  row({}),
  row({ alert_id: 'a-2', unit_id: 'u-2', unit_name: '2 号塘', severity: 'WARNING', metric_code: 41202, metric_name: '水质 pH', unit: null, last_value: '9.32', peak_value: '9.4', threshold_text: '高于预警上限 9', duration_minutes: 40 }),
  row({ alert_id: 'a-3', unit_id: 'u-3', unit_name: '育苗车间 A-07 循环水池', station_name: '河口试验站', kind: 'DEVICE', metric_code: null, metric_name: '设备离线', unit: null, severity: 'WARNING', last_value: null, peak_value: null, threshold_text: '东区三号塘岸边配电箱旁的采集盒（2026 年 3 月更换的新主板）已 47 分钟没有数据', duration_minutes: 47 }),
  row({ alert_id: 'a-4', unit_id: 'u-1', metric_code: 41201, metric_name: '水温', unit: '℃', severity: 'WARNING', last_value: '32.65', threshold_text: '高于预警上限 32 ℃', duration_minutes: 1500 }),
]
const handling = [
  row({ alert_id: 'h-1', severity: 'WARNING', metric_code: 41207, metric_name: '氨氮', last_value: '0.62', threshold_text: '高于预警上限 0.5 mg/L', display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: LONG_PERSON, claimed_at: iso(5), duration_minutes: 75 }),
  row({ alert_id: 'h-2', unit_id: 'u-2', unit_name: '2 号塘', display_state: 'HANDLED', handling: 'HANDLED', claimed_by_name: '李工', handled_by_name: '李工', handled_at: iso(3), duration_minutes: 28 }),
]
const ended = [
  row({ alert_id: 'e-1', condition: 'RECOVERED', display_state: 'RECOVERED', handling: 'HANDLED', handled_by_name: '李工', recovered_at: iso(30), last_value: '5.1', duration_minutes: 52 }),
  row({ alert_id: 'e-2', unit_id: 'u-2', unit_name: '2 号塘', severity: 'WARNING', condition: 'RECOVERED', display_state: 'AUTO_RECOVERED', recovered_at: iso(200), last_value: '8.7', metric_name: '水质 pH', unit: null, duration_minutes: 18 }),
  row({ alert_id: 'e-3', severity: 'WARNING', condition: 'CLOSED', display_state: 'CLOSED', metric_name: '亚硝酸盐', last_value: '0.21', duration_minutes: 9 }),
]
const all = [...active, ...handling, ...ended]
const counts = { active: active.length, handling: handling.length, recovered_today: 7 }

const log = (minutesAgo: number, kind: string, over: Record<string, unknown> = {}) => ({
  log_id: `${kind}-${minutesAgo}-${Math.random()}`, at: iso(minutesAgo), kind, actor_name: null, measures: [], note: null, photo_ids: [], payload: null, ...over,
})
const notified = (minutesAgo: number, name: string, channel: string, purpose = 'OPEN', seq = 0, failed = false, reason: string | null = null) =>
  log(minutesAgo, failed ? 'NOTIFY_FAILED' : 'NOTIFIED', {
    note: `${name}·${{ MINIAPP: '小程序', WECHAT_OA: '服务号', SMS: '短信' }[channel]}${reason ? `：${reason}` : ''}`,
    payload: { user_id: name, channel, purpose, seq, reason },
  })
const logs = [
  log(12, 'OPENED', { payload: { severity: 'CRITICAL', threshold_text: '低于严重下限 3 mg/L（持续 5 分钟）' } }),
  notified(12, LONG_PERSON, 'MINIAPP'), notified(12, LONG_PERSON, 'SMS'), notified(12, '李工', 'MINIAPP'), notified(12, '李工', 'WECHAT_OA'),
  notified(12, '张三', 'SMS', 'OPEN', 0, true, '没有验证手机号，且小程序没有剩余提醒次数'),
  log(9, 'NOTE', { note: '数据中断，最后读数 03:21（东区三号塘岸边配电箱旁的采集盒供电不稳，正在排查）', payload: { reason: 'DATA_INTERRUPTED' } }),
  notified(2, LONG_PERSON, 'MINIAPP', 'REMIND', 1), notified(2, '李工', 'MINIAPP', 'REMIND', 1),
  log(1, 'NOTE', { actor_name: LONG_PERSON, note: '已到塘边，增氧机二号叶轮有异响，先开备用增氧机，暂停下午投喂，30 分钟后复看读数并拍照上传。' }),
]
const series = Array.from({ length: 24 }, (_, i) => ({ t: iso(120 - i * 5), v: (5.6 - i * 0.12).toFixed(2) }))
const deliveries = [
  { user_name: LONG_PERSON, channel: 'MINIAPP', purpose: 'REMIND', status: 'SENT', reason: null, at: iso(2) },
  { user_name: LONG_PERSON, channel: 'WECHAT_OA', purpose: 'OPEN', status: 'SKIPPED', reason: '未绑定服务号', at: iso(12) },
  { user_name: LONG_PERSON, channel: 'SMS', purpose: 'OPEN', status: 'SENT', reason: null, at: iso(12) },
  { user_name: '张三', channel: 'MINIAPP', purpose: 'OPEN', status: 'SKIPPED', reason: '没有订阅次数', at: iso(12) },
  { user_name: '张三', channel: 'SMS', purpose: 'OPEN', status: 'FAILED', reason: '没有验证手机号，且小程序没有剩余提醒次数', at: iso(12) },
]
function detail(id: string) {
  const base = all.find(r => r.alert_id === id) ?? all[0]
  return {
    ...base, logs: base.kind === 'DEVICE' ? logs.slice(0, 3) : logs, deliveries, no_channel_users: ['张三', '赵六（临时工，2026 年 11 月入职）'],
    series: base.kind === 'DEVICE' ? [] : series,
    suggestion: base.kind === 'DEVICE' ? '检查网关供电和网络，必要时报修' : '开增氧机，暂停投喂，30 分钟后复看读数',
  }
}

const item = (over: Record<string, unknown>) => ({
  metric_code: 41206, name: '溶解氧', unit: 'mg/L', enabled: true, configured: true, warn_low: '4', warn_high: null, crit_low: '3', crit_high: null,
  sustain_minutes: 5, probe_state: 'OK', last_value: '5.234', last_observed_at: iso(3), ...over,
})
const metricOptions = [
  { code: 41206, name: '溶解氧', unit: 'mg/L' }, { code: 41201, name: '水温', unit: '℃' }, { code: 41202, name: '水质 pH', unit: null },
  { code: 41207, name: '氨氮', unit: 'mg/L' }, { code: 41208, name: '亚硝酸盐', unit: 'mg/L' }, { code: 41210, name: '浊度（散射光法，0–1000 NTU 量程）', unit: 'NTU' },
]
const items = [
  item({}),
  item({ metric_code: 41201, name: '水温', unit: '℃', warn_low: '15', warn_high: '32', crit_low: '12', crit_high: '34', sustain_minutes: 15, probe_state: 'UNBOUND', last_value: null, last_observed_at: null }),
  item({ metric_code: 41202, name: '水质 pH', unit: null, enabled: false, configured: false, warn_low: '6.5', warn_high: '9', crit_low: '6', crit_high: '9.5', sustain_minutes: 15, probe_state: 'NO_DATA', last_value: null, last_observed_at: null }),
  item({ metric_code: 41207, name: '氨氮', warn_low: null, warn_high: '0.5', crit_low: null, crit_high: '1', sustain_minutes: 30 }),
]
const unitSettings = (unitId: string) => ({
  unit_id: unitId, version: 3, items, metric_options: metricOptions,
  recipients: [
    { user_id: 'p-1', name: LONG_PERSON, source: 'RESPONSIBLE', channels: { miniapp_remaining: 12, oa_bound: false, sms: true } },
    { user_id: 'p-2', name: '李工', source: 'MANUAL', channels: { miniapp_remaining: 0, oa_bound: false, sms: false } },
  ],
  recipients_fallback: false, recipients_version: 123456789,
})
const overview = {
  units: [
    { unit_id: 'u-1', name: LONG_POND, code: 'YX-E-03', station_name: LONG_STATION, enabled_count: 3, recipient_count: 2, problems: ['本塘水温探头未绑定', '本塘水质 pH没有收到可用数据'] },
    { unit_id: 'u-2', name: '2 号塘', code: null, station_name: LONG_STATION, enabled_count: 0, recipient_count: 0, problems: ['还没有开启任何提醒', '没有人会收到提醒'] },
    { unit_id: 'u-3', name: '育苗车间 A-07 循环水池', code: null, station_name: '河口试验站', enabled_count: 5, recipient_count: 1, problems: [] },
  ],
}
const members = [
  { membership_id: 'm-1', user_id: 'p-1', display_name: LONG_PERSON, status: 'ACTIVE' },
  { membership_id: 'm-2', user_id: 'p-2', display_name: '李工', status: 'ACTIVE' },
  { membership_id: 'm-3', user_id: 'p-3', display_name: '赵六（临时工，2026 年 11 月入职，负责东区夜间巡塘）', status: 'ACTIVE' },
]

/** 预警相关接口（rest = /organizations/{org} 之后的部分）；不认识的返回 undefined。 */
export function alertRoute(method: string, rest: string): unknown {
  if (rest.startsWith('/alerts?')) {
    const params = new URLSearchParams(rest.split('?')[1])
    const status = params.get('status')
    if (params.get('cursor')) return { items: ended.map(r => ({ ...r, alert_id: r.alert_id + '-p2' })), counts, next_cursor: null }
    return { items: status === 'handling' ? handling : status === 'ended' ? ended : active, counts, next_cursor: status === 'ended' ? 'more' : null }
  }
  const match = rest.match(/^\/alerts\/([^/?]+)(\/(claim|handle|notes))?$/)
  if (match) {
    const base = detail(decodeURIComponent(match[1]))
    if (match[3] === 'claim') return { ...base, display_state: 'CLAIMED', handling: 'CLAIMED', claimed_by_name: LONG_PERSON }
    if (match[3] === 'handle') return { ...base, display_state: 'HANDLED', handling: 'HANDLED', handled_by_name: LONG_PERSON, work_order: base.kind === 'DEVICE' ? { created: false, reason: '无权限创建报修单，请联系设备负责人' } : undefined }
    return base
  }
  if (rest === '/alert-settings') return overview
  if (/^\/units\/[^/]+\/alert-(items|recipients)$/.test(rest)) return unitSettings(rest.split('/')[2])
  if (rest === '/alert-defaults') return { version: 2, items: items.map(i => ({ ...i, enabled: true, configured: true, probe_state: undefined, last_value: undefined, last_observed_at: undefined })), metric_options: metricOptions }
  if (rest.startsWith('/members')) return { items: members, has_more: false, next_cursor: null }
  if (rest === '/me/alert-channels') return { miniapp: { configured: true, available: true, remaining: 3 }, oa: { configured: false, bound: false }, sms: { configured: true, phone_verified: true } }
  if (rest === '/alert-test' && method === 'POST') return {
    results: [
      { channel: 'MINIAPP', status: 'SENT', reason: null },
      { channel: 'WECHAT_OA', status: 'NOT_CONFIGURED', reason: '服务号未配置' },
      { channel: 'SMS', status: 'FAILED', reason: '短信模板还在审核中（阿里云返回 isv.SMS_TEMPLATE_ILLEGAL），审核通过后再试' },
    ], status: 'DONE', replayed: false,
  }
  return undefined
}

function route(method: string, path: string): unknown {
  if (path === '/auth/local-session' || path === '/auth/company-context') return { access_token: 'mock-token', expires_in: 3600 }
  if (path.startsWith('/me/companies')) return { items: [{ organization_id: ORG, name: LONG_COMPANY }, { organization_id: 'org-mock-2', name: '河口试验站' }], has_more: false, next_cursor: null }
  const org = `/organizations/${ORG}`
  if (!path.startsWith(org)) return undefined
  const rest = path.slice(org.length)
  if (rest === '/bootstrap') return { organization: { organization_id: ORG, name: LONG_COMPANY }, member: { user_id: 'me', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL_COMPANY', is_reviewer: true, permissions }, stations: [{ station_id: 'st-1', name: LONG_STATION }, { station_id: 'st-2', name: '河口试验站' }], groups: [], units, species: [], feed_products: [] }
  return alertRoute(method, rest) ?? (method === 'GET' ? { items: [] } : { ok: true })
}

/** 拦截 /api/iot/farm/v1 的请求，返回假数据；其他请求照常发出。 */
export function installAlertsMock() {
  const original = window.fetch.bind(window)
  const prefix = '/api/iot/farm/v1'
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname + input.search : input.url
    if (!url.startsWith(prefix)) return original(input, init)
    await new Promise(resolve => setTimeout(resolve, 60))
    const data = route((init?.method ?? 'GET').toUpperCase(), url.slice(prefix.length))
    if (data === undefined) return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND', message: '样张没有这项数据' } }), { status: 404, headers: { 'Content-Type': 'application/json' } })
    return new Response(JSON.stringify({ data }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
}
