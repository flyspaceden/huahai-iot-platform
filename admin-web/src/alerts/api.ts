// 预警（新版）：列表 / 详情 / 认领 / 处理 / 备注，提醒设置（公司默认值 / 塘提醒项 / 接收人），测试提醒。
// 字段名与后端 src/huahai_iot_farm/{alert_cases,alert_settings,alert_delivery}.py 保持一致；数值一律是字符串。
import type { FarmClient } from '../api/farm'
import { uiError } from '../uiError'
import { submit } from '../pondBoard/api'
import type { Tone } from '../design'

export type Severity = 'WARNING' | 'CRITICAL'
/** WATER：塘口水质 / 地块土壤（按 unit_type 区分）；DEVICE：设备离线；WEATHER：基地天气（不挂单元）。 */
export type AlertKind = 'WATER' | 'DEVICE' | 'WEATHER'
export type UnitType = 'POND' | 'FIELD'
export type Hazard = 'RAIN' | 'WIND' | 'HEAT' | 'COLD'
export type DisplayState = 'OPEN' | 'CLAIMED' | 'HANDLED' | 'RECOVERED' | 'AUTO_RECOVERED' | 'CLOSED'
export type AlertStatus = 'active' | 'handling' | 'ended'

export interface AlertRow {
  alert_id: string
  unit_id: string | null
  unit_name: string | null
  unit_code: string | null
  station_name: string | null
  kind: AlertKind
  /** 四期：POND / FIELD / null（基地天气预警不挂单元）；旧后端没有这两个字段。 */
  unit_type?: UnitType | string | null
  hazard?: Hazard | string | null
  /** 后端给的标题（水质预警 / 土壤预警 / 暴雨·大风·高温·低温预警 / 设备离线）；没有时前端按 kind 自己算。 */
  title?: string
  /** 已关闭的预警的中文原因（如“基地气象站已取消”），其余为 null。 */
  closed_reason_text?: string | null
  metric_code: number | null
  metric_name: string
  unit: string | null
  severity: Severity
  condition: 'ACTIVE' | 'RECOVERED' | 'CLOSED'
  handling: 'NONE' | 'CLAIMED' | 'HANDLED'
  display_state: DisplayState
  last_value: string | null
  peak_value: string | null
  threshold_text: string | null
  opened_at: string
  recovered_at: string | null
  duration_minutes: number | null
  claimed_by_name: string | null
  claimed_at: string | null
  handled_by_name: string | null
  handled_at: string | null
  /** 认领人 / 处理人是不是当前账号（后端按登录账号计算）。 */
  claimed_by_me: boolean
  handled_by_me: boolean
  revision: number
}
export interface AlertCounts { active: number; handling: number; recovered_today: number }
/** total：按页码取时才有。 */
export interface AlertPage { items: AlertRow[]; counts: AlertCounts; next_cursor: string | null; total?: number }

export type LogKind = 'OPENED' | 'ESCALATED' | 'NOTIFIED' | 'NOTIFY_FAILED' | 'CLAIMED' | 'HANDLED' | 'NOTE' | 'RECOVERED' | 'CLOSED' | 'RULE_CHANGED'
export interface AlertLog {
  log_id: string
  at: string
  kind: LogKind | string
  actor_name: string | null
  measures: string[]
  note: string | null
  photo_ids: string[]
  payload: Record<string, unknown> | null
}
export type Channel = 'MINIAPP' | 'WECHAT_OA' | 'SMS'
export interface AlertDelivery { user_id: string | null; user_name: string | null; channel: Channel | string; purpose: string; status: string; reason: string | null; at: string | null }
export interface WorkOrderResult { created: boolean; reason?: string; reused?: boolean; work_order_id?: string }
export interface AlertDetail extends AlertRow {
  logs: AlertLog[]
  deliveries: AlertDelivery[]
  no_channel_users: string[]
  series: Array<{ t: string; v: string | null }>
  suggestion: string
  /** 只有带 create_work_order 的处理才返回。 */
  work_order?: WorkOrderResult
}

