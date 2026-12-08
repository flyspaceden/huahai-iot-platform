// 平台“AI 用量与成本”接口（只平台超级管理员，8081 转发收费服务，billing_admin.py）：
//   GET /billing/models                         {items:[模型], unregistered:[{model_code, calls, last_seen}]}
//   PUT /billing/models/{model_code}            {provider, meter_kind, display_name, tiers? | unit_price?}
//   GET /billing/features                       {items:[功能], unregistered:[{system, feature_code, calls, last_seen}]}
//   PUT /billing/features/{feature_code}        {name, payer, multiplier}（system 固定 IOT）
//   GET /billing/usage/summary?from&to[&tenant_id&feature&model]        {rows, unreported, truncated}
//   GET /billing/usage/records?from&to[&tenant_id&feature&model&limit&before]   {items, next_before}
// 金额都是字符串（元）。保存操作人由 8081 在服务端填，页面不传。写操作带 Idempotency-Key，结果不确定时沿用原键重试。
import { adminApi } from '../api'
import { insurerErrorText, insurerErrorUncertain, newKey } from '../insurers/insurers.api'

export type MeterKind = 'TOKEN' | 'CALL' | 'IMAGE' | 'SECOND'
export type Payer = 'TENANT' | 'PLATFORM'
export type Outcome = 'SUCCEEDED' | 'REJECTED' | 'FAILED' | 'UNKNOWN'

export interface PriceTier {
  /** 输入 token 上限（含）；最后一档为 null，表示“以上”。 */
  up_to_input_tokens: number | null
  /** 元 / 百万 token */
  input: string
  output: string
}
export interface BillingModel {
  model_code: string
  provider: string
  meter_kind: MeterKind
  display_name: string
  price: { price_id: string; effective_from: string; tiers: PriceTier[] | null; unit_price: string | null } | null
}
export interface UnregisteredModel { model_code: string; calls: number; last_seen: string | null }
export interface ModelsData { items: BillingModel[]; unregistered: UnregisteredModel[] }

export interface BillingFeature {
  system: string
  feature_code: string
  name: string
  payer: Payer
  multiplier: string
}
export interface UnregisteredFeature { system: string; feature_code: string; calls: number; last_seen: string | null }
export interface FeaturesData { items: BillingFeature[]; unregistered: UnregisteredFeature[] }

/** 收费服务按“北京时间的日 × 公司 × 功能 × 模型 × 结果 × 谁出钱”汇总的最细行。 */
export interface UsageRow {
  day: string
  tenant_id: string | null
  feature_code: string
  model_code: string
  outcome: Outcome
  payer: Payer | null
  calls: number
  input_tokens: number | null
  image_tokens: number | null
  output_tokens: number | null
  seconds: string | null
  cost_yuan: string | null
  unpriced_calls: number
}
export interface UnreportedRow { day: string; tenant_id: string | null; feature_code: string; model_code: string; calls: number }
export interface UsageSummary { rows: UsageRow[]; unreported: UnreportedRow[]; truncated: boolean }

export interface UsageRecord {
  usage_id: string
  feature_code: string
  tenant_id: string | null
  object_ids: string[] | null
  model_code: string
  outcome: Outcome
  input_tokens: number | null
  image_tokens: number | null
  output_tokens: number | null
  payer: Payer | null
  cost_yuan: string | null
  /** 记账时匹配到的价格；空 = 模型当时没有登记成本。 */
  price_id?: string | null
  /** 从历史数据导入的行（没有 price_id，但成本是真实的）。 */
  imported?: boolean
  occurred_at: string | null
  created_at: string
}
/** 明细行是否“未登记成本”：只有模型没有价格、且不是导入的行才算；有价格但没用量（失败 / 结果不明）的不算。 */
export const recordUnpriced = (row: UsageRecord) => row.cost_yuan == null && !row.price_id && !row.imported
export interface UsageRecordsPage { items: UsageRecord[]; next_before: string | null }

export interface UsageFilter { from: string; to: string; tenant_id?: string; feature?: string; model?: string }
export interface RecordsFilter extends UsageFilter { limit?: number; before?: string }

