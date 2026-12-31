// 设备页的类型、请求、地址栏和“能做什么”。状态、说明、该做什么都由后端算好，网页不自己判断。
// 写操作的 key 由 useCommand 给；结果不明重发时内容要和上次一样，所以时间（occurred_at）在调用前取好。
// 外壳也引用这里的地址栏函数，农事客户端只引用类型，不带进首屏。
import { useContext, useMemo, useSyncExternalStore } from 'react'
import { adminApi } from '../api'
import type { FarmClient } from '../api/farm'
import type { BoxModel } from '../boxModels'
import type { BoxNetwork, Link } from '../boxNetwork'
import type { CollectionConfig } from '../collectionConfig'
import type { DeviceProbe } from '../gatewaySerial'
import type { FunctionAccess } from '../functionPermissions'
import { companyFunctionAccess } from '../functionPermissions'
import type { OnboardingSession } from '../GatewayOnboardingWorkspace'
import { PermissionContext } from '../PermissionContext'

/* —— 状态 —— */
export type BoxState = 'SCRAPPED' | 'INSTALLING' | 'ACCESS_STOPPED' | 'NOT_INSTALLED' | 'OFFLINE' | 'DELAYED' | 'NO_PROBE' | 'NEEDS_REVIEW' | 'PROBE_NO_DATA' | 'NORMAL'
/** 盒子没装、报废了，探头跟着盒子说。 */
export type ProbeState = 'NORMAL' | 'NO_DATA' | 'DISABLED' | 'NOT_INSTALLED' | 'SCRAPPED'
/** 只说该做什么，不表示有权限；给不给按钮看 canDo。 */
export type NextAction = 'RESUME_INSTALL' | 'TROUBLESHOOT' | 'INSTALL' | 'DIAGNOSE' | 'ADD_PROBE' | 'REVIEW' | 'READ_NOW'
/** TROUBLESHOOT：只有平台人员有按钮。 */
export type NoticeAction = 'TROUBLESHOOT' | 'RESEND' | 'REMOVE_PROBE' | 'REPLACE_BOX' | 'RETIRE_BOX' | 'CONTINUE_REPLACEMENT'
export type Notice = {
  code: 'SETTINGS_PENDING' | 'SETTINGS_REJECTED' | 'SETTINGS_UNSAVED' | 'ORDER_FOLLOW_UP' | 'REPLACEMENT_OPEN' | 'CREDENTIAL_EXPIRY'
  text: string; action: NoticeAction | null
  device_id?: string; order_id?: string; replacement_id?: string
}
export const actionLabel: Record<NextAction, string> = {
  RESUME_INSTALL: '接着装', INSTALL: '装到塘或地块', DIAGNOSE: '查原因', ADD_PROBE: '加探头', REVIEW: '核对', READ_NOW: '当场读一次', TROUBLESHOOT: '去接入排查',
}
export const noticeActionLabel: Record<NoticeAction, string> = {
  TROUBLESHOOT: actionLabel.TROUBLESHOOT, RESEND: '再发一次', REMOVE_PROBE: '取下探头', REPLACE_BOX: '换一台新盒子', RETIRE_BOX: '拆回或报废', CONTINUE_REPLACEMENT: '接着做',
}

/** EXPIRING：剩不到 30 天。后两种没有到期时间。 */
export type CredentialState = 'OK' | 'EXPIRING' | 'EXPIRED' | 'REVOKED' | 'NONE'