export type ProbeState = 'OK' | 'UNBOUND' | 'NO_DATA'
export interface MetricOption { code: number; name: string; unit: string | null }
export interface AlertItem {
  metric_code: number
  name: string
  unit: string | null
  enabled: boolean
  configured: boolean
  warn_low: string | null
  warn_high: string | null
  crit_low: string | null
  crit_high: string | null
  sustain_minutes: number
  /** 四期：CUSTOM=公司自设；STANDARD=没自设、按国家标准判断（只有地块）；null=不判断。旧后端没有。 */
  source?: 'CUSTOM' | 'STANDARD' | null
  /** STANDARD 项的国标说明。 */
  standard_text?: string
  probe_state?: ProbeState
  last_value?: string | null
  last_observed_at?: string | null
}
export interface RecipientChannels {
  miniapp_remaining: number
  /** 本服务号（当前 AppID）下已绑定。 */
  oa_bound: boolean
  sms: boolean
  /** 绑定时查到的关注状态：false=未关注，null=查不到；旧后端没有这个字段。 */
  oa_subscribed?: boolean | null
}
export interface Recipient { user_id: string; name: string | null; source: 'RESPONSIBLE' | 'MANUAL' | 'MANAGER'; channels: RecipientChannels }
export interface UnitAlertSettings {
  unit_id: string
  version: number
  items: AlertItem[]
  recipients: Recipient[]
  recipients_fallback: boolean
  recipients_version: number
  metric_options: MetricOption[]
}
export interface AlertDefaults { version: number; items: AlertItem[]; metric_options: MetricOption[] }
export interface SettingsUnit {
  unit_id: string; name: string; code: string | null; station_name: string | null
  enabled_count: number; recipient_count: number; problems: string[]
}
/** SENDING：重放时上次发送结果还没写回（结果待确认）。 */
export type TestStatus = 'SENT' | 'FAILED' | 'SKIPPED' | 'NOT_CONFIGURED' | 'SENDING'
export interface TestResult { channel: Channel; status: TestStatus; reason: string | null }
export interface TestSendResult { results: TestResult[]; status: string; replayed: boolean }
export interface MyChannels {
  miniapp: { configured: boolean; available: boolean; remaining: number | null }
  oa: { configured: boolean; bound: boolean }
  sms: { configured: boolean; phone_verified: boolean }
  /**
   * 服务号绑定（后端 ac15ea9 起）：enabled=服务号是否已开通（开关与 AppID/AppSecret 都配好）；bound=本人在本公司已绑定；
   * subscribed=绑定时查到的关注状态（查不到为 null，发送遇“未关注”会改成 false）。旧后端没有这个字段。
   */
  wechat_oa?: { enabled: boolean; bound: boolean; subscribed: boolean | null }
}
export interface LevelDraft {
  metric_code: number
  enabled: boolean
  warn_low: string
  warn_high: string
  crit_low: string
  crit_high: string
  sustain_minutes: string
}

// ---------------------------------------------------------------- 文案

/** 措施中文名，与后端 models.MEASURE_LABELS 一致。 */
export const MEASURE_LABELS: Record<string, string> = {
  AERATOR_ON: '开增氧机', WATER_CHANGE: '换水', STOP_FEED: '停止投喂', REDUCE_FEED: '减少投喂', MEDICATE: '用药',
  DEVICE_REPAIR: '设备检修', FALSE_ALARM: '误报', OTHER: '其他',
  IRRIGATE: '灌溉', DRAIN: '排水', ADJUST_PH: '调节酸碱度', REINFORCE: '加固设施', COLD_PROTECT: '防寒保温', HEAT_PROTECT: '遮阳降温',
}
const optionsOf = (codes: readonly string[]): Array<[string, string]> => codes.map(code => [code, MEASURE_LABELS[code]])
/** 塘口水质预警的措施（原样不变）。 */
export const measureOptions: Array<[string, string]> = optionsOf(['AERATOR_ON', 'WATER_CHANGE', 'STOP_FEED', 'REDUCE_FEED', 'MEDICATE', 'DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'])
/** 设备离线预警只允许这三项（后端同样拒绝给设备预警提交水质措施）。 */
export const deviceMeasureCodes = ['DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'] as const
/** 地块土壤预警（后端 alert_cases.SOIL_MEASURES）。 */
export const soilMeasureCodes = ['IRRIGATE', 'DRAIN', 'ADJUST_PH', 'DEVICE_REPAIR', 'FALSE_ALARM', 'OTHER'] as const
/** 基地天气预警（后端 alert_cases.WEATHER_MEASURES）。 */
export const weatherMeasureCodes = ['DRAIN', 'REINFORCE', 'COLD_PROTECT', 'HEAT_PROTECT', 'FALSE_ALARM', 'OTHER'] as const
/**
 * 按预警种类给出可选措施：设备离线“设备检修 / 误报 / 其他”；地块土壤、基地天气各自一套（后端不符报 422）；
 * 塘口水质保持完整列表。
 */
