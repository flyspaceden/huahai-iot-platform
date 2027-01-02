// 平台“AI 会员”接口（只平台超级管理员，8081 转发收费服务，billing_admin.py；共用约定 E）：
//   GET /billing/settings                         {items:[{key, value, updated_by, updated_at}]}
//   PUT /billing/settings/{key}                   {value, reason?}（改 ENFORCEMENT_MODE 必须带 reason）
//   GET /billing/categories · PUT …/{code}        {name, unit_size, unit_measure, monthly_price_fen, multiplier, weekly_points_per_unit?, enabled, apply_now?, expected_version}
//   GET /billing/promotions · PUT …/{code}        {name, discount_ratio, threshold_units?, starts_at?, ends_at?, enabled, expected_version}
//   GET /billing/tenants                          {items:[公司行]}（收费服务还不认识的公司也在，状态 NONE）
//   GET /billing/tenants/{org}/objects            {items:[生产单元 + suggested_category + billing], unmatched:[计费对象]}
//   PUT /billing/tenants/{org}/objects/{unit}     {category_code, area_value, area_unit, retired?, reason, expected_version}
//   GET /billing/tenants/{org}                    公司行 + {entitlements, orders, grants}
//   POST /billing/tenants/{org}/quote             {kind, cycle?, object_ids?, addon_ratio?} → 报价
//   POST /billing/tenants/{org}/orders            报价请求 + {confirm?}（confirm=true：平台代办，建完立刻按应付确认）→ 订单
//   POST /billing/orders/{id}/confirm             {paid_fen?, reason?}（实收和应付不同时必须带 reason）
//   POST /billing/orders/{id}/cancel              {reason?}
//   POST /billing/orders/{id}/refund              {amount_fen, reason, ends_at?, drop_object_ids?}
//   POST /billing/grants                          {scope, tenant_id?, kind, object_ids?, days?, points?, ratio?, campaign, reason}
//   GET /billing/watchlist?days                   {would_deny:[{tenant_id, feature_code, reason, count}], projection:[{tenant_id, percent}]}
// 建单、退款、赠送的幂等编号由 8081 用 Idempotency-Key 算出，页面不传。
// 金额一律整数“分”；页面输入用元，提交前换成分。操作人由 8081 在服务端填，页面不传。
import { billingErrorText, current, newKey } from './billing.api'

export type Mode = 'METER_ONLY' | 'OBSERVE' | 'ENFORCE'
export type CategoryMeasure = 'MU' | 'SQM'
export type AreaUnit = 'MU' | 'SQM' | 'HA'
export type MemberStatus = 'NONE' | 'TRIAL' | 'GIFT' | 'ACTIVE' | 'EXPIRING' | 'EXPIRED'
export type OrderKind = 'OPEN' | 'RENEW' | 'ADD_OBJECT' | 'ADDON'
export type OrderStatus = 'PENDING' | 'ACTIVE' | 'CANCELLED' | 'REFUNDED' | 'PARTIALLY_REFUNDED'
export type Cycle = 'MONTH' | 'YEAR'

export interface SettingItem { key: string; value: unknown; updated_by?: string | null; updated_at?: string | null }
/** 参数：键 → 值（ENFORCEMENT_MODE、COST_CAP_RATIO、TRIAL…，见共用约定 C）。 */
export type Settings = Record<string, unknown>

export interface Category {
  category_code: string
  name: string
  /** 数字字符串，例如 "1"、"100" */
  unit_size: string
  unit_measure: CategoryMeasure
  monthly_price_fen: number
  multiplier: string
  weekly_points_per_unit: string
  enabled: boolean
  version: number
}
export interface CategoryPayload {
  name: string
  unit_size: string
  unit_measure: CategoryMeasure
  monthly_price_fen: number
  multiplier: string
  /** 不带 = 收费服务按 月价 × 成本上限比例 × 12 ÷ 52 自动算 */
  weekly_points_per_unit?: string
  enabled: boolean
  /** true = 立即对所有会员生效；不带或 false = 只对新购和续费生效 */
  apply_now?: boolean
  expected_version: number
}

export interface Promotion {
  promotion_code: 'FIRST_ORDER' | 'ALL_OBJECTS' | 'AREA_TIER' | string
  name: string
  /** 折扣比例，例如 "0.9" = 9 折 */
  discount_ratio: string
  threshold_units: number | null
  starts_at: string | null
  ends_at: string | null
  enabled: boolean
  version: number
}
export interface PromotionPayload {
  name: string
  discount_ratio: string
  threshold_units?: number
  starts_at?: string
  ends_at?: string
  enabled: boolean
  expected_version: number
}