/* —— 设备列表 —— */
export type Reading = { channel_id: string; metric_code: number; label: string; /** 标“参考值” */ reference: boolean; /** 质量差时为 null，显示“—” */ value: number | null; unit: string | null; observed_at: string | null }
export type UseKind = 'WATER' | 'SOIL' | 'WEATHER'
export type Disposition = 'DETACHED' | 'SCRAPPED'
/** 设备资料的版本，换地方、取下、换盒时原样带回。 */
export type Expected = { kind: 'GATEWAY' | 'SENSOR'; id: string; version: number }
export type InstallProgress = { session_id: string; step: string | null; mine: boolean; /** 按塘成员为 null */ actor_name: string | null; expires_at: string; restartable: boolean }
type RowCommon = {
  kind_label: string
  /** 盒子编号，或探头的实物编号。 */
  device_id: string
  gateway_id: string; name: string
  unit_id: string | null; unit_name: string | null; station_id: string | null; station_name: string | null
  place: 'UNIT' | 'STATION' | null
  installed: boolean; needs_review: boolean; open_orders: number
  can_move: boolean; can_retire: boolean; can_report: boolean
  /** 按塘成员为 null。 */
  expected: Expected[] | null
  retirement: { disposition: Disposition; label: string; occurred_at: string } | null; scrapped: boolean
  address: number | null; bus_id: string | null
  state_label: string; state_text: string | null; attention: boolean; notices: Notice[]
  /** 要先处理的那只探头（当场读一次、核对用）。 */
  next_device_id: string | null
  last_contact_at: string | null; last_data_at: string | null
  /** 按塘成员为 null。 */
  serial_no: string | null
  /** 列表里盒子最多两条，盒子页给全。 */
  readings: Reading[]
  // 小程序在用的旧字段，新页面不看
  data_status: 'NORMAL' | 'DELAYED' | 'OFFLINE' | 'NO_DATA' | 'NOT_INSTALLED'; data_status_label: string; board_status: RowCommon['data_status']
  link_state: 'NOT_SET_UP' | 'ONLINE' | 'CONTACT_LOST' | 'OFFLINE' | null; link_state_label: string | null
  config_pending: boolean; pending_changes: Array<{ change_id: string; plan: 'SOURCE' | 'TARGET'; gateway_id: string }>
}
export type BoxRow = RowCommon & { kind: 'GATEWAY'; state: BoxState; next_action: NextAction | null; onboarding: InstallProgress | null; interval_seconds: null; use_kind: null }
/** use_kind 为 null：型号不在平台名单里。 */
/** attached：还接在某台盒子上；false 是已经取下、只剩历史的，这时 gateway_id 不能当它的盒子。 */
export type ProbeRow = RowCommon & { kind: 'SENSOR'; attached: boolean; state: ProbeState; next_action: NextAction | null; onboarding: null; interval_seconds: number | null; use_kind: UseKind | null }
export type DeviceRow = BoxRow | ProbeRow
export type DeviceBoard = { items: DeviceRow[]; summary: Record<string, number>; status_labels: Record<string, string>; scope: 'COMPANY' | 'PONDS' }
export const isBox = (row: DeviceRow): row is BoxRow => row.kind === 'GATEWAY'

/* —— 盒子页 —— */
export type BoxInfo = BoxRow & { gateway_code: string; gateway_version: number; desired_revision: number | null; replacement_id: string | null }
export type ProbeDetail = ProbeRow & {
  /** 采集配置里的技术编号；device_id 是实物编号，取下、换盒用 device_id。 */
  asset_id: string
  bus_id: string; address: number; model: string; template_id: string; template_version: number
  /** 怎么改地址；型号已经收起、公司选不到了也给。为空的不能在这里改。 */
  address_profile: AddressProfile | null
  channels: Array<{ channel_id: string; metric_code: number; label: string; enabled: boolean }>
  calibrations: Array<{ channel_id: string; performed_at: string; due_at: string | null; outcome: string }>
}
/** 时间倒序，最多 100 条。 */
export type DeviceRecord = { at: string; kind: string; text: string; actor_name: string | null }
export type BoxDetail = {
  scope: 'COMPANY' | 'PONDS'
  box: BoxInfo
  /** 没装时为 null。 */
  unit: { unit_id: string; station_id: string; organization_id: string; code: string | null; name: string; status: 'ACTIVE' | 'INACTIVE'; unit_type: 'POND' | 'FIELD' | 'STATION' } | null
  station: { station_id: string; code: string; name: string; status: 'ACTIVE' | 'INACTIVE' | 'MAINTENANCE' }
  notices: Notice[]
  probes: ProbeDetail[]
  orders: WorkOrder[]
  records: DeviceRecord[]
  settings: { hardware: { code: string; display_name: string; network_mode: 'LTE' | 'WIFI' } | null; app: { active_version: string | null; status: string; desired_version: string | null } | null
    /** 盒子最新一条 hello 报的 WiFi 名称，UTF-8 小写 hex；没报过（2.4.0-ed2 以前）为 null。不含密码。 */
    wifi_ssid_hex: string | null
    /** 联网方式；后端还没准备好时为 null 或没有。support 不是 READY 的照原来的 WiFi 一行显示。 */
    network?: BoxNetwork | null }
  /** 按塘成员为 null。 */
  technical: { serial_no: string | null; gateway_code: string; auth_status: string; credential_state: CredentialState; credential_expires_at: string | null; buses: CollectionConfig['buses']; desired_revision: number | null; reported_revision: number | null } | null
}

