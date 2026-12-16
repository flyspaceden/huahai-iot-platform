// 基地页的数据与提交：读走农事接口（按公司），建和改基地走管理接口。
// 外壳也引用这里的地址栏函数，所以农事客户端只引用类型，不带进首屏。
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { adminApi } from '../api'
import type { FarmClient } from '../api/farm'
import type { RemoteMonitoring } from '../remoteMonitoring'
import { uiError } from '../uiError'

export type Base = {
  station_id: string; station_code: string; name: string
  /** MAINTENANCE 是旧状态，页面按已停用显示。 */
  status: 'ACTIVE' | 'INACTIVE' | 'MAINTENANCE'
  version: number
  province: string | null; city: string | null; district: string | null; address_detail: string | null
  pond_count: number; field_count: number
  /** 没有看设备权限时为 null。 */
  boxes: { total: number; attention: number } | null
}
export type UnitBox = { gateway_id: string; name: string | null; label: string; attention: boolean }
export type Unit = {
  unit_id: string; group_id: string; unit_type: 'POND' | 'FIELD'; name: string; code: string | null
  /** 数值按字符串返回，如 "30.00"。 */
  area_value: string | null; area_unit: string | null
  status: 'ACTIVE' | 'INACTIVE'; version: number
  raising: string | null; crop_code: string | null; crop_name: string | null
  soil_texture: string | null; field_capacity_pct: string | null
  /** 还没有地块资料时为 0。 */
  profile_version: number
  cycle_open: boolean
  /** 没有看设备权限时为 null，没有盒子时为空数组。 */
  boxes: UnitBox[] | null
}
export type BaseGroup = { group_id: string; name: string; status: 'ACTIVE' | 'INACTIVE'; version: number; can_add: boolean }
export type BaseDetail = Base & {
  latitude: number | null; longitude: number | null; remote_monitoring: RemoteMonitoring | null
  /** 这个人的范围是否包含整个基地。 */
  whole_station: boolean
  groups: BaseGroup[]; units: Unit[]; weather_sources: number
}
/** 建基地返回的资料；启用没成功时 status 是 INACTIVE。 */
export type SavedBase = { station_id: string; station_code: string; organization_id: string; name: string; status: Base['status']; version: number }

const stationPath = (code: string) => '/stations/' + encodeURIComponent(code)
async function saved(request: Promise<SavedBase>): Promise<SavedBase> {
  const result = await request
  // 回应不完整时不知道有没有存上：当作结果不明
  if (!result || typeof result.station_id !== 'string' || !result.station_id) throw { reasonCode: 'ADMIN_RESPONSE_INVALID' }
  return result
}

export const placesApi = {
  bases: (client: FarmClient, org: string) => client.request<{ items: Base[] }>(client.organizationPath(org, '/bases')),
  base: (client: FarmClient, org: string, stationId: string) => client.request<BaseDetail>(client.organizationPath(org, '/bases/' + encodeURIComponent(stationId))),
  createBase: (payload: Record<string, unknown>, key: string) => saved(adminApi.mutate<SavedBase>('/stations', 'POST', payload, { idempotencyKey: key })),
  patchBase: (code: string, version: number, payload: Record<string, unknown>, key: string) =>
    saved(adminApi.mutate<SavedBase>(stationPath(code), 'PATCH', { ...payload, version }, { version, idempotencyKey: key })),
  setBaseStatus: (code: string, version: number, target: 'ACTIVE' | 'INACTIVE', key: string) =>
    saved(adminApi.mutate<SavedBase>(stationPath(code) + '/transition', 'POST', { target_status: target, version }, { version, idempotencyKey: key })),
}

export const baseAddress = (base: Pick<Base, 'province' | 'city' | 'district' | 'address_detail'>) =>
  [base.province, base.city === base.province ? '' : base.city, base.district, base.address_detail].filter(Boolean).join('')

