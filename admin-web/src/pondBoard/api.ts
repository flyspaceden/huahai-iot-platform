// 塘总览页面的接口与统一提交：网络失败时用同一个操作编号自动重试，用户只看到“保存中/已保存”。
import { FarmClient, FarmRequestError } from '../api/farm'

export interface StockEstimate { count: string | null; weight_kg: string | null; basis: 'EXACT' | 'ESTIMATED' | 'UNKNOWN' }
export interface PondCycle {
  cycle_id: string; species: string | null; opened_at: string; days: number; opening_balance: boolean
  fish_per_jin: string | null; conflict: boolean; stock: StockEstimate; unreconciled_feeds: number
}
export interface PondCard {
  unit_id: string; station_id: string; group_id: string | null; name: string; code: string | null
  /** 'FIELD' 是种植地块，不放苗、没有“空塘”一说。 */
  unit_type?: string
  responsible: boolean; status: 'STOCKED' | 'EMPTY'; cycle: PondCycle | null
  today: { date: string; feed_kg: string | null; mortality_count: string | null; record_count: number }
}
export interface TimelineItem {
  record_id: string; record_kind: string; revision_no: number; occurred_at: string; business_date: string
  note: string | null; opening_balance: boolean; unreconciled: boolean; has_photo: boolean; review_required: boolean
  count: string | null; weight_kg: string | null; feed_kg: string | null
}
export interface PondDetail extends PondCard {
  area_value: string | null; area_unit: string | null
  totals: Record<string, string | null> | null; timeline: TimelineItem[]
}
export interface ReviewFlag { code: string; message: string }
export interface ReviewRecord {
  record_id: string; record_kind: string; revision_id: string; revision: number; occurred_at: string
  note: string | null; count: string | null; weight_kg: string | null; feed_kg: string | null; flags: ReviewFlag[]
}
export interface ReviewDay { unit_id: string; unit_name: string | null; date: string; records: ReviewRecord[]; flagged_count: number }
export interface UnreconciledFeed {
  record_id: string; current_version: number; occurred_at: string; business_date: string; unit_id: string
  unit_name: string | null; line_no: number; product_id: string | null; feed_name: string; quantity_kg: string
}
export interface FeedSource {
  source_kind: 'ISSUE' | 'ALLOCATION'; source_id: string; issue_line_id: string; source_binding_revision_id: string
  allocation_id: string | null; allocation_revision_id: string | null; lot_id: string; feed_name: string
  brand: string | null; lot_number: string; source_quantity_kg: string; occurred_at: string
}

export function newCommandId() {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : 'xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx'.replace(/x/g, () => Math.floor(Math.random() * 16).toString(16))
}

// 网络断开、网关 5xx：同一个操作编号可以安全重试。
// 后台（IAM 会话）里 requestFarm 抛 AdminRequestError（编号带 ADMIN_ 前缀），本地演练抛 FarmRequestError；两种都认。
const RETRYABLE = /^(?:ADMIN_)?(?:NETWORK_UNAVAILABLE|RETRYABLE_UNAVAILABLE|HTTP_50[234])$/
const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
const statusOf = (reason: unknown) => (reason && typeof reason === 'object' && 'status' in reason ? Number((reason as { status: unknown }).status) || 0 : 0)

/** 同一个 client_command_id 最多重试 3 次；服务端按编号去重，不会重复记账。 */
export async function submit<T>(client: FarmClient, path: string, body: Record<string, unknown>, method = 'POST'): Promise<T> {
  const command = { client_command_id: newCommandId(), ...body }
  let last: unknown
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try { return await client.request<T>(path, method, command) }
    catch (reason) {
      last = reason
      if (!RETRYABLE.test(codeOf(reason))) throw reason
      await new Promise(resolve => setTimeout(resolve, 600 * (attempt + 1)))
    }
  }
  throw last
}

