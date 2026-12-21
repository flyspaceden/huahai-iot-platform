// 基地页的数据与提交：读走农事接口（按公司），建和改基地走管理接口。
// 外壳也引用这里的地址栏函数，所以农事客户端只引用类型，不带进首屏。
import { useSyncExternalStore } from 'react'
import { adminApi } from '../api'
import type { FarmClient } from '../api/farm'
import type { BoxRow, ProbeRow } from '../devices/devices.api'
import type { RemoteMonitoring } from '../remoteMonitoring'
import { reasonOf } from '../useCommand'

export { NOT_REREAD, notFound, reasonOf, TRY_AGAIN, uncertainResult, useCommand } from '../useCommand'

export type Base = {
  station_id: string; station_code: string; name: string
  /** MAINTENANCE 是旧状态，页面按已停用显示。 */
  status: 'ACTIVE' | 'INACTIVE' | 'MAINTENANCE'
  version: number
  province: string | null; city: string | null; district: string | null; address_detail: string | null
  pond_count: number; field_count: number
  /** 没有看设备权限时为 null。 */
  boxes: { total: number; attention: number } | null
  /** 这个人的范围是否包含整个基地。 */
  whole_station: boolean
}
/** whole_company：这个人管整个公司；只管部分基地的人不能新建基地。 */
export type BaseListing = { items: Base[]; whole_company: boolean }
/** label 就是 state_label。 */
export type UnitBox = Pick<BoxRow, 'gateway_id' | 'state' | 'state_text' | 'next_action' | 'next_device_id' | 'attention' | 'notices' | 'onboarding'> & { name: string | null; label: string }
/** 还接在盒子上的气象探头。 */
export type WeatherStation = Pick<ProbeRow, 'device_id' | 'name' | 'gateway_id' | 'unit_id' | 'unit_name' | 'state' | 'state_label' | 'attention' | 'readings'> & { gateway_name: string | null }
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
  groups: BaseGroup[]; units: Unit[]; weather_sources: number
  /** 没有看设备权限时为 null。 */
  weather_stations: WeatherStation[] | null
  /** 直接装在基地上的盒子；没有看设备权限时为 null。 */
  station_boxes: UnitBox[] | null
  /** 气象来源满 30 个，有气象站没算进来；没有看气象的权限时为 false。 */
  weather_full: boolean
  /** 登记过的相机数，含已拆除的；看不到地块的人为 0，平台还没有摄像头功能时为 null。 */
  cameras: number | null
}
/** 一次化验的内容；数值是去掉尾零的字符串，没化验的项是 null。 */
export type SoilFacts = { sampled_on: string; n_value: string | null; p_value: string | null; k_value: string | null; institution: string | null; status: 'ACTIVE' | 'INACTIVE' }
export type SoilEntry = SoilFacts & {
  entry_id: string; unit_id: string; version: number
  created_at: string; created_by_name: string | null; updated_at: string; updated_by_name: string | null
  /** 新的在前；第 1 版的 before 是 null。 */
  history: Array<{ version: number; at: string; actor_name: string | null; before: SoilFacts | null; after: SoilFacts }>
}
export type SoilEntries = { items: SoilEntry[]; can_edit: boolean }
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
const soilPath = (unitId: string) => unitPath(unitId) + '/soil-nutrient-entries'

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
  soilEntries: (client: FarmClient, org: string, unitId: string) => client.request<SoilEntries>(client.organizationPath(org, soilPath(unitId))),
  createSoilEntry: (client: FarmClient, org: string, unitId: string, content: Omit<SoilFacts, 'status'>, key: string) =>
    command<SoilEntry>(client, org, soilPath(unitId), 'POST', key, content),
  /** 整条给全；停用、恢复也走这里。 */
  updateSoilEntry: (client: FarmClient, org: string, unitId: string, entryId: string, version: number, facts: SoilFacts, key: string) =>
    command<SoilEntry>(client, org, soilPath(unitId) + '/' + encodeURIComponent(entryId), 'PATCH', key, { expected_version: version, ...facts }),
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
