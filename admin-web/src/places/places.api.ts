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
/** whole_company：这个人管整个公司；只管部分基地的人不能新建基地。 */
export type BaseListing = { items: Base[]; whole_company: boolean }
export type UnitBox = { gateway_id: string; name: string | null; label: string; attention: boolean }
export type Unit = {
  unit_id: string; group_id: string; unit_type: 'POND' | 'FIELD'; name: string; code: string | null
  /** 数值按字符串返回，如 "30.00"。 */
  area_value: string | null; area_unit: string | null
  status: 'ACTIVE' | 'INACTIVE'; version: number
  /** 养的是什么；没有看养殖记录的权限时也是 null。 */
  raising: string | null; crop_code: string | null; crop_name: string | null
  soil_texture: string | null; field_capacity_pct: string | null
  /** 还没有地块资料时为 0。 */
  profile_version: number
  /** 是不是在养；没有看养殖记录的权限时为 null。 */
  cycle_open: boolean | null
  /** 没有看设备权限时为 null，没有盒子时为空数组。 */
  boxes: UnitBox[] | null
  /** 有没有摄像头视角对着这块地；塘恒为 false。 */
  has_cameras: boolean
}
export type BaseGroup = { group_id: string; name: string; status: 'ACTIVE' | 'INACTIVE'; version: number; can_add: boolean }
export type BaseDetail = Base & {
  latitude: number | null; longitude: number | null; remote_monitoring: RemoteMonitoring | null
  /** 这个人的范围是否包含整个基地。 */
  whole_station: boolean
  groups: BaseGroup[]; units: Unit[]; weather_sources: number
  /** 登记过的相机数，含已拆除的；看不到地块的人为 0，平台还没有摄像头功能时为 null。 */
  cameras: number | null
}
/** 建基地返回的资料；启用没成功时 status 是 INACTIVE。 */
export type SavedBase = { station_id: string; station_code: string; organization_id: string; name: string; status: Base['status']; version: number }

/** 停用恢复、改塘和地块时系统写的原因。 */
export const EDIT_REASON = '在基地页修改'
type Body = Record<string, unknown>

const stationPath = (code: string) => '/stations/' + encodeURIComponent(code)
// 回应不完整时不知道有没有存上：当作结果不明
const incomplete = () => ({ reasonCode: 'ADMIN_RESPONSE_INVALID' })
async function saved(request: Promise<SavedBase>): Promise<SavedBase> {
  const result = await request
  if (!result || typeof result.station_id !== 'string' || !result.station_id) throw incomplete()
  return result
}
/** 农事接口的提交：编号放在请求体里，结果不明时用同一个编号重发不会重复。 */
async function command<T extends { version: number }>(client: FarmClient, org: string, path: string, method: string, key: string, body: Body, pickVersioned: (result: never) => T | undefined = result => result): Promise<T> {
  const result = pickVersioned(await client.request(client.organizationPath(org, path), method, { client_command_id: key, ...body }) as never)
  if (!result || !Number.isSafeInteger(result.version)) throw incomplete()
  return result
}
const unitPath = (unitId: string) => '/units/' + encodeURIComponent(unitId)