export function measureOptionsFor(kind: AlertKind, unitType?: string | null): Array<[string, string]> {
  if (kind === 'DEVICE') return optionsOf(deviceMeasureCodes)
  if (kind === 'WEATHER') return optionsOf(weatherMeasureCodes)
  if (unitType === 'FIELD') return optionsOf(soilMeasureCodes)
  return measureOptions
}
const HAZARD_TITLES: Record<string, string> = { RAIN: '暴雨预警', WIND: '大风预警', HEAT: '高温预警', COLD: '低温预警' }
/** 预警标题（与后端 alert_view.type_label 同一规则）：塘口“水质预警”、地块“土壤预警”、天气按灾害、设备“设备离线”。 */
export function alertTitle(row: Pick<AlertRow, 'kind'> & { unit_type?: string | null; hazard?: string | null; title?: string }): string {
  if (row.title) return row.title
  if (row.kind === 'WEATHER') return HAZARD_TITLES[row.hazard ?? ''] ?? '天气预警'
  if (row.kind === 'DEVICE') return '设备离线'
  return row.unit_type === 'FIELD' ? '土壤预警' : '水质预警'
}
/**
 * 列表行和详情抽屉的标题：天气“某某基地（全基地） · 暴雨预警”；地块“地块名 · 土壤预警 · 指标”；
 * 塘口和设备离线照旧“塘名 · 指标”。
 */
export function alertHeading(row: AlertRow): string {
  if (row.kind === 'WEATHER') return `${row.station_name || '基地'}（全基地） · ${alertTitle(row)}`
  if (row.kind === 'WATER' && row.unit_type === 'FIELD') return `${row.unit_name ?? '未关联地块'} · ${alertTitle(row)} · ${metricName(row.metric_name)}`
  return `${row.unit_name ?? '未关联塘或地块'} · ${metricName(row.metric_name)}`
}
/** 指标显示名：后端不同来源对 pH 的叫法不一（“水质PH”“水质 pH”“pH”），预警页面、提醒设置、公司默认值统一显示“pH”。 */
export function metricName(name: string | null | undefined): string {
  const text = (name ?? '').trim()
  return /^(水质\s*)?p\s*h(\s*值)?$/i.test(text) ? 'pH' : text
}
export const measureLabel = (code: string) => MEASURE_LABELS[code] ?? code
export const channelLabels: Record<string, string> = { MINIAPP: '小程序', WECHAT_OA: '服务号', SMS: '短信' }
export const purposeLabels: Record<string, string> = {
  OPEN: '开始提醒', ESCALATE: '升级为严重', REMIND: '无人认领提醒', MANAGER: '通知公司负责人', RECOVER: '恢复通知', TEST: '测试提醒',
}
export const severityLabel = (s: Severity) => (s === 'CRITICAL' ? '严重' : '预警')

