// 设备中心的筛选与分组：纯函数，不碰界面。
// 默认排列：探头归到所在盒子下（每个盒子一张卡），卡片按塘口分组；不在塘里的盒子归到所属基地的“未安装”组，没有基地的归“未分配基地”。
// 同组、同卡沿用后端的排序（有问题的在前）。
import { boardStatus, deviceTitle, type DataStatus, type Device } from './api'

export type KindFilter = '' | 'GATEWAY' | 'SENSOR'
/** 状态卡筛选：五种数据状态之一，或“待修”（有未完成维修单）。 */
export type StatusFilter = '' | DataStatus | 'ORDERS'
export interface DeviceFilters { station: string; unit: string; status: StatusFilter; kind: KindFilter; q: string }
export const NO_FILTERS: DeviceFilters = { station: '', unit: '', status: '', kind: '', q: '' }
/** 基地筛选里的“未分配基地”。 */
export const NO_STATION = 'none'

// 地址栏参数：加 device_ 前缀，不和加盒子 / 加探头用的 station_id、unit_id、GUIDE_QUERY_KEYS 冲突
const KEYS = { station: 'device_station', unit: 'device_pond', status: 'device_status', kind: 'device_type', q: 'device_q' } as const
const STATUSES: ReadonlyArray<Exclude<StatusFilter, ''>> = ['OFFLINE', 'NO_DATA', 'DELAYED', 'NORMAL', 'NOT_INSTALLED', 'ORDERS']
const KIND_IN_URL: Record<Exclude<KindFilter, ''>, string> = { GATEWAY: 'box', SENSOR: 'probe' }

export function readFilters(search: string): DeviceFilters {
  const q = new URLSearchParams(search)
  const station = q.get(KEYS.station) ?? ''
  const status = q.get(KEYS.status) ?? ''
  const kind = q.get(KEYS.kind)
  return {
    station,
    // 塘口只在选了基地后才有意义
    unit: station && station !== NO_STATION ? q.get(KEYS.unit) ?? '' : '',
    status: (STATUSES as readonly string[]).includes(status) ? status as StatusFilter : '',
    kind: kind === 'box' ? 'GATEWAY' : kind === 'probe' ? 'SENSOR' : '',
    q: q.get(KEYS.q) ?? '',
  }
}

/** 把筛选写进地址栏（replaceState，不新增历史记录；其他参数原样保留）。 */
export function writeFilters(filters: DeviceFilters) {
  const q = new URLSearchParams(window.location.search)
  const values: Record<keyof DeviceFilters, string> = { ...filters, kind: filters.kind ? KIND_IN_URL[filters.kind] : '' }
  for (const key of Object.keys(KEYS) as Array<keyof DeviceFilters>) {
    if (values[key]) q.set(KEYS[key], values[key]); else q.delete(KEYS[key])
  }
  const next = window.location.pathname + (q.size ? '?' + q : '') + window.location.hash
  if (next !== window.location.pathname + window.location.search + window.location.hash) window.history.replaceState(window.history.state, '', next)
}

export interface DeviceCard {
  key: string
  /** 盒子不在列表里（例如只看得到探头所在的塘）时为空。 */
  box: Device | null
  gatewayId: string
  probes: Device[]
  station: string | null
  /** 在塘里时的塘口；不在塘里为空（归“未安装”组）。 */
  unit: string | null
  unitName: string | null
  /** 后端排序里最靠前的位置（盒子或它任一探头）：有问题的卡排在前面。 */
  order: number
}

/** 探头归到所在盒子下：每个盒子一张卡；卡的位置跟盒子走。 */
export function buildCards(items: ReadonlyArray<Device>): DeviceCard[] {
  const cards = new Map<string, DeviceCard>()
  const cardOf = (gatewayId: string, order: number) => {
    let card = cards.get(gatewayId)
    if (!card) { card = { key: gatewayId || '-', box: null, gatewayId, probes: [], station: null, unit: null, unitName: null, order }; cards.set(gatewayId, card) }
    card.order = Math.min(card.order, order)
    return card
  }
  items.forEach((d, index) => {
    const card = cardOf(d.gateway_id ?? '', index)
    if (d.kind === 'GATEWAY') card.box = d
    else card.probes.push(d)
  })
  for (const card of cards.values()) {
    const at = card.box ?? card.probes.find(p => p.installed) ?? card.probes[0]
    card.station = at?.station_id ?? null
    card.unit = at?.installed ? at.unit_id ?? null : null
    card.unitName = card.unit ? at?.unit_name ?? null : null
  }
  return [...cards.values()].sort((a, b) => a.order - b.order)
}