/* —— 维修单 —— */
export type Resolution = 'FIXED' | 'REPLACED' | 'RETIRED' | 'NO_FAULT'
export const resolutionLabels: Record<Resolution, string> = { FIXED: '修好了', NO_FAULT: '检查没问题', REPLACED: '换了新的', RETIRED: '报废' }
export type WorkOrder = {
  order_id: string; device_kind: 'GATEWAY' | 'SENSOR'; device_id: string; device_name: string; device_state: BoxState | ProbeState | null
  unit_id: string | null; place?: 'UNIT' | 'STATION' | null; title: string; detail: string | null; photo_ids: string[]
  status: 'OPEN' | 'IN_PROGRESS' | 'DONE'; status_label: string
  resolution: Resolution | null; resolution_label: string | null
  created_at: string; closed_at: string | null
  /** 能处理维修单的人才有。 */
  version?: number
  resolution_note?: string | null
}

/* —— 联网方式 —— */
/** 用不到 WiFi 时名称和密码都是 null。密码只有加密后的，没有明文。 */
export type NetworkBody = { primary: Link; backup: boolean; lte_apn: string; wifi_ssid: string | null; wifi_password_sealed: string | null; keep_wifi_password: boolean; via: 'REMOTE' | 'USB' }

type OrderPage = { items: WorkOrder[]; total: number; scope: 'COMPANY' | 'PONDS' }

/* —— 取下、换盒、换新盒子 —— */
/** pending_reason：登记好了，这台盒子的设置还没存上的原因。 */
export type BoxChange = { change_id: string | null; boxes: Array<{ gateway_id: string; saved: boolean; pending_reason: string | null }> }
export type ReplacementStep = 'CLEAR_OLD_PROBES' | 'PLACE' | 'BASE_SETTINGS' | 'MOVE_PROBES' | 'SAVE_NEW' | 'SAVE_OLD' | 'RENAME' | 'RETIRE_OLD'
export type Replacement = {
  replacement_id: string; state: 'OPEN' | 'DONE' | 'CANCELLED'; old_gateway_id: string; new_gateway_id: string
  steps: Array<{ code: ReplacementStep; label: string; done: boolean }>; blocked: { code: string; text: string } | null
  /** 换完了：新盒子还没收到新设置。没换完：盒子被人动过，接不下去的原因。 */
  pending_reason: string | null
  can_cancel?: boolean
  /** 探头名称：已经在新盒子上的、还在旧盒子上的。 */
  probes?: { new: string[]; old: string[] }
  /** 新盒子现在装在哪；没装或看不到时为空。 */
  new_place?: string | null
  /** 后端还没带这一项时，接着做的人看不到旧盒子怎么处理。 */
  old_disposition?: Disposition
}
export type MoveBody = ({ target_unit_id: string } | { target_station_id: string }) & { occurred_at: string; reason: string; expected: Expected[] }
export type RetireBody = { occurred_at: string; reason: string; expected: Expected[] }
export type RemovalBody = { reason: string; expected: Expected[]; reason_code: 'BROKEN' | 'UNUSED' }
/** 不给哪一路和地址：保持原来的地址，后端挑没占用的一路。 */
export type RelocationBody = { reason: string; expected: Expected[]; target_gateway_id: string; target_bus_id?: string; target_modbus_address?: number }
export type ReplacementBody = { old_gateway_id: string; new_gateway_id: string; old_disposition: Disposition; order_id?: string }

/* —— 装盒子 —— */
export type InstallBundle = BoxModel & { bundle_id: string; version: string; /** 同型号最新的一条 */ latest: boolean }
/** 拆回来的盒子：unfinished 表示上次没装完就拆回了，要先装回原来那口塘（unit_id）才能接着装。 */
export type DetachedBox = { gateway_id: string; name: string; unfinished?: boolean; unit_id?: string; unit_name?: string }
/** 插上来的盒子登记过没有。REGISTERED：别家的或没权限看的，别的什么都不给。 */
export type BoxLookup =
  | { state: 'NEW' | 'SCRAPPED' | 'REGISTERED' }
  | { state: 'IN_PROGRESS_MINE'; session_id: string; unit_id: string; unit_name: string }
  | { state: 'IN_PROGRESS_OTHER'; actor_name: string | null; expires_at: string }
  | { state: 'RESTARTABLE'; session_id: string; name: string; unit_id: string; unit_name: string }
  | { state: 'INSTALLED'; gateway_id: string; name: string; place: string }
  | ({ state: 'DETACHED_SAME_BASE' } & DetachedBox)
  | { state: 'DETACHED_OTHER_BASE'; name: string; station_name: string }