/** 状态文字（列表与详情共用）。 */
export function stateText(row: Pick<AlertRow, 'display_state' | 'claimed_by_name' | 'handled_by_name'>): string {
  switch (row.display_state) {
    case 'OPEN': return '进行中'
    case 'CLAIMED': return `${row.claimed_by_name || '有人'}处理中`
    case 'HANDLED': return '已处理·观察中'
    case 'RECOVERED': return '已恢复'
    case 'AUTO_RECOVERED': return '自动恢复·无人处理'
    default: return '已关闭'
  }
}
/** 色调：进行中按严重度，已恢复为绿，关闭为中性。 */
export function rowTone(row: Pick<AlertRow, 'condition' | 'severity' | 'display_state'>): Tone {
  if (row.condition === 'ACTIVE') return row.severity === 'CRITICAL' ? 'crit' : 'warn'
  return row.display_state === 'CLOSED' ? 'neutral' : 'ok'
}
export function durationText(minutes: number | null | undefined): string {
  if (minutes == null) return '—'
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60), rest = minutes % 60
  if (hours < 24) return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`
  const days = Math.floor(hours / 24), h = hours % 24
  return h ? `${days} 天 ${h} 小时` : `${days} 天`
}
export function valueText(value: string | null | undefined): string {
  if (value == null || value === '') return '—'
  const n = Number(value)
  return Number.isFinite(n) ? n.toLocaleString('zh-CN', { maximumFractionDigits: 3 }) : value
}
export const placeText = (row: Pick<AlertRow, 'unit_name' | 'station_name'> & { kind?: AlertKind }) =>
  row.kind === 'WEATHER' ? `${row.station_name || '基地'}（全基地）` : [row.station_name, row.unit_name].filter(Boolean).join(' · ') || '未关联塘或地块'

// ---------------------------------------------------------------- 时间线：通知按“波次”合并

export interface NotifyWave {
  type: 'wave'
  key: string
  at: string
  purpose: string
  seq: number
  sent: AlertLog[]
  failed: AlertLog[]
}
export type TimelineEntry = { type: 'log'; log: AlertLog } | NotifyWave

/**
 * 每人每通道一条 NOTIFIED / NOTIFY_FAILED 日志会把时间线刷屏：同一次通知（purpose + seq）合并成一行摘要，
 * 出现在该波次第一条的位置，展开后再看每个人每个通道。
 */
export function groupTimeline(logs: AlertLog[]): TimelineEntry[] {
  const result: TimelineEntry[] = []
  const waves = new Map<string, NotifyWave>()
  for (const log of logs) {
    if (log.kind !== 'NOTIFIED' && log.kind !== 'NOTIFY_FAILED') { result.push({ type: 'log', log }); continue }
    const purpose = typeof log.payload?.purpose === 'string' ? log.payload.purpose : 'OPEN'
    const seq = typeof log.payload?.seq === 'number' ? log.payload.seq : 0
    const key = `${purpose}:${seq}`
    let wave = waves.get(key)
    if (!wave) {
      wave = { type: 'wave', key, at: log.at, purpose, seq, sent: [], failed: [] }
      waves.set(key, wave)
      result.push(wave)
    }
    ;(log.kind === 'NOTIFIED' ? wave.sent : wave.failed).push(log)
  }
  return result
}
const userOf = (log: AlertLog) => (typeof log.payload?.user_id === 'string' ? log.payload.user_id : log.note ?? log.log_id)
export function waveSummary(wave: NotifyWave): string {
  const people = new Set(wave.sent.map(userOf))
  const byChannel = new Map<string, number>()
  for (const log of wave.sent) {
    const channel = typeof log.payload?.channel === 'string' ? log.payload.channel : ''
    byChannel.set(channel, (byChannel.get(channel) ?? 0) + 1)
  }
  const channels = [...byChannel].map(([channel, n]) => `${channelLabels[channel] ?? '其他'} ${n}`).join('、')
  const parts = [people.size ? `已通知 ${people.size} 人${channels ? `（${channels}）` : ''}` : '没有发出通知']
  if (wave.failed.length) parts.push(`${wave.failed.length} 条失败`)
  return parts.join('，')
}

// ---------------------------------------------------------------- 提醒线校验（与后端 AlertLevels 一致）

const NUMBER = /^-?(?:0|[1-9]\d{0,17})(?:\.\d{1,12})?$/
export const LEVEL_KEYS = ['warn_low', 'warn_high', 'crit_low', 'crit_high'] as const
const levelNames: Record<(typeof LEVEL_KEYS)[number], string> = { warn_low: '预警下限', warn_high: '预警上限', crit_low: '严重下限', crit_high: '严重上限' }

export function toDraft(item: AlertItem): LevelDraft {
  return {
    metric_code: item.metric_code, enabled: item.enabled,
    warn_low: item.warn_low ?? '', warn_high: item.warn_high ?? '', crit_low: item.crit_low ?? '', crit_high: item.crit_high ?? '',
    sustain_minutes: String(item.sustain_minutes ?? ''),
  }
}
/** 返回第一条错误文字；没有问题返回 null。严重线必须比预警线更“远”（预警范围更宽松地包在严重范围里面）。 */
export function validateLevels(draft: LevelDraft): string | null {
  const values: Record<string, number | null> = {}
  for (const key of LEVEL_KEYS) {
    const raw = draft[key].trim()
    if (!raw) { values[key] = null; continue }
    if (!NUMBER.test(raw)) return `${levelNames[key]}请填写数字`
    values[key] = Number(raw)
  }
  const { warn_low: wl, warn_high: wh, crit_low: cl, crit_high: ch } = values
  if (wl == null && wh == null) return '请至少设置一条预警线'
  if (wl != null && wh != null && wl >= wh) return '预警下限必须小于预警上限'
  if ((cl != null && wl == null) || (ch != null && wh == null)) return '严重线要和同方向的预警线一起设置'
  if (cl != null && wl != null && cl >= wl) return '严重下限必须比预警下限更低'
  if (ch != null && wh != null && ch <= wh) return '严重上限必须比预警上限更高'
  if (cl != null && ch != null && cl >= ch) return '严重下限必须小于严重上限'
  const minutes = draft.sustain_minutes.trim()
  if (!/^\d{1,3}$/.test(minutes) || Number(minutes) < 1 || Number(minutes) > 240) return '持续时间请填 1–240 的整数分钟'
  return null
}
export function draftBody(draft: LevelDraft) {
  const level = (value: string) => (value.trim() ? value.trim() : null)
  return {
    metric_code: draft.metric_code, enabled: draft.enabled,
    warn_low: level(draft.warn_low), warn_high: level(draft.warn_high), crit_low: level(draft.crit_low), crit_high: level(draft.crit_high),
    sustain_minutes: Number(draft.sustain_minutes.trim()),
  }
}

// ---------------------------------------------------------------- 请求

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const statusOf = (reason: unknown) => (reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) || 0 : 0)
export const errorCode = codeOf
/** 是否是会话失效 / 没有权限（这类错误不必定时重试）。 */
export const isDenied = (reason: unknown) => [401, 403].includes(statusOf(reason)) || /FORBIDDEN|^AUTH_|HTTP_40[13]$/.test(codeOf(reason))

/**
 * 写操作：带 client_command_id；网络断开或网关 5xx 时用同一个编号最多重试 3 次（服务端按编号去重）。
 * 与塘总览共用 pondBoard/api.ts 的 submit（同时认 AdminRequestError 与 FarmRequestError）。
 */
export const send = submit

/** 给人看的错误文字：优先用服务端的中文说明（例如“已由李工处理”），去掉附带的 trace_id。 */
export function alertError(reason: unknown, fallback = '操作没有成功，请稍后再试。'): string {
  const code = codeOf(reason), status = statusOf(reason)
  if (/NETWORK/.test(code)) return '网络不稳定，没有成功。填写的内容还在，请稍后再试。'
  if (code === 'AUTH_REQUIRED' || status === 401) return '登录已过期，请重新登录。'
  if (code === 'SCOPE_FORBIDDEN' || status === 403) return '你没有这项操作的权限，请联系公司负责人开通。'
  const message = reason instanceof Error ? reason.message.replace(/\s*·\s*trace_id=\S+$/, '').trim() : ''
  if (message && message !== code && /[\u3400-\u9fff]/.test(message)) return message
  return uiError(reason, fallback)
}

/** 服务号状态文字：服务号未开通 / 已绑定 / 未绑定 / 未关注服务号。 */
export type OaState = 'disabled' | 'bound' | 'unbound' | 'unsubscribed'
export const oaStateText: Record<OaState, string> = { disabled: '服务号未开通', bound: '服务号已绑定', unbound: '服务号未绑定', unsubscribed: '未关注服务号' }

/** 本人的服务号状态：有 wechat_oa 时按它（已绑定但未关注优先提示未关注）；旧后端退回原来的 oa 字段。 */
export function myOaState(c: MyChannels): OaState {
  const oa = c.wechat_oa
  if (oa) return !oa.enabled ? 'disabled' : !oa.bound ? 'unbound' : oa.subscribed === false ? 'unsubscribed' : 'bound'
  return !c.oa.configured ? 'disabled' : c.oa.bound ? 'bound' : 'unbound'
}

/**
 * 接收人的服务号状态：已绑定且 oa_subscribed=false 显示未关注（字段缺失或 null 按已绑定）；服务号是否开通取“我的通知方式”的 wechat_oa.enabled（全公司同一配置）。
 * 还没读到我的通知方式时，只按 oa_bound 显示已绑定/未绑定。
 */
export function recipientOaState(r: Recipient, mine: MyChannels | null): OaState {
  if (mine?.wechat_oa && !mine.wechat_oa.enabled) return 'disabled'
  if (!r.channels.oa_bound) return 'unbound'
  return r.channels.oa_subscribed === false ? 'unsubscribed' : 'bound'
}

const enc = encodeURIComponent
export const alertsApi = {
  list: (c: FarmClient, org: string, params: { status: AlertStatus; unit_id?: string; kind?: AlertKind | ''; cursor?: string | null; limit?: number }) => {
    const q = new URLSearchParams({ status: params.status, limit: String(params.limit ?? 50) })
    if (params.unit_id) q.set('unit_id', params.unit_id)
    if (params.kind) q.set('kind', params.kind)
    if (params.cursor) q.set('cursor', params.cursor)
    return c.request<AlertPage>(c.organizationPath(org, '/alerts?' + q))
  },
  detail: (c: FarmClient, org: string, id: string) => c.request<AlertDetail>(c.organizationPath(org, `/alerts/${enc(id)}`)),
  claim: (c: FarmClient, org: string, id: string, revision: number) =>
    send<AlertDetail>(c, c.organizationPath(org, `/alerts/${enc(id)}/claim`), { revision }),
  handle: (c: FarmClient, org: string, id: string, body: { revision: number; measures: string[]; note: string | null; photo_ids: string[]; create_work_order: boolean }) =>
    send<AlertDetail>(c, c.organizationPath(org, `/alerts/${enc(id)}/handle`), body),
  note: (c: FarmClient, org: string, id: string, note: string) =>
    send<AlertDetail>(c, c.organizationPath(org, `/alerts/${enc(id)}/notes`), { note }),
  registerPhoto: (c: FarmClient, org: string, assetId: string, unitId: string | null) =>
    send<{ photo_id: string }>(c, c.organizationPath(org, '/photos'), {
      asset_id: assetId, capture_kind: 'ALBUM', time_source: 'UNKNOWN', category_code: 'ABNORMAL', note: '预警处理照片', ...(unitId ? { unit_id: unitId } : {}),
    }),

  overview: (c: FarmClient, org: string) => c.request<{ units: SettingsUnit[] }>(c.organizationPath(org, '/alert-settings')),
  unitSettings: (c: FarmClient, org: string, unitId: string) =>
    c.request<UnitAlertSettings>(c.organizationPath(org, `/units/${enc(unitId)}/alert-items`)),
  saveItems: (c: FarmClient, org: string, unitId: string, version: number, items: LevelDraft[]) =>
    send<UnitAlertSettings>(c, c.organizationPath(org, `/units/${enc(unitId)}/alert-items`), { expected_version: version, items: items.map(draftBody) }, 'PUT'),
  saveRecipients: (c: FarmClient, org: string, unitId: string, recipientsVersion: number, userIds: string[]) =>
    send<UnitAlertSettings>(c, c.organizationPath(org, `/units/${enc(unitId)}/alert-recipients`), { expected_version: recipientsVersion, user_ids: userIds }, 'PUT'),
  defaults: (c: FarmClient, org: string) => c.request<AlertDefaults>(c.organizationPath(org, '/alert-defaults')),
  saveDefaults: (c: FarmClient, org: string, version: number, items: LevelDraft[]) =>
    send<AlertDefaults>(c, c.organizationPath(org, '/alert-defaults'), {
      // 公司默认值没有“开启”概念（后端忽略 enabled），不提交
      expected_version: version, items: items.map(item => { const body: Partial<ReturnType<typeof draftBody>> = draftBody(item); delete body.enabled; return body }),
    }, 'PUT'),
  testSend: (c: FarmClient, org: string) => send<TestSendResult>(c, c.organizationPath(org, '/alert-test'), {}),
  myChannels: (c: FarmClient, org: string) => c.request<MyChannels>(c.organizationPath(org, '/me/alert-channels')),
  /** 管理员解除某位接收人的服务号绑定（需要 iot.alerts.configure；按命令编号幂等）。 */
  unbindOa: (c: FarmClient, org: string, userId: string) =>
    send<{ user_id: string; removed: boolean; unbound_by: string; receipt_id: string; replayed: boolean }>(c, c.organizationPath(org, `/alert-recipients/${enc(userId)}/wechat-oa`), {}, 'DELETE'),
}

/** 预警页改动后通知侧栏红点立即刷新。 */
export const ALERTS_CHANGED_EVENT = 'huahai-alerts-changed'
export const notifyAlertsChanged = () => window.dispatchEvent(new Event(ALERTS_CHANGED_EVENT))