/* —— 地址栏：base_id 是打开的基地，没有就是列表 —— */
const PLACE_EVENT = 'huahai-place-changed'
const subscribePlace = (listener: () => void) => {
  window.addEventListener(PLACE_EVENT, listener)
  window.addEventListener('popstate', listener)
  return () => { window.removeEventListener(PLACE_EVENT, listener); window.removeEventListener('popstate', listener) }
}
/** 打开一个基地；null 回到列表。replace：不留下历史记录。 */
export function openBase(stationId: string | null, replace = false): void {
  const query = new URLSearchParams(window.location.search)
  // station_id 是别的页面带来的，用过就去掉，否则回不到列表
  for (const key of ['base_id', 'station_id', 'unit_id']) query.delete(key)
  if (stationId) query.set('base_id', stationId)
  const target = window.location.pathname + '?' + query + window.location.hash
  if (target !== window.location.pathname + window.location.search + window.location.hash)
    window.history[replace ? 'replaceState' : 'pushState'](null, '', target)
  window.dispatchEvent(new Event(PLACE_EVENT))
}
export const useOpenBaseId = () => useSyncExternalStore(subscribePlace, () => new URLSearchParams(window.location.search).get('base_id') ?? '')

/* —— 提交 —— */
const reasonOf = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const statusOf = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number(error.status) || 0 : 0
const signedOut = (error: unknown) => statusOf(error) === 401 || /^AUTH_/.test(reasonOf(error))
/** 不知道服务端存上没有：断网、5xx、并发冲突、上一次还在处理。只有服务端明确拒绝的才不算。 */
export function uncertainResult(error: unknown): boolean {
  const code = reasonOf(error), status = statusOf(error)
  if (/NETWORK|HTTP_5|RESPONSE_INVALID|^(SERIALIZATION_CONFLICT|DATABASE_OPERATION_REJECTED|IDEMPOTENCY_REQUEST_IN_PROGRESS)$/.test(code) || status >= 500) return true
  return !(status >= 400 || signedOut(error) || /FORBIDDEN|NOT_FOUND|INACTIVE|CONFLICT|EXISTS|VALIDATION|INVALID|REQUIRED|REUSED|PRESENT|HTTP_4/.test(code))
}

/** 一次提交：结果不明时留住同一个编号和同一份内容，下次 run 原样重发；明确失败才换新编号。 */
export function useCommand<T>(send: (key: string) => Promise<T>) {
  const [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [error, setError] = useState('')
  const latest = useRef(send), held = useRef<{ key: string; send: (key: string) => Promise<T> } | null>(null)
  const locked = useRef(false), alive = useRef(true)
  latest.current = send
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  // 编号只在内存里：提交中或结果不明时刷新会丢掉它，再建一次就重复了，所以先提醒
  const unsettled = busy || uncertain
  useEffect(() => {
    if (!unsettled) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsettled])
  /** 成功返回结果；失败、页面已离开（换公司、关掉）返回 undefined。 */
  const run = useCallback(async (): Promise<T | undefined> => {
    if (locked.current) return undefined
    const attempt = held.current ?? { key: crypto.randomUUID(), send: latest.current }
    locked.current = true
    setBusy(true); setError('')
    try {
      const result = await attempt.send(attempt.key)
      held.current = null
      if (!alive.current) return undefined
      setUncertain(false)
      return result
    } catch (reason) {
      // 上次结果不明、这次只是没登录或太频繁：仍不知道上次存上没有，编号继续留着
      const unknown = uncertainResult(reason) || held.current !== null && (signedOut(reason) || statusOf(reason) === 429)
      held.current = unknown ? attempt : null
      if (alive.current) {
        setUncertain(unknown)
        setError(unknown ? '还不确定有没有保存成功，请再点一次。' : uiError(reason, '没有保存成功，请核对后重试。'))
      }
      return undefined
    } finally {
      locked.current = false
      if (alive.current) setBusy(false)
    }
  }, [])
  return { run, busy, uncertain, error }
}