export const placesApi = {
  bases: (client: FarmClient, org: string) => client.request<BaseListing>(client.organizationPath(org, '/bases')),
  base: (client: FarmClient, org: string, stationId: string) => client.request<BaseDetail>(client.organizationPath(org, '/bases/' + encodeURIComponent(stationId))),
  // 服务端的原话到不了这里，按原因码换成建基地专用的说法
  createBase: (payload: Record<string, unknown>, key: string) => saved(adminApi.mutate<SavedBase>('/stations', 'POST', payload, { idempotencyKey: key })).catch(reason => {
    throw reasonOf(reason) === 'SCOPE_FORBIDDEN' ? Object.assign(new Error('你只管部分基地，不能新建基地。'), { reasonCode: 'SCOPE_FORBIDDEN', status: 403 }) : reason
  }),
  patchBase: (code: string, version: number, payload: Record<string, unknown>, key: string) =>
    saved(adminApi.mutate<SavedBase>(stationPath(code), 'PATCH', { ...payload, version }, { version, idempotencyKey: key })),
  setBaseStatus: (code: string, version: number, target: 'ACTIVE' | 'INACTIVE', key: string) =>
    saved(adminApi.mutate<SavedBase>(stationPath(code) + '/transition', 'POST', { target_status: target, version }, { version, idempotencyKey: key })),
  crops: (client: FarmClient, org: string) => client.request<{ items: Array<{ code: string; name: string }> }>(client.organizationPath(org, '/crops')),
  createUnit: (client: FarmClient, org: string, body: Body, key: string) => command<{ version: number }>(client, org, '/units', 'POST', key, body),
  patchUnit: (client: FarmClient, org: string, unitId: string, version: number, changes: Body, key: string) =>
    command<{ version: number }>(client, org, unitPath(unitId), 'PATCH', key, { expected_version: version, ...changes, reason: EDIT_REASON }),
  /** 作物和土壤资料另有自己的版本号，不动塘和地块的版本。 */
  saveField: (client: FarmClient, org: string, unitId: string, profileVersion: number, profile: Body, key: string) =>
    command<{ version: number }>(client, org, unitPath(unitId) + '/field-profile', 'PUT', key, { expected_version: profileVersion, ...profile }),
  moveUnit: (client: FarmClient, org: string, unitId: string, version: number, groupId: string, key: string) =>
    command<{ version: number }>(client, org, unitPath(unitId) + '/group-moves', 'POST', key, { expected_version: version, group_id: groupId, reason: EDIT_REASON }, (result: { unit?: { version: number } }) => result?.unit),
  createGroup: (client: FarmClient, org: string, stationId: string, name: string, key: string) =>
    command<{ version: number }>(client, org, '/groups', 'POST', key, { station_id: stationId, name }),
  renameGroup: (client: FarmClient, org: string, groupId: string, version: number, name: string, key: string) =>
    command<{ version: number }>(client, org, '/groups/' + encodeURIComponent(groupId), 'PATCH', key, { expected_version: version, name }),
}

const near = (a: unknown, b: unknown) => a === b || typeof a === 'number' && typeof b === 'number' && Math.abs(a - b) < 1e-6
/** 范围、是否自动获取、归属都一样；服务端另记的修订号和时间不比。 */
export const sameMonitoring = (a?: RemoteMonitoring | null, b?: RemoteMonitoring | null) => !a || !b ? !a && !b
  : a.enabled === b.enabled && a.ownership_status === b.ownership_status && a.bbox_wgs84.every((value, index) => near(value, b.bbox_wgs84[index]))
/** 要改的内容是不是已经存在基地上了。 */
export const alreadySaved = (base: BaseDetail, changes: Body) => Object.entries(changes).every(([key, value]) =>
  key === 'remote_monitoring' ? sameMonitoring(base.remote_monitoring, value as RemoteMonitoring) : near(base[key as keyof BaseDetail] ?? null, value))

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
export const reasonOf = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const statusOf = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number(error.status) || 0 : 0
/** 没有这个对象，或者这个人看不到（服务端一律按没有回答）；地址栏的编号写错了也算。 */
export const notFound = (error: unknown) => [404, 422].includes(statusOf(error))
const signedOut = (error: unknown) => statusOf(error) === 401 || /^AUTH_/.test(reasonOf(error))
/** 不知道服务端存上没有：断网、5xx、并发冲突、上一次还在处理。只有服务端明确拒绝的才不算。 */
export function uncertainResult(error: unknown): boolean {
  const code = reasonOf(error), status = statusOf(error)
  if (/NETWORK|HTTP_5|RESPONSE_INVALID|^(SERIALIZATION_CONFLICT|DATABASE_OPERATION_REJECTED|IDEMPOTENCY_REQUEST_IN_PROGRESS)$/.test(code) || status >= 500) return true
  return !(status >= 400 || signedOut(error) || /FORBIDDEN|NOT_FOUND|INACTIVE|CONFLICT|EXISTS|VALIDATION|INVALID|REQUIRED|REUSED|PRESENT|HTTP_4/.test(code))
}

