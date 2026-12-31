// 设备页测试用的假资料：十种状态各一台盒子、一台两路盒子、一份完整的盒子页资料。名称和编号都是编的。
import type { BoxNetwork } from '../boxNetwork'
import type { BoxDetail, BoxInfo, BoxRow, BoxState, DeviceAccess, DeviceBoard, DeviceRow, NextAction, ProbeDetail, ProbeRow, Reading, WorkOrder } from '../devices/devices.api'

const uuid = (group: number, n: number) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, '0')}`
export const ids = {
  org: uuid(2, 1), otherOrg: uuid(2, 2), station: uuid(1, 1), otherStation: uuid(1, 2), unit: uuid(3, 1), otherUnit: uuid(3, 2),
  box: uuid(4, 1), otherBox: uuid(4, 2), twoBusBox: uuid(4, 20), probe: uuid(5, 1), otherProbe: uuid(5, 2), order: uuid(6, 1), session: uuid(7, 1),
}
const AT = '2026-12-16T02:00:00Z'

export const reading = (over: Partial<Reading> = {}): Reading => ({ channel_id: uuid(8, 1), metric_code: 1, label: '水温', reference: false, value: 24.6, unit: '℃', observed_at: AT, ...over })
const readings = [reading(), reading({ channel_id: uuid(8, 2), metric_code: 2, label: '溶解氧', value: 6.8, unit: 'mg/L' })]

const common = {
  unit_id: ids.unit, unit_name: '1 号塘', station_id: ids.station, station_name: '示例基地', place: 'UNIT', installed: true, needs_review: false, open_orders: 0,
  can_move: true, can_retire: true, can_report: true, retirement: null, scrapped: false, address: null, bus_id: null,
  state_text: null, attention: false, notices: [], next_action: null, next_device_id: null, last_contact_at: AT, last_data_at: AT, serial_no: null, readings: [],
  data_status: 'NORMAL', data_status_label: '正常', board_status: 'NORMAL', link_state: null, link_state_label: null, config_pending: false, pending_changes: [],
} satisfies Partial<DeviceRow>

/** 每种状态：编号、文字、那句话、该做什么。 */
const STATES: Record<BoxState, [number, string, string | null, NextAction | null]> = {
  NORMAL: [1, '正常', null, null],
  OFFLINE: [2, '离线', '2 天没有联系，先看电源和网络', 'DIAGNOSE'],
  DELAYED: [3, '数据晚了', '45 分钟没有联系', 'DIAGNOSE'],
  PROBE_NO_DATA: [4, '探头没数据', '水质探头没有读数', 'READ_NOW'],
  NO_PROBE: [5, '待加探头', '盒子已上线，还没有探头', 'ADD_PROBE'],
  NEEDS_REVIEW: [6, '记录待核对', '安装记录对不上', 'REVIEW'],
  INSTALLING: [7, '安装中', '上次做到“连上网络”', 'RESUME_INSTALL'],
  ACCESS_STOPPED: [8, '接入已停', '平台停了这台盒子的接入，数据进不来', 'TROUBLESHOOT'],
  NOT_INSTALLED: [9, '没装', null, 'INSTALL'],
  SCRAPPED: [10, '已报废', null, null],
}
export function boxRow(state: BoxState = 'NORMAL', over: Partial<BoxRow> = {}): BoxRow {
  const [n, state_label, state_text, next_action] = STATES[state], id = uuid(4, n)
  const away = state === 'NOT_INSTALLED' || state === 'SCRAPPED'
  const silent = away || state === 'OFFLINE' || state === 'INSTALLING' || state === 'ACCESS_STOPPED'
  return {
    ...common, kind: 'GATEWAY', kind_label: '盒子', device_id: id, gateway_id: id, name: state_label + '的盒子', serial_no: 'SN-TEST-' + n,
    expected: [{ kind: 'GATEWAY', id, version: 3 }], state, state_label, state_text, next_action,
    next_device_id: next_action === 'READ_NOW' || next_action === 'REVIEW' ? ids.probe : null,
    attention: next_action !== null && !away, needs_review: state === 'NEEDS_REVIEW', readings: state === 'NORMAL' ? readings : [],
    ...(silent ? { last_contact_at: state === 'INSTALLING' ? null : '2026-12-14T02:00:00Z', last_data_at: null } : {}),
    ...(away ? { unit_id: null, unit_name: null, place: null, installed: false, can_move: state !== 'SCRAPPED', can_retire: state !== 'SCRAPPED' } : {}),
    ...(state === 'SCRAPPED' ? { scrapped: true, retirement: { disposition: 'SCRAPPED', label: '已报废', occurred_at: '2026-12-01T02:00:00Z' } } : {}),
    onboarding: state === 'INSTALLING' ? { session_id: ids.session, step: '连上网络', mine: true, actor_name: '安装员', expires_at: '2026-12-17T02:00:00Z', restartable: false } : null,
    interval_seconds: null, use_kind: null, ...over,
  }
}
export const boxStates = Object.keys(STATES) as BoxState[]
/** 十种状态各一台。 */
export const allBoxes = () => boxStates.map(state => boxRow(state))

export function probeRow(over: Partial<ProbeRow> = {}): ProbeRow {
  return {
    ...common, kind: 'SENSOR', attached: true, kind_label: '探头', device_id: ids.probe, gateway_id: ids.box, name: '水质探头', can_move: false, can_retire: false,
    expected: [{ kind: 'SENSOR', id: ids.probe, version: 2 }, { kind: 'GATEWAY', id: ids.box, version: 3 }], bus_id: 'rs485-1', address: 1,
    state: 'NORMAL', state_label: '正常', readings, onboarding: null, interval_seconds: 60, use_kind: 'WATER', ...over,
  }
}
export function probeDetail(over: Partial<ProbeDetail> = {}): ProbeDetail {
  return {
    ...probeRow(), bus_id: 'rs485-1', address: 1, asset_id: 'probe-water-1', model: '测试水质探头 A', template_id: 'test-water-a', template_version: 1, address_profile: null,
    channels: readings.map(item => ({ channel_id: item.channel_id, metric_code: item.metric_code, label: item.label, enabled: true })),
    calibrations: [{ channel_id: readings[1].channel_id, performed_at: '2026-11-20T02:00:00Z', due_at: '2027-02-20T02:00:00Z', outcome: 'PASS' }], ...over,
  }
}
/** 默认列表不带已报废的；搜索时才带。 */
export const deviceBoard = (items: DeviceRow[] = [...allBoxes().filter(row => !row.scrapped), probeRow()]): DeviceBoard => ({ items, summary: {}, status_labels: {}, scope: 'COMPANY' })

export const workOrder = (over: Partial<WorkOrder> = {}): WorkOrder => ({
  order_id: ids.order, device_kind: 'GATEWAY', device_id: ids.box, device_name: '正常的盒子', device_state: 'NORMAL', unit_id: ids.unit, title: '指示灯不亮', detail: null, photo_ids: [],
  status: 'OPEN', status_label: '待处理', resolution: null, resolution_label: null, created_at: '2026-12-15T02:00:00Z', closed_at: null, version: 1, ...over,
})

const bus = (bus_id: string, baudrate: number) => ({ bus_id, baudrate, data_bits: 8, parity: 'N', stop_bits: 1 })
export const boxInfo = (state: BoxState = 'NORMAL', over: Partial<BoxInfo> = {}): BoxInfo =>
  ({ ...boxRow(state), gateway_code: 'GW-TEST-1', gateway_version: 3, desired_revision: 4, replacement_id: null, ...over })
/** 一台一路的盒子，装在 1 号塘，一只水质探头。 */
export function boxDetail(over: Partial<BoxDetail> = {}): BoxDetail {
  return {
    scope: 'COMPANY', box: boxInfo(),
    unit: { unit_id: ids.unit, station_id: ids.station, organization_id: ids.org, code: '1', name: '1 号塘', status: 'ACTIVE', unit_type: 'POND' },
    station: { station_id: ids.station, code: 'S-TEST-1', name: '示例基地', status: 'ACTIVE' },
    notices: [], probes: [probeDetail()], orders: [workOrder()],
    records: [
      { at: '2026-12-15T02:00:00Z', kind: 'REPORTED', text: '报修：指示灯不亮', actor_name: '养殖员' },
      { at: '2026-12-02T02:00:00Z', kind: 'PROBE_ADDED', text: '加上水质探头', actor_name: '安装员' },
      { at: '2026-12-01T02:00:00Z', kind: 'INSTALLED', text: '装到 1 号塘', actor_name: '安装员' },
    ],
    settings: { hardware: { code: 'ED1-V2', display_name: 'ED1 V2', network_mode: 'LTE' }, app: { active_version: '2.1.0', status: 'HEALTHY', desired_version: null }, wifi_ssid_hex: null },
    technical: { serial_no: 'SN-TEST-1', gateway_code: 'GW-TEST-1', auth_status: 'ACTIVE', credential_state: 'OK', credential_expires_at: '2027-12-01T02:00:00Z', buses: [bus('rs485-1', 9600)], desired_revision: 4, reported_revision: 4 },
    ...over,
  }
}
/** 一台两路的盒子，两路各一只探头，地址相同、通信参数不同。 */
export function twoBusDetail(over: Partial<BoxDetail> = {}): BoxDetail {
  const id = ids.twoBusBox, one = boxDetail()
  return {
    ...one, box: boxInfo('NORMAL', { device_id: id, gateway_id: id, name: '两路的盒子', gateway_code: 'GW-TEST-20', serial_no: 'SN-TEST-20', expected: [{ kind: 'GATEWAY', id, version: 3 }] }),
    probes: [
      probeDetail({ gateway_id: id }),
      probeDetail({ gateway_id: id, device_id: ids.otherProbe, asset_id: 'probe-soil-1', name: '土壤探头', bus_id: 'rs485-2', use_kind: 'SOIL', model: '测试土壤探头 B', template_id: 'test-soil-b', expected: [{ kind: 'SENSOR', id: ids.otherProbe, version: 1 }, { kind: 'GATEWAY', id, version: 3 }] }),
    ],
    orders: [],
    settings: { hardware: { code: 'ED2-V1', display_name: 'ED2 V1', network_mode: 'WIFI' }, app: { active_version: '2.2.0-ed2', status: 'HEALTHY', desired_version: null }, wifi_ssid_hex: null },
    technical: { ...one.technical!, serial_no: 'SN-TEST-20', gateway_code: 'GW-TEST-20', buses: [bus('rs485-1', 4800), bus('rs485-2', 9600)] },
    ...over,
  }
}

/** 盒子报上来的联网情况：主用 4G，备用 WiFi“示例果园”，已换好。 */
export const boxNetwork = (over: Partial<BoxNetwork> = {}): BoxNetwork => ({
  support: 'READY', seal_key: null,
  desired: { version: 4, primary: 'LTE', backup: true, lte_apn: '', wifi_ssid_hex: 'e7a4bae4be8be69e9ce59bad', via: 'REMOTE', status: 'APPLIED', reason_code: null, can_retry: false, updated_at: AT, updated_by_name: '示例管理员' },
  reported: { at: AT, link: 'LTE', role: 'PRIMARY', active_version: 4, signal: 23, wifi_ssid_hex: 'e7a4bae4be8be69e9ce59bad', backup_ok: true, backup_reason: null, last_switch: null, blocked: null }, ...over,
})
/** 能远程改联网方式的盒子。 */
export function networkDetail(over: Partial<BoxNetwork> = {}): BoxDetail {
  const one = twoBusDetail()
  return { ...one, settings: { ...one.settings, network: boxNetwork(over) } }
}

/** 能做什么：后台权限和农事权限分开给，都只算在 ids.org 这家公司。 */
export function deviceAccess(backend: string[], farm: string[], platform = false): DeviceAccess {
  const codes = ['surface.backend.access', ...backend, ...(platform ? ['admin_job:create'] : [])]
  return {
    functions: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: codes, route_permissions: [], organization_permissions: [{ organization_id: ids.org, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: codes, version: 1, is_company_permission_owner: false }] },
    farm: new Set(farm),
  }
}
export const FARM_DEVICE_CODES = ['repairs.report', 'collection.read', 'collection.deploy', 'collection.transfer', 'collection.register', 'collection.correct', 'collection.void', 'collection.review']
/** 默认设备员。 */
export const equipmentAccess = () => deviceAccess(['gateway:create', 'sensor:create', 'sensor:update'], FARM_DEVICE_CODES)
/** 公司负责人。 */
export const ownerAccess = () => deviceAccess(['gateway:create', 'gateway:update', 'sensor:create', 'sensor:update', 'sensor:calibrate'], [...FARM_DEVICE_CODES, 'collection.control_pause', 'collection.control_reconfirm'])
/** 只能看。 */
export const viewerAccess = () => deviceAccess([], ['collection.read'])