/** 收费服务里的计费对象（核定结果）。 */
export interface BillingObject {
  object_id: string
  display_name: string
  category_code: string
  area_value: string
  area_unit: AreaUnit
  units: number
  status: 'VERIFIED' | 'RETIRED' | string
  version: number
  verified_by?: string | null
  verified_at: string | null
  entitled_until?: string | null
}
/** 面积核定表的一行：农事库里的生产单元 + 建议类别 + 核定结果（没核定为 null）。 */
export interface CompanyUnit {
  unit_id: string
  name: string
  station_name?: string | null
  unit_type: 'POND' | 'COOP' | 'FIELD' | 'OTHER' | string
  /** 公司自报面积（农事库原样） */
  area_value: string | null
  area_unit: string | null
  status: string
  business_type?: string | null
  suggested_category: string | null
  billing: BillingObject | null
}
export interface ObjectsData { items: CompanyUnit[]; unmatched: BillingObject[] }
/** 名称不传：8081 一律取农事库里这个单元的名字。 */
export interface ObjectPayload {
  category_code: string
  area_value: string
  area_unit: AreaUnit
  retired?: boolean
  reason: string
  expected_version: number
}

export interface OrderItem {
  object_id: string
  display_name: string
  category_code: string
  area_value: string
  area_unit: AreaUnit
  units: number
  unit_price_fen: number
  subtotal_fen: number
}
export interface Order {
  order_id: string
  order_no: string
  tenant_id: string
  kind: OrderKind
  cycle: Cycle | null
  status: OrderStatus
  list_fen: number
  discount_fen: number
  promotion_name: string | null
  payable_fen: number
  paid_fen: number | null
  /** 这张订单已经记过的退款合计（分） */
  refunded_fen: number
  covers_from: string | null
  covers_until: string | null
  hold_until: string | null
  addon_ratio: string | null
  created_by_kind: 'COMPANY' | 'PLATFORM'
  created_at: string
  confirmed_at: string | null
  items: OrderItem[]
}
export interface TenantRow {
  tenant_id: string
  status: MemberStatus
  expires_at: string | null
  /** 离到期还有几天（向上取整）；收费服务还不认识的公司没有这一项。 */
  days_left?: number | null
  entitled_objects: number
  verified_objects: number
  percent: number | null
  pending_orders: Order[]
  unverified_hint: boolean
  organization_name: string | null
  business_type: string | null
  /** 还没核定的塘和地块个数；读不出来为 null */
  unverified_count: number | null
}
export interface Entitlement {
  entitlement_id: string
  object_id: string
  starts_at: string
  ends_at: string
  source: 'PAID' | 'GIFT' | 'TRIAL'
  order_id: string | null
  grant_id: string | null
  category_code: string
  units: number
  revoked_at: string | null
  active: boolean
}
export interface GrantRecord {
  grant_id: string
  batch_id: string
  kind: GrantKind
  campaign: string
  reason: string
  actor: string
  payload: Record<string, unknown>
  created_at: string
}
export interface TenantDetail extends TenantRow { entitlements: Entitlement[]; orders: Order[]; grants: GrantRecord[] }

export interface QuotePayload { kind: OrderKind; cycle?: Cycle; object_ids?: string[]; addon_ratio?: string }
export interface Quote {
  list_fen: number
  discount_fen: number
  promotion: { code: string; name: string } | null
  payable_fen: number
  covers_from: string | null
  covers_until: string | null
  items: OrderItem[]
}
export interface ConfirmPayload { paid_fen?: number; reason?: string }
export interface CancelPayload { reason?: string }
export interface RefundPayload { amount_fen: number; reason: string; ends_at?: string; drop_object_ids?: string[] }
export type GrantKind = 'OBJECT_DAYS' | 'WEEK_POINTS' | 'WEEK_RATIO' | 'EXTEND_DAYS' | 'RESET'
export interface GrantPayload {
  scope: 'TENANT' | 'ALL_ACTIVE'
  tenant_id?: string
  kind: GrantKind
  object_ids?: string[]
  days?: number
  points?: string
  /** 本周基础额度的比例，例如 "0.5" */
  ratio?: string
  campaign: string
  reason: string
}
export interface GrantResult { affected: number; batch_id: string }

export interface Watchlist {
  would_deny: Array<{ tenant_id: string; feature_code: string; reason: string; count: number }>
  projection: Array<{ tenant_id: string; percent: number }>
}

