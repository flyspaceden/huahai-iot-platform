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
import type { BillingObject, Category, CompanyUnit, GrantRecord, Order, OrderItem, Promotion, TenantRow } from './membership.api'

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
/** 功能清单没读到时的兜底名称（与迁移 110、151 登记的功能一致）。 */
export const FEATURE_FALLBACK: Readonly<Record<string, string>> = {
  KB_RECOGNITION: '知识库拍照 AI 识别', QUALITY_REPORT_AI: '养殖质量报告 AI 解读', KOI_DAILY_SUMMARY: '锦鲤每日摘要',
  LAB_DOCUMENT: '检测报告识别', KOI_SCORING: '锦鲤品相评分', AI_REPORT_INSURER: 'AI 分析报告（承保基地）',
  POND_MAP: '塘口地图识别', SENSOR_DOCUMENT: '传感器说明书识别', STOCK_DOCUMENT: '进出库拍单识别', ORCHARD_CAMERA: '摄像头 AI 看图',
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

/** 一行用量归到哪一组；合计只算筛出的几组时也用它。 */
export const usageKey = (row: Pick<UsageRow, 'tenant_id' | 'feature_code' | 'model_code' | 'day'>, mode: GroupMode) => mode === 'company' ? row.tenant_id ?? '' : mode === 'feature' ? row.feature_code : mode === 'model' ? row.model_code : row.day
export function groupUsage(rows: readonly UsageRow[], mode: GroupMode, labels: UsageLabels): UsageGroupRow[] {
  const groups = new Map<string, UsageGroupRow>()
  for (const row of rows) {
    const key = usageKey(row, mode)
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
  write<T>(path: string, method: 'PUT' | 'POST', payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
}
const adminBillingTransport: BillingTransport = {
  read: path => adminApi.read(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
}
let transport: BillingTransport | null = null
/** 测试：换成别的实现；传 null 恢复默认。 */
export function setBillingTransport(next: BillingTransport | null) { transport = next }
/** 当前传输层（membership.api.ts 也用它）。 */
export const current = () => transport ?? (adminApi.mode === 'demo' ? demoBillingTransport : adminBillingTransport)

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

/** 演示用的 AI 会员数据：价格与参数、面积核定（版本号不符回 409，和收费服务一致）。 */
function createDemoMembership() {
  const settings: Record<string, unknown> = {
    ENFORCEMENT_MODE: 'METER_ONLY', COST_CAP_RATIO: 0.2, ANNUAL_PAID_MONTHS: 10, WARN_RATIO: 0.8, ORDER_HOLD_DAYS: 7,
    TRIAL: { enabled: false, days: 30, quota_ratio: 1 }, ADDON: { tiers: [0.5, 1], markup: 1.5 }, FIRST_EXHAUST_BONUS: { enabled: true, ratio: 0.5 },
  }
  const weekly = (fen: number) => (Math.round(fen * Number(settings.COST_CAP_RATIO) * 12 / 52 * 10000) / 10000).toFixed(4)
  const category = (code: string, name: string, size: string, measure: 'MU' | 'SQM', fen: number, multiplier: string): Category =>
    ({ category_code: code, name, unit_size: size, unit_measure: measure, monthly_price_fen: fen, multiplier, weekly_points_per_unit: weekly(fen), enabled: true, version: 1 })
  const categories: Category[] = [
    category('FISH', '养鱼', '1', 'MU', 1000, '1'), category('KOI', '养锦鲤', '100', 'SQM', 49000, '10'),
    category('ORCHARD', '种果树', '5', 'MU', 1500, '1'), category('VEGETABLE', '种菜', '1', 'MU', 600, '1'),
  ]
  const promotion = (code: string, name: string, ratio: string, threshold: number | null): Promotion =>
    ({ promotion_code: code, name, discount_ratio: ratio, threshold_units: threshold, starts_at: null, ends_at: null, enabled: false, version: 1 })
  const promotions: Promotion[] = [promotion('AREA_TIER', '面积阶梯', '0.8', 100), promotion('ALL_OBJECTS', '全开优惠', '0.95', null), promotion('FIRST_ORDER', '首单优惠', '0.9', null)]
  const tenant = (id: string, name: string, type: string, unverified: number): TenantRow => ({
    tenant_id: id, status: 'NONE', expires_at: null, entitled_objects: 0, verified_objects: 0, percent: null, pending_orders: [],
    unverified_hint: false, organization_name: name, business_type: type, unverified_count: unverified,
  })
  const tenants: TenantRow[] = [tenant('org-demo-koi', '示例锦鲤公司', 'KOI', 1), tenant('org-demo-fish', '示例养殖公司', 'AQUACULTURE', 2)]
  // 演示用的订单与赠送记录（只模拟页面要的流程，不算真实会员期和额度）
  const orders: Order[] = []
  const grants: Record<string, GrantRecord[]> = {}
  let seq = 0
  const nextId = () => `00000000-0000-4000-8000-${String(++seq).padStart(12, '0')}`
  const quoteOf = (org: string, payload: Record<string, unknown>) => {
    const ids = Array.isArray(payload.object_ids) ? payload.object_ids.map(String) : []
    const months = payload.cycle === 'YEAR' ? Number(settings.ANNUAL_PAID_MONTHS) : 1
    const items: OrderItem[] = ids.map(id => {
      const object = objects[org]?.find(row => row.object_id === id && row.status === 'VERIFIED')
      const kind = categories.find(row => row.category_code === object?.category_code)
      if (!object || !kind) throw fail('BILLING_NOT_VERIFIED', 409)
      return { object_id: id, display_name: object.display_name, category_code: kind.category_code, area_value: object.area_value, area_unit: object.area_unit,
        units: object.units, unit_price_fen: kind.monthly_price_fen, subtotal_fen: object.units * kind.monthly_price_fen * months }
    })
    const list = items.reduce((sum, item) => sum + item.subtotal_fen, 0)
    const from = new Date(), until = new Date(from)
    until.setMonth(until.getMonth() + (payload.cycle === 'YEAR' ? 12 : 1))
    return { list_fen: list, discount_fen: 0, promotion: null, payable_fen: list, covers_from: from.toISOString(), covers_until: until.toISOString(), items }
  }
  const syncPending = () => { for (const row of tenants) row.pending_orders = orders.filter(order => order.tenant_id === row.tenant_id && order.status === 'PENDING') }
  const unit = (id: string, name: string, type: string, area: string | null, areaUnit: string | null, business: string): Omit<CompanyUnit, 'billing'> =>
    ({ unit_id: id, name, unit_type: type, area_value: area, area_unit: areaUnit, status: 'ACTIVE', business_type: business, suggested_category: type === 'POND' ? (business === 'KOI' ? 'KOI' : 'FISH') : null })
  const units: Record<string, Array<Omit<CompanyUnit, 'billing'>>> = {
    'org-demo-koi': [unit('unit-koi-1', '1 号池', 'POND', null, null, 'KOI'), unit('unit-koi-2', '2 号池', 'POND', null, null, 'KOI'), unit('unit-koi-3', '3 号池', 'POND', null, null, 'KOI')],
    'org-demo-fish': [unit('unit-fish-1', '东塘', 'POND', '12', '亩', 'AQUACULTURE'), unit('unit-fish-2', '北边菜地', 'FIELD', '3', '亩', 'AQUACULTURE')],
  }
  const objects: Record<string, BillingObject[]> = {
    'org-demo-koi': [
      { object_id: 'unit-koi-1', display_name: '1 号池', category_code: 'KOI', area_value: '150', area_unit: 'SQM', units: 2, status: 'VERIFIED', version: 1, verified_at: '2026-12-10T10:00:00+08:00' },
      { object_id: 'unit-koi-2', display_name: '2 号池', category_code: 'KOI', area_value: '80', area_unit: 'SQM', units: 1, status: 'VERIFIED', version: 1, verified_at: '2026-12-10T10:00:00+08:00' },
    ],
    'org-demo-fish': [],
  }
  {
    // 一张公司自己申请、待确认到账的订单
    const q = quoteOf('org-demo-koi', { cycle: 'YEAR', object_ids: ['unit-koi-1', 'unit-koi-2'] })
    orders.push({ order_id: nextId(), order_no: 'DEMO000001', tenant_id: 'org-demo-koi', kind: 'OPEN', cycle: 'YEAR', status: 'PENDING', list_fen: q.list_fen, discount_fen: 0,
      promotion_name: null, payable_fen: q.payable_fen, paid_fen: null, refunded_fen: 0, covers_from: null, covers_until: null, hold_until: null, addon_ratio: null,
      created_by_kind: 'COMPANY', created_at: new Date().toISOString(), confirmed_at: null, items: q.items })
    syncPending()
  }
  const read = (base: string): unknown => {
    if (base === '/billing/settings') return { items: Object.entries(settings).map(([key, value]) => ({ key, value, updated_by: null, updated_at: null })) }
    if (base === '/billing/categories') return { items: categories }
    if (base === '/billing/promotions') return { items: promotions }
    if (base === '/billing/tenants') return { items: tenants }
    if (base === '/billing/watchlist') return { would_deny: [{ tenant_id: 'org-demo-fish', feature_code: 'KB_RECOGNITION', reason: 'NOT_ENTITLED', count: 6 }], projection: [{ tenant_id: 'org-demo-koi', percent: 64 }] }
    const t = base.match(/^\/billing\/tenants\/([^/]+)$/)
    if (t) {
      const row = tenants.find(item => item.tenant_id === decodeURIComponent(t[1]))
      if (!row) throw fail('BILLING_NOT_FOUND', 404)
      return { ...row, entitlements: [], orders: orders.filter(order => order.tenant_id === row.tenant_id).reverse(), grants: grants[row.tenant_id] ?? [] }
    }
    const m = base.match(/^\/billing\/tenants\/([^/]+)\/objects$/)
    if (m) {
      const org = decodeURIComponent(m[1])
      if (!units[org]) throw fail('BILLING_NOT_FOUND', 404)
      return { items: units[org].map(item => ({ ...item, billing: objects[org].find(object => object.object_id === item.unit_id) ?? null })), unmatched: [] }
    }
    return undefined
  }
  const apply = (path: string, payload: Record<string, unknown>): unknown => {
    let m = path.match(/^\/billing\/settings\/([^/]+)$/)
    if (m) {
      const key = decodeURIComponent(m[1])
      if (!(key in settings) || (key === 'ENFORCEMENT_MODE' && !payload.reason)) throw fail('BILLING_REQUEST_INVALID', 422)
      settings[key] = payload.value
      return { key, value: payload.value, updated_by: 'demo', updated_at: new Date().toISOString() }
    }
    m = path.match(/^\/billing\/categories\/([^/]+)$/)
    if (m) {
      const item = categories.find(row => row.category_code === decodeURIComponent(m![1]))
      if (!item || item.version !== payload.expected_version) throw fail('BILLING_CONFLICT', 409)
      const fen = Number(payload.monthly_price_fen)
      Object.assign(item, {
        name: String(payload.name), unit_size: String(payload.unit_size), unit_measure: payload.unit_measure, monthly_price_fen: fen,
        multiplier: String(payload.multiplier), weekly_points_per_unit: payload.weekly_points_per_unit == null ? weekly(fen) : Number(payload.weekly_points_per_unit).toFixed(4),
        enabled: payload.enabled === true, version: item.version + 1,
      })
      return item
    }
    m = path.match(/^\/billing\/promotions\/([^/]+)$/)
    if (m) {
      const item = promotions.find(row => row.promotion_code === decodeURIComponent(m![1]))
      if (!item) throw fail('BILLING_NOT_FOUND', 404)
      if (item.version !== payload.expected_version) throw fail('BILLING_CONFLICT', 409)
      Object.assign(item, {
        name: String(payload.name), discount_ratio: String(payload.discount_ratio), threshold_units: (payload.threshold_units as number | undefined) ?? null,
        starts_at: (payload.starts_at as string | undefined) ?? null, ends_at: (payload.ends_at as string | undefined) ?? null, enabled: payload.enabled === true, version: item.version + 1,
      })
      return item
    }
    m = path.match(/^\/billing\/tenants\/([^/]+)\/(quote|orders)$/)
    if (m) {
      const org = decodeURIComponent(m[1])
      if (!objects[org]) throw fail('BILLING_NOT_FOUND', 404)
      const q = quoteOf(org, payload)
      if (m[2] === 'quote') return q
      const order: Order = {
        order_id: nextId(), order_no: `DEMO${String(seq).padStart(6, '0')}`, tenant_id: org, kind: payload.kind as Order['kind'], cycle: (payload.cycle as Order['cycle']) ?? null,
        status: payload.confirm ? 'ACTIVE' : 'PENDING', list_fen: q.list_fen, discount_fen: 0, promotion_name: null, payable_fen: q.payable_fen,
        paid_fen: payload.confirm ? q.payable_fen : null, refunded_fen: 0, covers_from: q.covers_from, covers_until: q.covers_until, hold_until: null, addon_ratio: null,
        created_by_kind: 'PLATFORM', created_at: new Date().toISOString(), confirmed_at: payload.confirm ? new Date().toISOString() : null, items: q.items,
      }
      orders.push(order)
      syncPending()
      return order
    }
    m = path.match(/^\/billing\/orders\/([^/]+)\/(confirm|cancel|refund)$/)
    if (m) {
      const order = orders.find(row => row.order_id === decodeURIComponent(m![1]))
      if (!order) throw fail('BILLING_NOT_FOUND', 404)
      if (m[2] === 'refund') {
        if (order.status !== 'ACTIVE' && order.status !== 'PARTIALLY_REFUNDED') throw fail('BILLING_CONFLICT', 409)
        const amount = Number(payload.amount_fen) || 0
        if (order.refunded_fen + amount > (order.paid_fen ?? 0)) throw fail('BILLING_CONFLICT', 409)
        if (amount > 0) {
          order.refunded_fen += amount
          order.status = order.refunded_fen >= (order.paid_fen ?? 0) ? 'REFUNDED' : 'PARTIALLY_REFUNDED'
        }
      } else {
        if (order.status !== 'PENDING') throw fail('BILLING_CONFLICT', 409)
        if (m[2] === 'confirm' && payload.paid_fen != null && payload.paid_fen !== order.payable_fen && !payload.reason) throw fail('BILLING_REQUEST_INVALID', 422)
        Object.assign(order, m[2] === 'confirm'
          ? { status: 'ACTIVE', paid_fen: (payload.paid_fen as number | undefined) ?? order.payable_fen, confirmed_at: new Date().toISOString() }
          : { status: 'CANCELLED' })
      }
      syncPending()
      return order
    }
    if (path === '/billing/grants') {
      const targets = payload.scope === 'TENANT' ? [String(payload.tenant_id)] : tenants.filter(row => ['TRIAL', 'GIFT', 'ACTIVE', 'EXPIRING'].includes(row.status)).map(row => row.tenant_id)
      const batch = nextId()
      for (const id of targets) {
        (grants[id] ??= []).unshift({ grant_id: nextId(), batch_id: batch, kind: payload.kind as GrantRecord['kind'], campaign: String(payload.campaign), reason: String(payload.reason),
          actor: 'demo', payload: {}, created_at: new Date().toISOString() })
      }
      return { affected: targets.length, batch_id: batch }
    }
    m = path.match(/^\/billing\/tenants\/([^/]+)\/objects\/([^/]+)$/)
    if (m) {
      const org = decodeURIComponent(m[1]), id = decodeURIComponent(m[2])
      const list = objects[org], kind = categories.find(row => row.category_code === payload.category_code)
      if (!list || !kind) throw fail('BILLING_REQUEST_INVALID', 422)
      const prior = list.find(row => row.object_id === id)
      const unitName = units[org]?.find(row => row.unit_id === id)?.name
      if (!unitName) throw fail('BILLING_NOT_FOUND', 404)
      if ((prior?.version ?? 0) !== payload.expected_version) throw fail('BILLING_CONFLICT', 409)
      const per = { SQM: 1, MU: 2000 / 3, HA: 10000 } as const
      const x = Number(payload.area_value) * per[payload.area_unit as 'MU'] / per[kind.unit_measure] / Number(kind.unit_size)
      const next: BillingObject = {
        object_id: id, display_name: unitName, category_code: kind.category_code, area_value: String(payload.area_value),
        area_unit: payload.area_unit as 'MU', units: Math.max(1, Math.ceil(Math.round(x * 1e6) / 1e6)), status: payload.retired ? 'RETIRED' : 'VERIFIED',
        version: (prior?.version ?? 0) + 1, verified_at: new Date().toISOString(),
      }
      if (prior) Object.assign(prior, next)
      else list.push(next)
      return next
    }
    return undefined
  }
  return { read, apply }
}

export function createDemoBillingTransport(): BillingTransport {
  const membership = createDemoMembership()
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
    const member = membership.apply(path, payload)
    if (member !== undefined) return structuredClone(member)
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
      const member = membership.read(base)
      if (member !== undefined) return structuredClone(member) as T
      throw fail('RESOURCE_NOT_FOUND', 404)
    },
    async write<T>(path: string, method: 'PUT' | 'POST', payload: Record<string, unknown>, key: string) {
      const replayKey = `${method} ${path}|${key}`
      if (replays.has(replayKey)) return structuredClone(replays.get(replayKey)) as T
      const result = apply(path, payload)
      replays.set(replayKey, result)
      return structuredClone(result) as T
    },
  }
}
const demoBillingTransport = createDemoBillingTransport()