const isUuid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
/** 查登记时说明盒子是谁：有旧身份却读不出会话编号也要说明，否则后台会答“新的”。 */
export const lookupQuery = (model: BoxModel, found: DeviceProbe) => {
  const session = [found.identity_session, found.marker].find(isUuid)
  return { uid: found.uid, model: model.hardware, ...(session ? { session_id: session } : {}), ...(found.existing_identity ? { existing_identity: true } : {}) }
}

/* —— 探头型号、平台运维 —— */
export type AddressProfile = 'LD758C_ID_0064_V1' | 'LD764C_ID_0064_V2' | 'SOIL5_ID_07D0_V1' | 'HK_TH_ID_000A_V1'
/** 型号名单比原来多给的几项；address_profile 为空的不能在这里改地址。 */
export type ModelExtras = { display_name: string; use_kind: UseKind | null; factory_address: number | null; address_profile: AddressProfile | null; platform: boolean }
type ModelSettings = { display_name: string; use_kind: UseKind; factory_address: number | null; address_profile: AddressProfile | null }
export type PlatformModel = ModelSettings & {
  template_id: string; version: number; manufacturer: string; model_name: string; hardware_revision: string | null
  /** 型号全文，和公司发布的那份相同。 */
  template: Record<string, unknown>
  status: 'LISTED' | 'HIDDEN'; version_lock: number; source_organization: { id: string; name: string }; in_use: number
  published_at: string; updated_at: string
}
export type NewPlatformModel = ModelSettings & { organization_id: string; template_id: string; version: number; /** 这一版发布时没填厂家的才带 */ manufacturer?: string }
export type PlatformModelChanges = Partial<ModelSettings & { status: PlatformModel['status'] }>
export type ModelRequest = {
  request_id: string; organization: { id: string; name: string }; requested_by_name: string
  /** 厂家、说明没填时是空字符串。 */
  manufacturer: string; model_name: string; note: string
  status: 'OPEN' | 'DONE' | 'REJECTED'; template_id: string | null; template_version: number | null
  created_at: string; handled_at: string | null
}
/** 处理完必须带对应的型号，拒绝时不带。 */
export type ModelRequestSettlement = { status: 'DONE'; template_id: string; template_version: number } | { status: 'REJECTED' }
/** version 为 null：没报过版本。 */
export type VersionGateway = { gateway_id: string; organization_id: string; organization_name: string; name: string; version: string | null }
/** hardware 为 null：不知道型号的盒子。unknown 里带 version 的：这个型号没有安装包，没得比。 */
export type GatewayVersions = { hardware: string | null; display_name: string | null; latest_version: string | null; up_to_date: number; behind: VersionGateway[]; unknown: VersionGateway[] }
export type PlatformAction = 'RESTART_INSTALL' | 'EXTEND' | 'QUARANTINE' | 'RELEASE' | 'REVOKE' | 'APPROVE' | 'CANCEL_REQUEST' | 'RETIRE_LEGACY'
export type PlatformRequest = {
  kind: 'CREDENTIAL' | 'RELEASE'; request_id: string; action: 'ENROLL' | 'ROTATE' | 'REVOKE' | 'RELEASE'; status: string
  /** 批准、取消这条申请时带它，不用盒子那一行的。 */
  version: number
  reason: string | null; actor_name: string | null; created_at: string; maintenance_required: boolean; can_approve: boolean; can_cancel: boolean
}
export type PlatformGateway = {
  gateway_id: string; organization_id: string; organization_name: string; station_name: string | null; unit_id: string | null
  name: string; serial_no: string | null; gateway_code: string; version: number
  auth_status: 'PENDING' | 'ACTIVE' | 'QUARANTINED' | 'REVOKED'; retirement: Disposition | null; problem: 'INSTALLING' | 'OFFLINE' | null
  last_contact_at: string | null; last_data_at: string | null
  stages: { written: boolean; online: boolean; data: boolean }; /** 第一个没做到的 */ stopped_at: 'WRITTEN' | 'ONLINE' | 'DATA' | null
  onboarding: (InstallProgress & { phase: string }) | null
  requests: PlatformRequest[]
  /** 还在用的旧登记。 */
  legacy_sensors: Array<{ sensor_id: string; sensor_code: string; metric_code: number; metric_name: string | null; modbus_address: number | null }>
  credential_state: CredentialState; credential_expires_at: string | null
  actions: PlatformAction[]
}
export type PlatformActionBody = { action: PlatformAction; version: number; reason: string; request_id?: string }
export type PlatformActionResult = { action: PlatformAction; request_id: string | null; session_id: string | null; /** 做完后的整行 */ gateway: PlatformGateway }