/* ———————— 中文文字 ———————— */

export const MODE_TEXT: Record<Mode, string> = { METER_ONLY: '只记账', OBSERVE: '观察', ENFORCE: '真拦截' }
export const MEASURE_TEXT: Record<AreaUnit, string> = { MU: '亩', SQM: '平方米', HA: '公顷' }
export const STATUS_TEXT: Record<MemberStatus, string> = { NONE: '未开通', TRIAL: '试用中', GIFT: '赠送中', ACTIVE: '已开通', EXPIRING: '即将到期', EXPIRED: '已到期' }
export const ORDER_KIND_TEXT: Record<OrderKind, string> = { OPEN: '开通', RENEW: '续费', ADD_OBJECT: '加塘/地块', ADDON: '加量包' }
export const ORDER_STATUS_TEXT: Record<OrderStatus, string> = { PENDING: '待确认到账', ACTIVE: '已生效', CANCELLED: '已取消', REFUNDED: '已退款', PARTIALLY_REFUNDED: '部分退款' }
export const CYCLE_TEXT: Record<Cycle, string> = { MONTH: '月付', YEAR: '年付' }
export const SOURCE_TEXT: Record<Entitlement['source'], string> = { PAID: '付费', GIFT: '赠送', TRIAL: '试用' }
export const DENY_TEXT: Record<string, string> = { NOT_ENTITLED: '没开通', EXPIRED: '已到期', QUOTA_EXHAUSTED: '额度用完' }
export const UNIT_TYPE_TEXT: Record<string, string> = { POND: '塘', FIELD: '地块', COOP: '鸡舍', OTHER: '其他' }

/** 这家公司的塘分在两个以上基地：这时才提基地名。 */
export const manyStations = (units: readonly CompanyUnit[]) => new Set(units.map(unit => unit.station_name).filter(Boolean)).size > 1
/** 塘编号 → 名字；几个基地都有“1号塘”时，重名的带上基地名。 */
export function unitNames(units: readonly CompanyUnit[]): Map<string, string> {
  const sites = manyStations(units), times = new Map<string, number>()
  for (const unit of units) times.set(unit.name, (times.get(unit.name) ?? 0) + 1)
  return new Map(units.map(unit => [unit.unit_id, sites && unit.station_name && times.get(unit.name)! > 1 ? `${unit.station_name} ${unit.name}` : unit.name]))
}

/** 分 → “1,234.50 元” */
export function fenText(fen: number): string {
  const negative = fen < 0
  const abs = Math.abs(Math.round(fen))
  return `${negative ? '-' : ''}${Math.floor(abs / 100).toLocaleString('en-US')}.${String(abs % 100).padStart(2, '0')} 元`
}
/** 元的输入（最多两位小数）→ 分；格式不对返回 null。用字符串拆，不走浮点乘法。 */
export function yuanToFen(text: string): number | null {
  const m = text.trim().match(/^(\d{1,7})(?:\.(\d{1,2}))?$/)
  if (!m) return null
  return Number(m[1]) * 100 + Number((m[2] ?? '').padEnd(2, '0'))
}
/** 分 → 元的输入框文字（"12.5"、"6"）。 */
export function fenToYuanInput(fen: number): string {
  return (fen / 100).toFixed(2).replace(/\.?0+$/, '')
}

const SQM_PER: Record<AreaUnit, number> = { SQM: 1, MU: 2000 / 3, HA: 10000 }
/** 单元数（同收费服务 billing._units）：换成类别单位后除以单元大小，不足一个向上取整，最少 1。 */
export function unitsOf(area: number, areaUnit: AreaUnit, size: number, measure: CategoryMeasure): number {
  const x = area * SQM_PER[areaUnit] / SQM_PER[measure] / size
  return Math.max(1, Math.ceil(Math.round(x * 1e6) / 1e6))
}

/** 保存时的错误文字：版本不符（409）说明别人先改过。 */
export function membershipErrorText(reason: unknown): string {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : ''
  const status = reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) : 0
  if (code === 'BILLING_CONFLICT' || (status === 409 && code !== 'BILLING_NOT_VERIFIED')) return '内容已被别人改过，请刷新'
  return billingErrorText(reason)
}

/* ———————— 读写 ———————— */

const seg = (value: string) => encodeURIComponent(value)
const invalid = () => new Error('BILLING_RESPONSE_INVALID')
async function items<T>(path: string): Promise<T[]> {
  const data = await current().read<{ items?: T[] }>(path)
  if (!data || !Array.isArray(data.items)) throw invalid()
  return data.items
}