export function inScope(card: DeviceCard, f: Pick<DeviceFilters, 'station' | 'unit'>) {
  if (f.station === NO_STATION) return card.station == null
  if (f.station && card.station !== f.station) return false
  return !f.unit || card.unit === f.unit
}

/** “只看有问题的设备”（原有口径）。 */
export const isProblem = (d: Device) => (d.installed && boardStatus(d) !== 'NORMAL') || d.open_orders > 0 || Boolean(d.config_pending)

const squash = (s: string) => s.toLowerCase().replace(/\s+/g, '')
/** 搜索按名称、型号、地址模糊匹配（名称里已含型号与“地址N”）；空格分开的几个词都要命中。 */
export function searchTokens(q: string) { return q.trim().split(/\s+/).map(squash).filter(Boolean) }
function searchHit(d: Device, tokens: string[]) {
  if (!tokens.length) return true
  const text = squash(deviceTitle(d) + (d.address != null ? ` 地址${d.address}` : ''))
  return tokens.every(t => text.includes(t))
}

function statusHit(d: Device, status: StatusFilter) {
  if (!status) return true
  if (d.scrapped) return false // 已报废不计入状态数字，状态筛选也不列
  return status === 'ORDERS' ? d.open_orders > 0 : boardStatus(d) === status
}

/**
 * 按类型、状态、搜索、“只看有问题”筛一张卡：卡内只列命中的探头；
 * 盒子不命中但有探头命中时仍显示盒子（标题）。搜索命中盒子时，它的探头也算命中搜索。
 */
export function filterCard(card: DeviceCard, f: DeviceFilters, problemsOnly: boolean): DeviceCard | null {
  const tokens = searchTokens(f.q)
  const passes = (d: Device) => statusHit(d, f.status) && (!problemsOnly || isProblem(d)) && (!f.kind || d.kind === f.kind)
  const boxSearch = card.box ? searchHit(card.box, tokens) : false
  const boxShown = Boolean(card.box && passes(card.box) && boxSearch)
  const probes = card.probes.filter(p => passes(p) && (boxSearch || searchHit(p, tokens)))
  if (!boxShown && !probes.length) return null
  return { ...card, probes }
}

export interface DeviceGroup { key: string; station: string | null; unit: string | null; unitName: string | null; cards: DeviceCard[] }

/** 卡片按塘口分组；不在塘里的按基地归“未安装”组，排在塘口组后面。 */
export function groupCards(cards: ReadonlyArray<DeviceCard>): DeviceGroup[] {
  const groups = new Map<string, DeviceGroup>()
  for (const card of cards) {
    const key = card.unit ? `u:${card.unit}` : `n:${card.station ?? ''}`
    const group = groups.get(key) ?? { key, station: card.station, unit: card.unit, unitName: card.unitName, cards: [] }
    group.cards.push(card)
    groups.set(key, group)
  }
  // Map 保持插入顺序 = 卡片顺序（有问题的在前）；未安装组放到最后
  return [...groups.values()].sort((a, b) => Number(!a.unit) - Number(!b.unit))
}

export type StatusCounts = Record<DataStatus, number> & { open_orders: number }
/** 状态卡数字：只随基地 / 塘口变化；已报废不计入（与后端概况一致）。 */
export function countStatus(cards: ReadonlyArray<DeviceCard>): StatusCounts {
  const counts: StatusCounts = { NORMAL: 0, DELAYED: 0, OFFLINE: 0, NO_DATA: 0, NOT_INSTALLED: 0, open_orders: 0 }
  for (const card of cards) {
    for (const d of card.box ? [card.box, ...card.probes] : card.probes) {
      if (d.scrapped) continue
      counts[boardStatus(d)] += 1
      counts.open_orders += d.open_orders
    }
  }
  return counts
}