/* —— 请求 —— */
const id = encodeURIComponent
// 回应不完整时不知道有没有存上：当作结果不明
async function checked<T>(request: Promise<T>, complete: (value: T) => boolean): Promise<T> {
  const value = await request
  if (!value || !complete(value)) throw { reasonCode: 'ADMIN_RESPONSE_INVALID' }
  return value
}
const read = <T,>(client: FarmClient, org: string, path: string) => client.request<T>(client.organizationPath(org, path))
const send = <T,>(client: FarmClient, org: string, path: string, key: string, body: object = {}) =>
  client.request<T>(client.organizationPath(org, path), 'POST', { client_command_id: key, ...body })
const change = (request: Promise<BoxChange>) => checked(request, value => Array.isArray(value.boxes))
const network = (request: Promise<BoxNetwork>) => checked(request, value => typeof value.support === 'string')
const replacement = (request: Promise<Replacement>) => checked(request, value => typeof value.replacement_id === 'string' && Array.isArray(value.steps))
const platformModel = (request: Promise<PlatformModel>) => checked(request, value => typeof value.template_id === 'string' && typeof value.version_lock === 'number')
const withUnit = (path: string, unitId: string | null) => unitId ? path + (path.includes('?') ? '&' : '?') + 'unit_id=' + id(unitId) : path
const modelPath = (templateId: string, version: number) => `/device-platform/sensor-models/${id(templateId)}/${version}`