export interface ModelPayload {
  provider: string
  meter_kind: MeterKind
  display_name: string
  tiers?: PriceTier[]
  unit_price?: string
}
export interface FeaturePayload { name: string; payer: Payer; multiplier: string }

/* ———————— 中文文字 ———————— */

export const OUTCOME_TEXT: Record<Outcome, string> = { SUCCEEDED: '成功', REJECTED: '结果未采用', FAILED: '失败', UNKNOWN: '结果不明' }
export const payerText = (payer: Payer | null | undefined) => payer === 'TENANT' ? '公司额度' : payer === 'PLATFORM' ? '平台承担' : '未登记'
export const METER_TEXT: Record<MeterKind, string> = { TOKEN: '按 token', CALL: '按次', IMAGE: '按张', SECOND: '按秒' }
export const METER_UNIT: Record<Exclude<MeterKind, 'TOKEN'>, string> = { CALL: '元/次', IMAGE: '元/张', SECOND: '元/秒' }
/** 功能清单没读到时的兜底名称（与迁移 110 的初始功能一致）。 */
export const FEATURE_FALLBACK: Readonly<Record<string, string>> = {
  KB_RECOGNITION: '知识库拍照 AI 识别', QUALITY_REPORT_AI: '养殖质量报告 AI 解读', KOI_DAILY_SUMMARY: '锦鲤每日摘要',
  LAB_DOCUMENT: '检测报告识别', KOI_SCORING: '锦鲤品相评分', AI_REPORT_INSURER: 'AI 分析报告（承保基地）',
  POND_MAP: '塘口地图识别', SENSOR_DOCUMENT: '传感器说明书识别',
}

/* ———————— 金额：字符串 ↔ 整数“微元”（1 元 = 1,000,000），避免小数误差 ———————— */

/** "0.009916" → 9916。空值或格式不对按 0。 */
export function toMicro(value: string | null | undefined): number {
  if (value == null) return 0
  const text = String(value).trim()
  const m = text.match(/^(-?)(\d+)(?:\.(\d+))?$/)
  if (!m) return 0
  const frac = (m[3] ?? '').padEnd(7, '0')
  // 第 7 位小数四舍五入（收费服务给的是 6 位，这里只防万一）
  const micro = Number(m[2]) * 1_000_000 + Number(frac.slice(0, 6)) + (Number(frac[6]) >= 5 ? 1 : 0)
  return m[1] ? -micro : micro
}
/** 9916 → "0.0099"（保留 digits 位小数，四舍五入）。 */
export function formatMicro(micro: number, digits = 4): string {
  const negative = micro < 0
  const scale = 10 ** (6 - digits)
  const units = Math.round(Math.abs(micro) / scale)
  const whole = Math.floor(units / 10 ** digits)
  const frac = digits > 0 ? '.' + String(units % 10 ** digits).padStart(digits, '0') : ''
  return `${negative && units ? '-' : ''}${whole.toLocaleString('en-US')}${frac}`
}
const plainMicro = (micro: number) => formatMicro(micro, 6).replace(/,/g, '')

/* ———————— 前端汇总 ———————— */

export type GroupMode = 'company' | 'feature' | 'model' | 'day'
export const GROUP_TITLE: Record<GroupMode, string> = { company: '公司', feature: '功能', model: '模型', day: '日期' }
export interface UsageGroupRow {
  key: string
  label: string
  calls: number
  succeeded: number
  notSucceeded: number
  inputTokens: number
  outputTokens: number
  costMicro: number
  /** 模型没登记成本、没算进成本的次数。 */
  unpricedCalls: number
}
export interface UsageLabels { company: (tenantId: string | null) => string; feature: (code: string) => string; model: (code: string) => string }