export async function fetchSettings(): Promise<Settings> {
  const list = await items<SettingItem>('/billing/settings')
  return Object.fromEntries(list.map(item => [item.key, item.value]))
}
export function saveSetting(key: string, value: unknown, reason?: string, idempotencyKey: string = newKey()): Promise<SettingItem> {
  const payload: Record<string, unknown> = { value }
  if (reason) payload.reason = reason
  return current().write<SettingItem>(`/billing/settings/${seg(key)}`, 'PUT', payload, idempotencyKey)
}
export const fetchCategories = () => items<Category>('/billing/categories')
export function saveCategory(code: string, payload: CategoryPayload, idempotencyKey: string = newKey()): Promise<Category> {
  return current().write<Category>(`/billing/categories/${seg(code)}`, 'PUT', { ...payload }, idempotencyKey)
}
export const fetchPromotions = () => items<Promotion>('/billing/promotions')
export function savePromotion(code: string, payload: PromotionPayload, idempotencyKey: string = newKey()): Promise<Promotion> {
  return current().write<Promotion>(`/billing/promotions/${seg(code)}`, 'PUT', { ...payload }, idempotencyKey)
}
export const fetchTenants = () => items<TenantRow>('/billing/tenants')
export async function fetchObjects(orgId: string): Promise<ObjectsData> {
  const data = await current().read<Partial<ObjectsData>>(`/billing/tenants/${seg(orgId)}/objects`)
  if (!data || !Array.isArray(data.items)) throw invalid()
  return { items: data.items, unmatched: Array.isArray(data.unmatched) ? data.unmatched : [] }
}
export function saveObject(orgId: string, unitId: string, payload: ObjectPayload, idempotencyKey: string = newKey()): Promise<BillingObject> {
  return current().write<BillingObject>(`/billing/tenants/${seg(orgId)}/objects/${seg(unitId)}`, 'PUT', { ...payload }, idempotencyKey)
}
export async function fetchWatchlist(days: number): Promise<Watchlist> {
  const data = await current().read<Partial<Watchlist>>(`/billing/watchlist?days=${days}`)
  if (!data || !Array.isArray(data.would_deny)) throw invalid()
  return { would_deny: data.would_deny, projection: Array.isArray(data.projection) ? data.projection : [] }
}
export async function fetchTenant(orgId: string): Promise<TenantDetail> {
  const data = await current().read<Partial<TenantDetail>>(`/billing/tenants/${seg(orgId)}`)
  if (!data || typeof data.tenant_id !== 'string') throw invalid()
  return {
    ...(data as TenantDetail),
    pending_orders: Array.isArray(data.pending_orders) ? data.pending_orders : [],
    entitlements: Array.isArray(data.entitlements) ? data.entitlements : [],
    orders: Array.isArray(data.orders) ? data.orders : [],
    grants: Array.isArray(data.grants) ? data.grants : [],
  }
}
/** 报价不写任何东西，Idempotency-Key 每次新给。 */
export function quote(orgId: string, payload: QuotePayload): Promise<Quote> {
  return current().write<Quote>(`/billing/tenants/${seg(orgId)}/quote`, 'POST', { ...payload }, newKey())
}
export function createOrder(orgId: string, payload: QuotePayload & { confirm?: boolean }, idempotencyKey: string = newKey()): Promise<Order> {
  return current().write<Order>(`/billing/tenants/${seg(orgId)}/orders`, 'POST', { ...payload }, idempotencyKey)
}
export function confirmOrder(id: string, payload: ConfirmPayload, idempotencyKey: string = newKey()): Promise<Order> {
  return current().write<Order>(`/billing/orders/${seg(id)}/confirm`, 'POST', { ...payload }, idempotencyKey)
}
export function cancelOrder(id: string, payload: CancelPayload, idempotencyKey: string = newKey()): Promise<Order> {
  return current().write<Order>(`/billing/orders/${seg(id)}/cancel`, 'POST', { ...payload }, idempotencyKey)
}
export function refundOrder(id: string, payload: RefundPayload, idempotencyKey: string = newKey()): Promise<Order> {
  return current().write<Order>(`/billing/orders/${seg(id)}/refund`, 'POST', { ...payload }, idempotencyKey)
}
export function grant(payload: GrantPayload, idempotencyKey: string = newKey()): Promise<GrantResult> {
  return current().write<GrantResult>('/billing/grants', 'POST', { ...payload }, idempotencyKey)
}