export const devicesApi = {
  /** scrapped：连已报废的一起给（搜索用）。 */
  board: (client: FarmClient, org: string, scrapped = false) => read<DeviceBoard>(client, org, '/device-board' + (scrapped ? '?include_scrapped=true' : '')),
  box: (client: FarmClient, org: string, gatewayId: string) => read<BoxDetail>(client, org, '/device-board/' + id(gatewayId)),

  /** 没处理完的有几张：只要总数，不取内容。 */
  openOrders: async (client: FarmClient, org: string) => (await read<OrderPage>(client, org, '/device-work-orders?status=ACTIVE&limit=1&offset=0')).total,
  /** 全部维修单：没处理完的在前，处理过的按关单时间倒序。接口一次最多 200 张，读到总数为止。 */
  orders: async (client: FarmClient, org: string) => {
    const found = new Map<string, WorkOrder>()
    for (let offset = 0; ;) {
      const page = await read<OrderPage>(client, org, '/device-work-orders?limit=200&offset=' + offset)
      page.items.forEach(order => found.set(order.order_id, order))
      offset += page.items.length
      if (!page.items.length || offset >= (page.total ?? 0)) return [...found.values()]
    }
  },
  report: (client: FarmClient, org: string, body: { device_kind: 'GATEWAY' | 'SENSOR'; device_id: string; title: string; detail?: string }, key: string) =>
    send<WorkOrder>(client, org, '/device-work-orders', key, body),
  completeOrder: (client: FarmClient, org: string, order: { order_id: string; version: number }, resolution: Resolution, key: string) =>
    send<WorkOrder>(client, org, `/device-work-orders/${id(order.order_id)}/updates`, key, { expected_version: order.version, action: 'COMPLETE', resolution }),

  /** 换地方，也用来把没装的盒子装上；探头跟着走。 */
  moveBox: (client: FarmClient, org: string, gatewayId: string, body: MoveBody, key: string) =>
    send<{ change_id: string }>(client, org, `/collection/gateways/${id(gatewayId)}/deployment-moves`, key, body),
  retireBox: (client: FarmClient, org: string, gatewayId: string, disposition: Disposition, body: RetireBody, key: string) =>
    send<{ change_id: string; closed_alerts: number; quarantined: boolean }>(client, org, `/collection/gateways/${id(gatewayId)}/${disposition === 'SCRAPPED' ? 'scraps' : 'detachments'}`, key, body),
  /** probeId 是实物编号（device_id）。 */
  removeProbe: (client: FarmClient, org: string, probeId: string, body: RemovalBody, key: string) =>
    change(send(client, org, `/collection/sensor-assets/${id(probeId)}/removals`, key, body)),
  moveProbe: (client: FarmClient, org: string, probeId: string, body: RelocationBody, key: string) =>
    change(send(client, org, `/collection/sensor-assets/${id(probeId)}/relocations`, key, body)),
  resendSettings: (client: FarmClient, org: string, gatewayId: string, key: string) =>
    change(send(client, org, `/collection/gateways/${id(gatewayId)}/configuration-syncs`, key)),

  saveNetwork: (client: FarmClient, org: string, gatewayId: string, body: NetworkBody, key: string) =>
    network(client.request(client.organizationPath(org, `/collection/gateways/${id(gatewayId)}/network-settings`), 'PUT', { client_command_id: key, ...body })),
  /** 没换成时用同一份设置再试一次。 */
  retryNetwork: (client: FarmClient, org: string, gatewayId: string, key: string) =>
    network(send(client, org, `/collection/gateways/${id(gatewayId)}/network-settings/retries`, key)),

  replaceBox: (client: FarmClient, org: string, body: ReplacementBody, key: string) => replacement(send(client, org, '/device-replacements', key, body)),
  replacement: (client: FarmClient, org: string, replacementId: string) => read<Replacement>(client, org, '/device-replacements/' + id(replacementId)),
  continueReplacement: (client: FarmClient, org: string, replacementId: string, key: string) =>
    replacement(send(client, org, `/device-replacements/${id(replacementId)}/continue`, key)),
  cancelReplacement: (client: FarmClient, org: string, replacementId: string, key: string) =>
    replacement(send(client, org, `/device-replacements/${id(replacementId)}/cancel`, key)),

  /** 装着的必须带 unitId，没装的给 null。只认版本号：结果不明再发可能回 VERSION_CONFLICT，要重读，名称已经是新的就算成功。 */
  renameBox: (gatewayId: string, unitId: string | null, name: string, version: number, key: string) =>
    adminApi.mutate<unknown>(withUnit(`/gateways/${id(gatewayId)}/name`, unitId), 'PATCH', { display_name: name, version }, { version, idempotencyKey: key }),
  installBundles: () => adminApi.read<InstallBundle[]>('/gateway-install-bundles'),
  /** session_id：盒子上写着的接入会话；有旧身份但读不出是哪条会话时，只带 existing_identity。每人 10 分钟 30 次，超过回 429。 */
  /** 直接装在这个基地上时用的编号，代替塘的编号走后面的接入接口；重复要是同一个。 */
  stationPlace: (stationId: string) =>
    checked(adminApi.mutate<{ unit_id: string }>('/gateway-onboardings/station-place', 'POST', { station_id: stationId }), value => typeof value.unit_id === 'string'),
  lookupBox: (unitId: string, body: { uid: string; model: string; session_id?: string; existing_identity?: boolean }, key: string) =>
    adminApi.mutate<BoxLookup>(withUnit('/gateway-onboardings/lookup', unitId), 'POST', body, { idempotencyKey: key }),
  /** 只能在原来那口塘重新开始；返回新的安装记录。 */
  restartInstall: (sessionId: string, unitId: string, body: { display_name: string; install_position?: string }, key: string) =>
    adminApi.mutate<OnboardingSession>(withUnit(`/gateway-onboardings/${id(sessionId)}/restart?initial=true`, unitId), 'POST', body, { idempotencyKey: key }),

  /** 这家公司提过的登记。 */
  companyModelRequests: (org: string) => adminApi.read<{ items: ModelRequest[] }>('/sensor-model-requests?organization_id=' + id(org)),
  /** 同一型号还有没处理的登记时，返回原来那一条。 */
  requestModel: (body: { organization_id: string; manufacturer?: string; model_name: string; note?: string }, key: string) =>
    adminApi.mutate<ModelRequest>('/sensor-model-requests', 'POST', body, { idempotencyKey: key }),

  // 平台运维：跨公司，只给平台人员
  platformModels: () => adminApi.read<{ items: PlatformModel[] }>('/device-platform/sensor-models'),
  addPlatformModel: (body: NewPlatformModel, key: string) => platformModel(adminApi.mutate('/device-platform/sensor-models', 'POST', body, { idempotencyKey: key })),
  patchPlatformModel: (model: Pick<PlatformModel, 'template_id' | 'version' | 'version_lock'>, changes: PlatformModelChanges, key: string) =>
    platformModel(adminApi.mutate(modelPath(model.template_id, model.version), 'PATCH', { ...changes, version_lock: model.version_lock }, { version: model.version_lock, idempotencyKey: key })),
  modelRequests: (status?: ModelRequest['status']) => adminApi.read<{ items: ModelRequest[] }>('/device-platform/sensor-model-requests' + (status ? '?status=' + status : '')),
  settleModelRequest: (requestId: string, body: ModelRequestSettlement, key: string) =>
    checked(adminApi.mutate<ModelRequest>('/device-platform/sensor-model-requests/' + id(requestId), 'PATCH', body, { idempotencyKey: key }), value => typeof value.request_id === 'string'),
  gatewayVersions: () => adminApi.read<GatewayVersions[]>('/device-platform/gateway-versions'),
  /** problem：true 只看没装完的和离线的，false 看全部；不给时后端没搜就按 true、搜了就按 false。 */
  platformGateways: ({ q, problem, cursor, limit, signal }: { q?: string; problem?: boolean; cursor?: string; limit?: number; signal?: AbortSignal } = {}) => {
    const query = new URLSearchParams({ ...(q ? { q } : {}), ...(problem === undefined ? {} : { problem: String(problem) }), ...(limit ? { limit: String(limit) } : {}), ...(cursor ? { cursor } : {}) })
    return adminApi.read<{ items: PlatformGateway[]; next_cursor: string | null }>('/device-platform/gateways' + (query.size ? '?' + query : ''), ...(signal ? [signal] : []))
  },
  platformAction: (gatewayId: string, body: PlatformActionBody, key: string) =>
    checked(adminApi.mutate<PlatformActionResult>(`/device-platform/gateways/${id(gatewayId)}/actions`, 'POST', body, { version: body.version, idempotencyKey: key }), value => Array.isArray(value.gateway?.actions)),
}