export function groupUsage(rows: readonly UsageRow[], mode: GroupMode, labels: UsageLabels): UsageGroupRow[] {
  const groups = new Map<string, UsageGroupRow>()
  for (const row of rows) {
    const key = mode === 'company' ? row.tenant_id ?? '' : mode === 'feature' ? row.feature_code : mode === 'model' ? row.model_code : row.day
    const label = mode === 'company' ? labels.company(row.tenant_id) : mode === 'feature' ? labels.feature(row.feature_code) : mode === 'model' ? labels.model(row.model_code) : row.day
    const group = groups.get(key) ?? { key, label, calls: 0, succeeded: 0, notSucceeded: 0, inputTokens: 0, outputTokens: 0, costMicro: 0, unpricedCalls: 0 }
    const calls = Number(row.calls) || 0
    group.calls += calls
    if (row.outcome === 'SUCCEEDED') group.succeeded += calls
    else group.notSucceeded += calls
    group.inputTokens += Number(row.input_tokens) || 0
    group.outputTokens += Number(row.output_tokens) || 0
    group.costMicro += toMicro(row.cost_yuan)
    group.unpricedCalls += Number(row.unpriced_calls) || 0
    groups.set(key, group)
  }
  const list = [...groups.values()]
  return mode === 'day' ? list.sort((a, b) => b.key.localeCompare(a.key)) : list.sort((a, b) => b.costMicro - a.costMicro || b.calls - a.calls || a.label.localeCompare(b.label, 'zh'))
}

export interface UsageTotals { calls: number; costMicro: number; notSucceededMicro: number; platformMicro: number; unpricedCalls: number; unreportedCalls: number }
export function usageTotals(summary: UsageSummary): UsageTotals {
  const totals: UsageTotals = { calls: 0, costMicro: 0, notSucceededMicro: 0, platformMicro: 0, unpricedCalls: 0, unreportedCalls: 0 }
  for (const row of summary.rows) {
    const cost = toMicro(row.cost_yuan)
    totals.calls += Number(row.calls) || 0
    totals.costMicro += cost
    if (row.outcome !== 'SUCCEEDED') totals.notSucceededMicro += cost
    if (row.payer === 'PLATFORM') totals.platformMicro += cost
    totals.unpricedCalls += Number(row.unpriced_calls) || 0
  }
  for (const row of summary.unreported) totals.unreportedCalls += Number(row.calls) || 0
  return totals
}

/** 一格 CSV：有逗号/引号/换行时加引号；以 = + - @ 开头的文字前加 '，防止表格软件当公式执行。 */
function csvCell(value: string | number): string {
  let text = String(value)
  if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = `'${text}`
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}
/** 当前汇总表 → CSV 文本（不带 BOM，下载时再加）。成本导出 6 位小数，和收费服务一致；未登记成本的次数单列，成本里没算它们。 */
export function usageCsv(rows: readonly UsageGroupRow[], groupTitle = '汇总项'): string {
  const head = [groupTitle, '调用次数', '成功', '未成功', '输入 token', '输出 token', '成本（元）', '未登记成本次数']
  const lines = rows.map(row => [row.label, row.calls, row.succeeded, row.notSucceeded, row.inputTokens, row.outputTokens, plainMicro(row.costMicro), row.unpricedCalls])
  return [head, ...lines].map(line => line.map(csvCell).join(',')).join('\r\n')
}

/* ———————— 日期（北京时间） ———————— */

export function shanghaiDay(at = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(at)
}
export function shiftDay(day: string, days: number): string {
  const at = new Date(`${day}T00:00:00Z`)
  at.setUTCDate(at.getUTCDate() + days)
  return at.toISOString().slice(0, 10)
}
export function daySpan(from: string, to: string): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1
}
export const MAX_RANGE_DAYS = 92

/* ———————— 错误文字 ———————— */