/** 给人看的错误文字。服务端返回的中文说明（如 409“已由某某处理”）原样显示，去掉后台附带的 trace_id。 */
export function plainError(reason: unknown, fallback = '操作没有成功，请稍后再试。') {
  const code = codeOf(reason), status = statusOf(reason)
  if (!code && !(reason instanceof FarmRequestError)) return fallback
  if (/NETWORK_UNAVAILABLE/.test(code)) return /读取|读到/.test(fallback) ? '网络不稳定，' + fallback : '网络不稳定，没有保存成功。填写的内容还在，请稍后再点保存。'
  if (code === 'VERSION_CONFLICT') return '这条记录刚被别人改过，已为你刷新，请再看一眼。'
  if (code === 'SCOPE_FORBIDDEN' || status === 403) return '你没有这项操作的权限，请联系公司负责人开通。'
  if (code === 'AUTH_REQUIRED' || status === 401) return '登录已过期，请重新登录。'
  const message = reason instanceof Error ? reason.message.replace(/\s*·\s*trace_id=\S+$/, '').trim() : ''
  // 本地演练（FarmRequestError）保持原行为：服务端说明直接显示
  if (reason instanceof FarmRequestError) return message || fallback
  return message && message !== code && /[\u3400-\u9fff]/.test(message) ? message : fallback
}

export const pondApi = {
  cards: (c: FarmClient, org: string, params: { station_id?: string; mine?: boolean; day?: string } = {}) => {
    const q = new URLSearchParams()
    if (params.station_id) q.set('station_id', params.station_id)
    if (params.mine) q.set('mine', 'true')
    if (params.day) q.set('day', params.day)
    return c.request<{ date: string; items: PondCard[] }>(c.organizationPath(org, '/pond-board' + (q.size ? '?' + q : '')))
  },
  detail: (c: FarmClient, org: string, unitId: string) =>
    c.request<PondDetail>(c.organizationPath(org, `/pond-board/units/${encodeURIComponent(unitId)}`)),
  /** days：看最近多少天，接口最多给 62 天。 */
  reviewDays: (c: FarmClient, org: string, stationId?: string, days = 7) =>
    c.request<{ items: ReviewDay[] }>(c.organizationPath(org, `/pond-board/review-days?days=${days}` + (stationId ? '&station_id=' + encodeURIComponent(stationId) : ''))),
  confirmDay: (c: FarmClient, org: string, unitId: string, day: string, revisionIds: string[]) =>
    submit<{ confirmed: number; skipped_revision_ids: string[] }>(
      c, c.organizationPath(org, `/pond-board/units/${encodeURIComponent(unitId)}/days/${day}/confirm`), { revision_ids: revisionIds }),
  /** 早的在前；太多时只给最早的一批，has_more 为真。 */
  unreconciled: (c: FarmClient, org: string, stationId?: string) =>
    c.request<{ items: UnreconciledFeed[]; has_more?: boolean }>(c.organizationPath(org, '/pond-board/unreconciled-feeds' + (stationId ? '?station_id=' + encodeURIComponent(stationId) : ''))),
  feedSources: (c: FarmClient, org: string, unitId: string) =>
    c.request<{ items: FeedSource[] }>(c.organizationPath(org, '/production/feed-sources?unit_id=' + encodeURIComponent(unitId))),
  event: <T = { record_id: string; cycle_id: string | null }>(c: FarmClient, org: string, body: Record<string, unknown>) =>
    submit<T>(c, c.organizationPath(org, '/production/events'), body),
  record: (c: FarmClient, org: string, recordId: string) =>
    c.request<{ record: { current_version: number }; payload: Record<string, unknown> }>(c.organizationPath(org, `/records/${encodeURIComponent(recordId)}`)),
  correct: (c: FarmClient, org: string, recordId: string, version: number, reason: string, production: Record<string, unknown>) =>
    submit(c, c.organizationPath(org, `/records/${encodeURIComponent(recordId)}/corrections`), { expected_version: version, reason, production }),
}