/* —— 能做什么（设计稿第 11 节）：只决定显不显示按钮，后端另外判断 —— */
/** functions：后台权限（全部公司）；farm：这家公司成员资料里的农事权限。 */
export type DeviceAccess = { functions: FunctionAccess | undefined; farm: ReadonlySet<string> }
export function useDeviceAccess(farm: ReadonlySet<string>): DeviceAccess {
  const functions = useContext(PermissionContext)
  return useMemo(() => ({ functions, farm }), [functions, farm])
}
export type DeviceAction = NextAction | NoticeAction
  | 'ADD_BOX' | 'CHANGE_WIFI' | 'CHANGE_NETWORK' | 'MOVE_BOX' | 'FINISH_ORDER' | 'REPORT' | 'REPLACE_PROGRAM' | 'MOVE_PROBE' | 'CHANGE_ADDRESS' | 'CALIBRATE'
  | 'CONFIGURE' | 'RENAME' | 'UPGRADE' | 'REGISTER' | 'CORRECT' | 'VOID' | 'REVIEW_CHANGE' | 'CONTROL_PAUSE' | 'CONTROL_RECONFIRM'
const REPLACE = { backend: ['gateway:create'], farm: ['collection.transfer', 'collection.deploy'] }
const NEEDS: Record<Exclude<DeviceAction, 'TROUBLESHOOT' | 'DIAGNOSE' | 'REVIEW'>, { backend?: string[]; farm?: string[] }> = {
  ADD_BOX: { backend: ['gateway:create'] }, CHANGE_WIFI: { backend: ['gateway:create'] }, CHANGE_NETWORK: { backend: ['gateway:create'], farm: ['collection.deploy'] }, RESUME_INSTALL: { backend: ['gateway:create'] },
  ADD_PROBE: { backend: ['sensor:create'] }, READ_NOW: { backend: ['sensor:create'] }, CHANGE_ADDRESS: { backend: ['sensor:create'] },
  INSTALL: { farm: ['collection.deploy'] }, MOVE_BOX: { farm: ['collection.deploy'] }, RETIRE_BOX: { farm: ['collection.deploy'] }, FINISH_ORDER: { farm: ['collection.deploy'] },
  MOVE_PROBE: { farm: ['collection.transfer'] }, REMOVE_PROBE: { farm: ['collection.transfer'] }, RESEND: { farm: ['collection.transfer'] },
  REPLACE_BOX: REPLACE, CONTINUE_REPLACEMENT: REPLACE,
  CONFIGURE: { backend: ['gateway:update'] }, RENAME: { backend: ['gateway:update'] }, UPGRADE: { backend: ['gateway:update'] }, REPLACE_PROGRAM: { backend: ['gateway:create', 'gateway:update'] },
  CALIBRATE: { backend: ['sensor:calibrate'] }, REPORT: { farm: ['repairs.report'] },
  REGISTER: { farm: ['collection.register'] }, CORRECT: { farm: ['collection.correct'] }, VOID: { farm: ['collection.void'] }, REVIEW_CHANGE: { farm: ['collection.review'] },
  CONTROL_PAUSE: { farm: ['collection.control_pause'] }, CONTROL_RECONFIRM: { farm: ['collection.control_reconfirm'] },
}
/** 是不是平台人员：这个码只有平台超管有，公司负责人也拿不到。 */
export const isPlatformStaff = (access: DeviceAccess) => access.functions?.surface_mode === 'BACKEND_AND_SCREEN' && access.functions.effective_permissions.includes('admin_job:create')
export function canDo(access: DeviceAccess, org: string, action: DeviceAction): boolean {
  const { functions, farm } = access
  if (functions?.surface_mode === 'INSURER_SCREEN') return false
  if (action === 'DIAGNOSE') return true
  if (action === 'TROUBLESHOOT') return isPlatformStaff(access)
  if (action === 'REVIEW') return (['REGISTER', 'CORRECT', 'VOID', 'REVIEW_CHANGE'] as const).some(item => canDo(access, org, item))
  const needs = NEEDS[action]
  // 平台人员不一定登记在这家公司名下，直接看他自己的权限；别人只看这家公司的
  const mine = isPlatformStaff(access) ? functions : companyFunctionAccess(functions, org)
  // 本机演练没有后台权限表，放行
  const backend = !functions?.route_permissions || mine?.surface_mode === 'BACKEND_AND_SCREEN' && ['surface.backend.access', ...needs.backend ?? []].every(code => mine.effective_permissions.includes(code))
  return (!needs.backend || backend) && (needs.farm ?? []).every(code => farm.has(code))
}