const BILLING_ERRORS: Record<string, string> = {
  BILLING_UNAVAILABLE: '收费服务暂时不可用，请稍后再试',
  BILLING_REQUEST_INVALID: '填写的内容不符合要求',
}
const codeOf = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : ''
/** 后端 error.message（去掉末尾的 trace_id）；不是中文时返回空。 */
function backendMessage(reason: unknown): string {
  if (!(reason instanceof Error)) return ''
  const text = reason.message.replace(/ · trace_id=.*$/, '').trim()
  return text && text !== codeOf(reason) && /[一-龥]/.test(text) ? text : ''
}
export function billingErrorText(reason: unknown): string {
  const code = codeOf(reason)
  if (BILLING_ERRORS[code]) return backendMessage(reason) || `${BILLING_ERRORS[code]}。`
  return backendMessage(reason) || insurerErrorText(reason)
}
/** 保存结果是否不确定：这时下次保存沿用同一个 Idempotency-Key。 */
export function billingErrorUncertain(reason: unknown): boolean {
  const code = codeOf(reason)
  if (code === 'BILLING_REQUEST_INVALID') return false
  return code === 'BILLING_UNAVAILABLE' || insurerErrorUncertain(reason)
}
export { newKey }

/* ———————— 传输层：默认走 adminApi；演示模式换成内存实现 ———————— */

