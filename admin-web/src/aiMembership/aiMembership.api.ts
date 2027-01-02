// 公司侧“AI 会员”（AI 计费第二期 Task 13）：对接农事服务 /organizations/{org}/ai-membership*。
// 页面只显示百分比和“周一 0 点重置”，不出现点数；金额接口给的是分，页面显示成元。
import type { FarmClient } from '../api/farm'
import { submit } from '../pondBoard/api'

export type MembershipStatus = 'NONE' | 'TRIAL' | 'GIFT' | 'ACTIVE' | 'EXPIRING' | 'EXPIRED'
export type OrderKind = 'OPEN' | 'RENEW' | 'ADD_OBJECT' | 'ADDON'
export type OrderCycle = 'MONTH' | 'YEAR'
export type OrderStatus = 'PENDING' | 'ACTIVE' | 'CANCELLED' | 'REFUNDED' | 'PARTIALLY_REFUNDED'

export interface MembershipItem {
  object_id: string | null; display_name: string | null; category_code: string | null
  area_value: string | number | null; area_unit: string | null; units: number | null
  unit_price_fen: number | null; subtotal_fen: number | null
}
export interface MembershipOrder {
  order_id: string; order_no: string | null; tenant_id: string | null; kind: OrderKind; cycle: OrderCycle | null; status: OrderStatus
  list_fen: number | null; discount_fen: number | null; promotion_name: string | null; payable_fen: number | null; paid_fen: number | null
  covers_from: string | null; covers_until: string | null; hold_until: string | null; addon_ratio: string | number | null
  created_by_kind: string | null; created_at: string | null; confirmed_at: string | null; items: MembershipItem[]
}
export interface MembershipOverview {
  status: MembershipStatus | null; expires_at: string | null; days_left: number | null; percent: number | null
  warn: boolean | null; resets_at: string | null; bonus_notice: boolean | null; entitled_count: number | null
  can_manage: boolean; unavailable: boolean
  // 接口另带 pending_orders；页面统一用“我的申请”列表（/orders）一处来源，不读这一项
}
export interface MembershipObject {
  unit_id: string; name: string; station_name?: string | null; unit_type: 'POND' | 'FIELD'; verified: boolean
  category_code: string | null; category_name: string | null; area_value: string | number | null; area_unit: string | null
  units: number | null; monthly_fen: number | null; entitled: boolean; entitled_until: string | null
}
export interface MembershipQuote {
  list_fen: number; discount_fen: number; payable_fen: number; covers_from: string | null; covers_until: string | null
  promotion: { code: string | null; name: string | null } | null; items: MembershipItem[]
}
export interface QuoteRequest { kind: OrderKind; cycle?: OrderCycle; object_ids?: string[]; addon_ratio?: number }

const base = (client: FarmClient, org: string, path = '') => client.organizationPath(org, '/ai-membership' + path)

export const aiMembershipApi = {
  overview: (client: FarmClient, org: string) => client.request<MembershipOverview>(base(client, org)),
  objects: (client: FarmClient, org: string) => client.request<{ items: MembershipObject[] }>(base(client, org, '/objects')).then(value => value.items ?? []),
  /** 报价不写库：不带操作编号（接口拒收多余字段） */
  quote: (client: FarmClient, org: string, body: QuoteRequest) => client.request<MembershipQuote>(base(client, org, '/quote'), 'POST', body),
  orders: (client: FarmClient, org: string) => client.request<{ items: MembershipOrder[] }>(base(client, org, '/orders')).then(value => value.items ?? []),
  /** 下单带操作编号（submit 自动加 client_command_id，重试用同一个编号，只生效一次） */
  create: (client: FarmClient, org: string, body: QuoteRequest) => submit<MembershipOrder>(client, base(client, org, '/orders'), { ...body }),
  /** 撤回：接口只收 reason，不带操作编号；重复撤回服务端原样返回已撤回的订单 */
  cancel: (client: FarmClient, org: string, orderId: string) => client.request<MembershipOrder>(base(client, org, `/orders/${encodeURIComponent(orderId)}/cancel`), 'POST', {}),
}

export const ADDON_TIERS = [0.5, 1] as const

export const statusText: Record<MembershipStatus, string> = {
  NONE: '未开通', TRIAL: '试用中', GIFT: '赠送中', ACTIVE: '已开通', EXPIRING: '快到期', EXPIRED: '已到期',
}
export const orderStatusText: Record<OrderStatus, string> = {
  PENDING: '待确认到账', ACTIVE: '已生效', CANCELLED: '已撤回', REFUNDED: '已退款', PARTIALLY_REFUNDED: '部分退款',
}
export const kindText: Record<OrderKind, string> = { OPEN: '开通', RENEW: '续费', ADD_OBJECT: '加塘/地块', ADDON: '加量' }
export const cycleText: Record<OrderCycle, string> = { MONTH: '月付', YEAR: '年付' }
const areaUnitText: Record<string, string> = { MU: '亩', SQM: '平方米', HA: '公顷' }
export const unitTypeText: Record<string, string> = { POND: '塘', FIELD: '地块' }

/** 加量档位的文字，例如 0.5 → “本周 +50%”。 */
export const addonText = (ratio: string | number | null | undefined) => {
  const value = Number(ratio)
  return Number.isFinite(value) && value > 0 ? `本周 +${Math.round(value * 100)}%` : ''
}

/** 分 → “2,745 元”“0.5 元”。 */
export function fenText(fen: number | null | undefined): string {
  if (typeof fen !== 'number' || !Number.isFinite(fen)) return '—'
  return `${(fen / 100).toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: 2 })} 元`
}

export function areaText(value: string | number | null | undefined, unit: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '面积未填'
  const number = Number(value)
  const shown = Number.isFinite(number) ? String(Number(number.toFixed(4))) : String(value)
  return `${shown} ${areaUnitText[unit ?? ''] ?? unit ?? ''}`.trim()
}

const dateParts = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' })
/** 北京时间的日期 YYYY-MM-DD；本来就是日期的原样返回。 */
export function dateText(value: string | null | undefined): string {
  if (!value) return '—'
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value
  const time = new Date(value)
  if (Number.isNaN(time.getTime())) return value
  const parts = Object.fromEntries(dateParts.formatToParts(time).map(part => [part.type, part.value]))
  return `${parts.year}-${parts.month}-${parts.day}`
}

/**
 * 到期类时刻（expires_at / covers_until / hold_until / entitled_until 等）的北京日期。
 * 后端存的是“最后一天的 24 点”= 次日 0 点（不含），直接按日期显示会晚一天；
 * 这里先减 1 毫秒再取日期，得到“最后有效的那一天”。本来就是日期的原样返回。
 */
export function endDateText(value: string | null | undefined): string {
  if (!value) return '—'
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value
  const time = Date.parse(value)
  if (Number.isNaN(time)) return value
  return dateText(new Date(time - 1).toISOString())
}