/* —— 地址栏：device_id 是打开的盒子，没有就是列表 —— */
const DEVICE_EVENT = 'huahai-device-changed'
const subscribeDevice = (listener: () => void) => {
  window.addEventListener(DEVICE_EVENT, listener)
  window.addEventListener('popstate', listener)
  return () => { window.removeEventListener(DEVICE_EVENT, listener); window.removeEventListener('popstate', listener) }
}
/** 别的页面带来的参数，换页时去掉，免得落到错的塘或盒子上。 */
const PAGE_KEYS = ['base_id', 'station_id', 'unit_id', 'place', 'gateway_id', 'device_id', 'replace', 'order_id', 'old_disposition', 'device_station', 'device_pond', 'install', 'act', 'template', 'check', 'sensor_bus', 'sensor_address', 'device_view', 'q']
function visit(workspace: string, params: Record<string, string | undefined>, replace: boolean) {
  const query = new URLSearchParams(window.location.search), from = query.get('workspace'), samePage = from === workspace
  // 维修单和盒子页之间来回，记着是从维修单来的
  const view = [from, workspace].every(page => page === 'devices' || page === 'device') ? query.get('device_view') : null
  for (const key of PAGE_KEYS) query.delete(key)
  query.set('workspace', workspace)
  if (view) query.set('device_view', view)
  for (const [key, value] of Object.entries(params)) if (value) query.set(key, value)
  const target = '/?' + query + window.location.hash
  if (target !== window.location.pathname + window.location.search + window.location.hash) window.history[replace ? 'replaceState' : 'pushState'](null, '', target)
  // 外壳按 popstate 换页；同一页里换盒子不惊动它，否则整页会重新读
  window.dispatchEvent(samePage ? new Event(DEVICE_EVENT) : new PopStateEvent('popstate'))
}
/** 打开一台盒子；null 回到设备列表。replace：不留下历史记录。act：打开后接着做这件事，状态已经变了就只打开。 */
export const openDevice = (deviceId: string | null, replace = false, act?: NextAction) => visit(deviceId ? 'device' : 'devices', { device_id: deviceId ?? undefined, act }, replace)
/** 去加盒子、加探头、加气象站。replace 参数是要被换掉的旧盒子，old_disposition 是换完后旧盒子拆回还是报废，order_id 是换新时要一起做完的维修单。template：换探头时先选好旧的型号（型号编号@版本）；加气象站时是 WEATHER，只先列气象类。place 为 STATION：直接装在基地上。 */
export const openInstall = (page: 'add-box' | 'add-probe' | 'add-weather', params: { station_id?: string; unit_id?: string; place?: 'STATION'; device_id?: string; replace?: string; old_disposition?: Disposition; order_id?: string; template?: string } = {}) => visit(page, params, false)
/** 去接入排查（平台人员），直接查出这台。 */
export const openAccessCheck = (box: { gateway_id: string; serial_no?: string | null }) => visit('access-check', { q: box.serial_no || box.gateway_id }, false)
/** 换探头：去加新的，先选好旧探头的型号。 */
export const openNewProbe = (gatewayId: string, old?: Pick<ProbeDetail, 'template_id' | 'template_version'>) =>
  openInstall('add-probe', { device_id: gatewayId, template: old?.template_id ? `${old.template_id}@${old.template_version}` : undefined })
export const useOpenDeviceId = () => useSyncExternalStore(subscribeDevice, () => new URLSearchParams(window.location.search).get('device_id') ?? '')