export interface BillingTransport {
  read<T>(path: string): Promise<T>
  write<T>(path: string, method: 'PUT', payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
const adminBillingTransport: BillingTransport = {
  read: path => adminApi.read(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: BillingTransport | null = null
/** 测试：换成别的实现；传 null 恢复默认。 */
export function setBillingTransport(next: BillingTransport | null) { transport = next }
const current = () => transport ?? (adminApi.mode === 'demo' ? demoBillingTransport : adminBillingTransport)

const seg = (value: string) => encodeURIComponent(value)
function query(filter: Record<string, string | number | undefined>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(filter)) if (value !== undefined && value !== '') params.set(key, String(value))
  return params.toString()
}
const invalid = () => new Error('BILLING_RESPONSE_INVALID')

export async function fetchModels(): Promise<ModelsData> {
  const data = await current().read<Partial<ModelsData>>('/billing/models')
  if (!data || !Array.isArray(data.items)) throw invalid()
  return { items: data.items, unregistered: Array.isArray(data.unregistered) ? data.unregistered : [] }
}
export function saveModel(code: string, payload: ModelPayload, idempotencyKey: string = newKey()): Promise<BillingModel> {
  return current().write<BillingModel>(`/billing/models/${seg(code)}`, 'PUT', { ...payload }, idempotencyKey)
}
export async function fetchFeatures(): Promise<FeaturesData> {
  const data = await current().read<Partial<FeaturesData>>('/billing/features')
  if (!data || !Array.isArray(data.items)) throw invalid()
  return { items: data.items, unregistered: Array.isArray(data.unregistered) ? data.unregistered : [] }
}
export function saveFeature(code: string, payload: FeaturePayload, idempotencyKey: string = newKey()): Promise<BillingFeature> {
  return current().write<BillingFeature>(`/billing/features/${seg(code)}`, 'PUT', { ...payload }, idempotencyKey)
}
export async function fetchUsageSummary(filter: UsageFilter): Promise<UsageSummary> {
  const data = await current().read<Partial<UsageSummary>>(`/billing/usage/summary?${query({ from: filter.from, to: filter.to, tenant_id: filter.tenant_id, feature: filter.feature, model: filter.model })}`)
  if (!data || !Array.isArray(data.rows)) throw invalid()
  return { rows: data.rows, unreported: Array.isArray(data.unreported) ? data.unreported : [], truncated: data.truncated === true }
}
export async function fetchUsageRecords(filter: RecordsFilter): Promise<UsageRecordsPage> {
  const data = await current().read<Partial<UsageRecordsPage>>(`/billing/usage/records?${query({ from: filter.from, to: filter.to, tenant_id: filter.tenant_id, feature: filter.feature, model: filter.model, limit: filter.limit, before: filter.before })}`)
  if (!data || !Array.isArray(data.items)) throw invalid()
  return { items: data.items, next_before: typeof data.next_before === 'string' ? data.next_before : null }
}

/* ———————— 演示数据（VITE_ADMIN_MODE=demo） ———————— */

const fail = (reasonCode: string, status: number) => Object.assign(new Error(reasonCode), { reasonCode, status })
export function createDemoBillingTransport(): BillingTransport {
  const models: BillingModel[] = ['qwen3.8-flash', 'qwen3-vl-plus', 'qwen4-35b-a3b', 'qwen4-max', 'qwen3.8-max-0902']
    .map(code => ({ model_code: code, provider: 'bailian', meter_kind: 'TOKEN' as const, display_name: code, price: null }))
  models[0].price = { price_id: 'demo-price-1', effective_from: '2026-01-01T00:00:00+08:00', tiers: [{ up_to_input_tokens: null, input: '0.8', output: '2.7' }], unit_price: null }
  const unregisteredModels: UnregisteredModel[] = [{ model_code: 'koi-rank-20261205', calls: 2, last_seen: '2026-12-07T10:20:00+08:00' }]
  const features: BillingFeature[] = [
    ['KB_RECOGNITION', 'TENANT'], ['QUALITY_REPORT_AI', 'TENANT'], ['KOI_DAILY_SUMMARY', 'TENANT'], ['LAB_DOCUMENT', 'TENANT'],
    ['KOI_SCORING', 'TENANT'], ['AI_REPORT_INSURER', 'PLATFORM'], ['POND_MAP', 'PLATFORM'], ['SENSOR_DOCUMENT', 'PLATFORM'],
  ].map(([code, payer]) => ({ system: 'IOT', feature_code: code, name: FEATURE_FALLBACK[code], payer: payer as Payer, multiplier: '1' }))
  const row = (over: Partial<UsageRow>): UsageRow => ({ day: '2026-12-07', tenant_id: 'ORG-HUHAI', feature_code: 'KB_RECOGNITION', model_code: 'qwen3.8-flash', outcome: 'SUCCEEDED', payer: 'TENANT', calls: 1, input_tokens: 0, image_tokens: 0, output_tokens: 0, seconds: null, cost_yuan: null, unpriced_calls: 0, ...over })
  const rows: UsageRow[] = [
    row({ day: '2026-12-05', calls: 7, input_tokens: 12_480, output_tokens: 690, cost_yuan: '0.011847' }),
    row({ day: '2026-12-07', calls: 5, input_tokens: 8_494, output_tokens: 471, cost_yuan: '0.008067' }),
    row({ day: '2026-12-07', outcome: 'REJECTED', calls: 1, input_tokens: 1_620, output_tokens: 88, cost_yuan: '0.001534' }),
    row({ day: '2026-12-06', tenant_id: 'org-demo-2', feature_code: 'KOI_SCORING', model_code: 'koi-rank-20261205', calls: 2, input_tokens: null, output_tokens: null, cost_yuan: null, unpriced_calls: 2 }),
    row({ day: '2026-12-06', tenant_id: null, feature_code: 'POND_MAP', model_code: 'qwen4-max', payer: 'PLATFORM', calls: 1, input_tokens: 5_200, output_tokens: 940, cost_yuan: null, unpriced_calls: 1 }),
  ]
  const unreported: UnreportedRow[] = [{ day: '2026-12-07', tenant_id: 'ORG-HUHAI', feature_code: 'KB_RECOGNITION', model_code: 'qwen3.8-flash', calls: 1 }]
  const records: UsageRecord[] = rows.flatMap((item, index) => Array.from({ length: Math.min(item.calls, 3) }, (_, n) => ({
    usage_id: `demo-usage-${index}-${n}`, feature_code: item.feature_code, tenant_id: item.tenant_id, object_ids: item.tenant_id ? ['unit-demo-1'] : [],
    model_code: item.model_code, outcome: item.outcome, payer: item.payer,
    input_tokens: item.input_tokens == null ? null : Math.round(item.input_tokens / item.calls), image_tokens: null,
    output_tokens: item.output_tokens == null ? null : Math.round(item.output_tokens / item.calls),
    cost_yuan: item.cost_yuan == null ? null : formatMicro(Math.round(toMicro(item.cost_yuan) / item.calls), 6),
    price_id: item.unpriced_calls > 0 ? null : `demo-price-${item.model_code}`, imported: false,
    occurred_at: `${item.day}T${String(9 + n).padStart(2, '0')}:${String(10 + index).padStart(2, '0')}:00+08:00`,
    created_at: `${item.day}T${String(9 + n).padStart(2, '0')}:${String(10 + index).padStart(2, '0')}:01+08:00`,
  }))).sort((a, b) => b.created_at.localeCompare(a.created_at))
  const replays = new Map<string, unknown>()
  const matches = (item: { day?: string; tenant_id: string | null; feature_code: string; model_code: string }, params: URLSearchParams, day: string) =>
    (!params.get('from') || day >= params.get('from')!) && (!params.get('to') || day <= params.get('to')!)
    && (!params.get('tenant_id') || item.tenant_id === params.get('tenant_id'))
    && (!params.get('feature') || item.feature_code === params.get('feature'))
    && (!params.get('model') || item.model_code === params.get('model'))
  const apply = (path: string, payload: Record<string, unknown>): unknown => {
    let m = path.match(/^\/billing\/models\/([^/]+)$/)
    if (m) {
      const code = decodeURIComponent(m[1])
      let model = models.find(item => item.model_code === code)
      if (!model) {
        model = { model_code: code, provider: String(payload.provider ?? ''), meter_kind: payload.meter_kind as MeterKind, display_name: String(payload.display_name ?? code), price: null }
        models.push(model)
        const left = unregisteredModels.findIndex(item => item.model_code === code)
        if (left >= 0) unregisteredModels.splice(left, 1)
      }
      if (model.price && payload.meter_kind !== model.meter_kind) throw fail('BILLING_REQUEST_INVALID', 422)
      Object.assign(model, { provider: String(payload.provider), meter_kind: payload.meter_kind, display_name: String(payload.display_name) })
      if (payload.tiers || payload.unit_price) {
        model.price = { price_id: `demo-price-${Date.now()}`, effective_from: new Date().toISOString(), tiers: (payload.tiers as PriceTier[] | undefined) ?? null, unit_price: (payload.unit_price as string | undefined) ?? null }
      }
      return structuredClone(model)
    }
    m = path.match(/^\/billing\/features\/([^/]+)$/)
    if (m) {
      const code = decodeURIComponent(m[1])
      let feature = features.find(item => item.feature_code === code)
      if (!feature) { feature = { system: 'IOT', feature_code: code, name: '', payer: 'TENANT', multiplier: '1' }; features.push(feature) }
      Object.assign(feature, { name: String(payload.name), payer: payload.payer, multiplier: String(payload.multiplier) })
      return structuredClone(feature)
    }
    throw fail('RESOURCE_NOT_FOUND', 404)
  }
  return {
    async read<T>(path: string) {
      const [base, search = ''] = path.split('?')
      const params = new URLSearchParams(search)
      if (base === '/billing/models') return structuredClone({ items: models, unregistered: unregisteredModels }) as T
      if (base === '/billing/features') return structuredClone({ items: features, unregistered: [] }) as T
      if (base === '/billing/usage/summary') {
        return structuredClone({ rows: rows.filter(item => matches(item, params, item.day)), unreported: unreported.filter(item => matches(item, params, item.day)), truncated: false }) as T
      }
      if (base === '/billing/usage/records') {
        const limit = Number(params.get('limit') ?? 50), before = params.get('before')
        const list = records.filter(item => matches(item, params, item.created_at.slice(0, 10)) && (!before || item.created_at < before))
        const items = list.slice(0, limit)
        return structuredClone({ items, next_before: list.length > limit ? items.at(-1)!.created_at : null }) as T
      }
      throw fail('RESOURCE_NOT_FOUND', 404)
    },
    async write<T>(path: string, method: 'PUT', payload: Record<string, unknown>, key: string) {
      const replayKey = `${method} ${path}|${key}`
      if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
      const result = apply(path, payload)
      replays.set(replayKey, result)
      return structuredClone(result) as T
    },
  }
}
const demoBillingTransport = createDemoBillingTransport()