const MESSAGES: Record<string, string> = {
  STATION_ACTIVE_GATEWAYS_PRESENT: '这个基地名下还有盒子，暂时不能停用。',
  STATION_ACTIVE_SENSORS_PRESENT: '这个基地还有在用的探头登记，暂时不能停用。',
  STATION_ACTIVE_ORGANIZATION_REQUIRED: '公司还没启用，请先启用公司。',
}
/** 数据库拒绝：第一次也可能是连接断在存上之后；同一个编号再发还是拒绝，就是没存上。 */
const DATABASE_REJECTED = 'DATABASE_OPERATION_REJECTED'
const NOT_SAVED = '没有保存成功，请稍后再试。'
const explain = (error: unknown) => MESSAGES[reasonOf(error)] ?? uiError(error, '没有保存成功，请核对后重试。').replace(/\s*·\s*trace_id=\S+$/, '')
const CHANGED_BY_OTHERS = '别人刚改过，请核对后再保存。'
/** 停用、恢复、启用没有要保存的内容，碰到版本冲突用这句。 */
export const TRY_AGAIN = '别人刚改过，请再试一次。'
export const NOT_REREAD = '别人刚改过，最新内容没有读出来，请再点一次。'

type Send<T> = (key: string) => Promise<T>
/** 版本冲突时重读：已经是想要的样子就返回结果（当作成功），不是就换成新版本、返回 undefined。 */
type OnConflict<T> = () => Promise<T | undefined>
/** rejected：上一次发出去，数据库拒绝了。 */
type Attempt = { key: string; send: Send<unknown>; onConflict?: OnConflict<unknown>; rejected?: boolean }
/**
 * 一次提交：结果不明时留住同一个编号和同一份内容，下次 run 原样重发；明确失败才换新编号。
 * 一张表单要发几个请求时，用 run(send, onConflict) 一个一个发；结果不明时 run 只重发上次那个。
 */
export function useCommand<T>(send?: Send<T>, onConflict?: OnConflict<T>, conflictText = CHANGED_BY_OTHERS) {
  const [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [error, setError] = useState('')
  const latest = useRef({ send, onConflict, conflictText }), held = useRef<Attempt | null>(null)
  const locked = useRef(false), alive = useRef(true)
  latest.current = { send, onConflict, conflictText }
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
  const run = useCallback(async <R = T>(once?: Send<R>, conflict?: OnConflict<R>): Promise<R | undefined> => {
    if (locked.current) return undefined
    const next = once ? { send: once, onConflict: conflict } : latest.current
    const attempt: Attempt = held.current ?? { key: crypto.randomUUID(), send: next.send!, onConflict: next.onConflict }
    locked.current = true
    setBusy(true); setError('')
    try {
      const result = await attempt.send(attempt.key)
      held.current = null
      if (!alive.current) return undefined
      setUncertain(false)
      return result as R
    } catch (reason) {
      if (reasonOf(reason) === 'VERSION_CONFLICT' && attempt.onConflict) {
        held.current = null
        let settled: unknown, message = latest.current.conflictText
        try { settled = await attempt.onConflict() } catch { message = NOT_REREAD }
        if (!alive.current) return undefined
        setUncertain(false)
        if (settled === undefined) setError(message)
        return settled as R | undefined
      }
      const rejected = reasonOf(reason) === DATABASE_REJECTED, refused = rejected && attempt.rejected === true
      attempt.rejected = rejected
      // 上次结果不明、这次只是没登录或太频繁：仍不知道上次存上没有，编号继续留着
      const unknown = !refused && uncertainResult(reason) || held.current !== null && (signedOut(reason) || statusOf(reason) === 429)
      held.current = unknown ? attempt : null
      if (alive.current) {
        setUncertain(unknown)
        setError(unknown ? '还不确定有没有保存成功，请再点一次。' : refused ? NOT_SAVED : explain(reason))
      }
      return undefined
    } finally {
      locked.current = false
      if (alive.current) setBusy(false)
    }
  }, [])
  return { run, busy, uncertain, error }
}
