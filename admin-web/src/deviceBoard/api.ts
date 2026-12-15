import type { FarmClient } from '../api/farm'
import { companyFunctionAccess, type FunctionAccess } from '../functionPermissions'
import { submit } from '../pondBoard/api'

export type DataStatus = 'NORMAL' | 'DELAYED' | 'OFFLINE' | 'NO_DATA' | 'NOT_INSTALLED'
export type LinkState = 'NOT_SET_UP' | 'ONLINE' | 'CONTACT_LOST' | 'OFFLINE'
export interface Device {
  kind: 'GATEWAY' | 'SENSOR'; kind_label: string; device_id: string; gateway_id: string; name: string
  unit_id: string | null; unit_name: string | null; station_id: string | null; installed: boolean
  last_data_at: string | null; data_status: DataStatus; data_status_label: string; needs_review: boolean
  open_orders: number; can_move: boolean; expected: unknown
  /** 没有探头、也从没有过读数的盒子：装到哪一步、平台最近收到它联系的时间；其他设备为空。旧后端不给时按没有。 */
  link_state?: LinkState | null; link_state_label?: string | null; last_contact_at?: string | null
  /** 归到哪个数据状态（状态卡、筛选）；旧后端不给时用 data_status，统一经 boardStatus 取。 */
  board_status?: DataStatus
  /** 探头当前接在盒子哪条总线、哪个 485 地址（与名称里的“地址N”同源）；盒子、或后端还没给时为空。换塘时预填。 */
  address?: number | null; bus_id?: string | null
  /** 换盒登记后还没导入的采集配置（盒子：涉及它的；探头：它当前安装所依据的那次换盒）。旧后端不给时按没有。 */
  config_pending?: boolean; pending_changes?: PendingChange[]
  /** 盒子：能不能拆回 / 报废（与换塘同一权限）；已拆回 / 已报废的状态；是否已报废（默认不列，打开“显示已报废”才有）。旧后端不给时按没有。 */
  can_retire?: boolean; retirement?: Retirement | null; scrapped?: boolean
}
export const boardStatus = (d: Device): DataStatus => d.board_status ?? d.data_status
export type Disposition = 'DETACHED' | 'SCRAPPED'
export interface Retirement { disposition: Disposition; label: string; occurred_at: string }
export interface PendingChange { change_id: string; plan: 'SOURCE' | 'TARGET'; gateway_id: string }
export interface DeviceBoard { items: Device[]; summary: Record<DataStatus | 'open_orders', number> & { scrapped?: number }; status_labels: Record<DataStatus, string> }
export interface WorkOrder {
  order_id: string; device_kind: 'GATEWAY' | 'SENSOR'; device_id: string; unit_id: string | null; title: string
  detail: string | null; status: 'OPEN' | 'IN_PROGRESS' | 'DONE'; status_label: string; resolution: string | null
  resolution_label: string | null; resolution_note: string | null; created_at: string; closed_at: string | null; version: number
}
export type Resolution = 'FIXED' | 'REPLACED' | 'RETIRED' | 'NO_FAULT'
export const resolutionLabels: Record<Resolution, string> = { FIXED: '修好了', REPLACED: '换了新设备', RETIRED: '报废', NO_FAULT: '检查没问题' }

export const deviceApi = {
  board: (c: FarmClient, org: string, includeScrapped = false) =>
    c.request<DeviceBoard>(c.organizationPath(org, '/device-board' + (includeScrapped ? '?include_scrapped=true' : ''))),
  orders: (c: FarmClient, org: string, status: 'ACTIVE' | 'DONE' = 'ACTIVE') =>
    c.request<{ items: WorkOrder[] }>(c.organizationPath(org, '/device-work-orders?status=' + status)),
  report: (c: FarmClient, org: string, device: Device, title: string, detail: string) =>
    submit<WorkOrder>(c, c.organizationPath(org, '/device-work-orders'), {
      device_kind: device.kind, device_id: device.device_id, title, ...(detail ? { detail } : {}),
    }),
  start: (c: FarmClient, org: string, order: WorkOrder) =>
    submit<WorkOrder>(c, c.organizationPath(org, `/device-work-orders/${order.order_id}/updates`), { expected_version: order.version, action: 'START' }),
  complete: (c: FarmClient, org: string, order: WorkOrder, resolution: Resolution, note: string) =>
    submit<WorkOrder>(c, c.organizationPath(org, `/device-work-orders/${order.order_id}/updates`), {
      expected_version: order.version, action: 'COMPLETE', resolution, ...(note ? { note } : {}),
    }),
  /** 盒子换塘（探头所在塘跟着盒子走）。body 可带固定的 client_command_id，结果不明时用原编号原内容重试。 */
  move: (c: FarmClient, org: string, gatewayId: string, body: { target_unit_id: string; occurred_at: string; expected: unknown; reason?: string; client_command_id?: string }) =>
    submit(c, c.organizationPath(org, `/collection/gateways/${gatewayId}/deployment-moves`), { reason: '设备中心换塘', ...body }),
  /** 盒子拆回（DETACHED）/ 报废（SCRAPPED）：盒子连同探头离开所在塘，历史保留；报废同时停用盒子（不能再上报）。 */
  retire: (c: FarmClient, org: string, gatewayId: string, disposition: Disposition, body: { occurred_at: string; reason: string; expected: unknown }) =>
    submit<{ change_id: string; closed_alerts: number; quarantined: boolean }>(c,
      c.organizationPath(org, `/collection/gateways/${gatewayId}/${disposition === 'SCRAPPED' ? 'scraps' : 'detachments'}`), body),
}

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i
/**
 * 设备显示名：后端给名称（探头没有名称时已退回“型号 · 地址N”或“探头 #短编号”）；
 * 万一仍是原始编号（UUID / 与设备编号相同 / 空），前端退回“探头 #短编号”，不显示原始 UUID。
 */
export function deviceName(device: Pick<Device, 'name' | 'device_id' | 'kind_label'>): string {
  const raw = (device.name ?? '').trim()
  if (raw && raw !== device.device_id && !UUID.test(raw)) return raw
  return `${device.kind_label} #${String(device.device_id ?? '').replace(/-/g, '').slice(0, 6)}`
}
/** 行标题：“探头 · 名称”；名称本身已以“盒子 / 探头”开头时不再重复。 */
export function deviceTitle(device: Pick<Device, 'name' | 'device_id' | 'kind_label'>): string {
  const name = deviceName(device)
  return name.startsWith(device.kind_label) ? name : `${device.kind_label} · ${name}`
}

// ———————————————————————————————— 探头换塘（转到目标塘里的盒子），复用 /collection 的 TRANSFER 与换盒配置
export type Expected = { kind: 'GATEWAY' | 'SENSOR'; id: string; version: number }
export interface TransferGateway { gateway_id: string; name: string; version: number; config_revision: number; buses: Array<{ bus_id: string }>; current_deployment?: { unit_id?: string | null } | null }
export interface TransferUnit { unit_id: string; station_id: string; station_name: string; name: string; code: string; /** 现在的换塘选项不带；以后带了优先用它 */ unit_type?: string | null }
export interface TransferOptions { kind: string; source_id: string; expected: Expected[]; source: { config_revision?: number; current_installation?: { gateway_id: string } | null }; gateways: TransferGateway[]; units: TransferUnit[] }
export interface TransferReceipt { change_id: string; review_status: string; configuration_plan: { already_configured: boolean; target_gateway_id: string } | null }
export interface PlanSide { gateway_id: string; expected_config_revision: number; plan_hash: string; requires_point_creation: boolean; already_configured?: boolean }
export interface ConfigurationPlan { change_id: string; source: PlanSide; target: PlanSide }

/** 把目标盒子的版本并进 expected（同一资源版本不同说明已被改动）。 */
export function withTarget(expected: Expected[], target: TransferGateway): Expected[] {
  const merged = expected.map(row => ({ ...row }))
  const old = merged.find(row => row.kind === 'GATEWAY' && row.id === target.gateway_id)
  if (old && old.version !== target.version) throw Object.assign(new Error('设备刚被改过，请关闭后重新打开再试。'), { reasonCode: 'VERSION_CONFLICT' })
  if (!old) merged.push({ kind: 'GATEWAY', id: target.gateway_id, version: target.version })
  return merged
}

export const transferApi = {
  options: (c: FarmClient, org: string, sensorId: string, occurredAt: string) =>
    c.request<TransferOptions>(c.organizationPath(org, '/collection/options?' + new URLSearchParams({ kind: 'TRANSFER', source_id: sensorId, occurred_at: occurredAt }))),
  transfer: (c: FarmClient, org: string, sensorId: string, body: Record<string, unknown>) =>
    submit<TransferReceipt>(c, c.organizationPath(org, `/collection/sensor-assets/${sensorId}/transfers`), body),
  plan: (c: FarmClient, org: string, changeId: string) =>
    c.request<ConfigurationPlan>(c.organizationPath(org, `/collection/changes/${changeId}/configuration-plan`)),
  importPlan: (c: FarmClient, org: string, plan: ConfigurationPlan, side: 'SOURCE' | 'TARGET', reason: string, commandId?: string) => {
    const item = side === 'SOURCE' ? plan.source : plan.target
    return submit(c, c.organizationPath(org, `/collection/changes/${plan.change_id}/configuration-plan/imports`), {
      ...(commandId ? { client_command_id: commandId } : {}),
      reason, side, expected_change_id: plan.change_id, expected_config_revision: item.expected_config_revision, plan_hash: item.plan_hash,
    })
  },
}

/** 换塘接口的错误码 → 现场能看懂的说明。 */
export const transferErrors: Record<string, string> = {
  COLLECTION_INSTALLATION_UNPROVEN: '这只探头现在接在哪个盒子还没有明确记录（例如刚装好、记录待核对），暂时不能换塘。请先核对安装记录，或联系管理员。',
  COLLECTION_DEPLOYMENT_UNPROVEN: '目标盒子还没有登记在这口塘，不能把探头换过去。请先给目标塘加盒子或核对盒子所在塘。',
  COLLECTION_BUS_UNPROVEN: '目标盒子上没有这条总线，请换一条总线。',
  COLLECTION_ADDRESS_CONFLICT: '目标盒子这条总线上的这个地址已经有探头了，请换一个地址（和探头上设的地址一致）。',
  VERSION_CONFLICT: '设备刚被别人改过，请关闭后重新打开再试。',
  COLLECTION_GATEWAY_SCRAPPED: '这个盒子已报废，不能再装到塘或拆回。',
  COLLECTION_GATEWAY_NOT_INSTALLED: '这个盒子在这个时间不在任何塘里，不需要拆回。',
  COLLECTION_GATEWAY_RETIRED: '这个盒子已拆回或报废，请先“装到塘”再加探头或换探头。',
  GATEWAY_ACTIVE_SENSORS_PRESENT: '这个盒子在旧版传感器登记里还有在用的传感器，请先在“网关”页停用后再报废。',
}

const codeOf = (reason: unknown) => (reason && typeof reason === 'object' && 'reasonCode' in reason ? String((reason as { reasonCode: unknown }).reasonCode) : '')
/**
 * 结果不明：服务端可能已经做了（网络断开、网关 5xx、2xx 但响应读不出、切换公司时请求被中止），
 * 只能用原操作编号、原内容重试；其余错误是明确被拒，可以重读资料换新编号再做。
 */
export function isUncertain(reason: unknown): boolean {
  if (reason && typeof reason === 'object' && 'name' in reason && (reason as { name: unknown }).name === 'AbortError') return true
  return /^(?:ADMIN_)?(?:NETWORK_UNAVAILABLE|RETRYABLE_UNAVAILABLE|HTTP_5\d\d|RESPONSE_INVALID)$/.test(codeOf(reason))
}

/**
 * 能不能导入换盒配置（“同步配置”），与后台导入接口实际核对的一致：
 * 两侧盒子都要 gateway:update（读计划、导入任一侧都先核两侧盒子），导入目标侧还要 sensor:update
 * 和目标塘的“新增探头”授权（sensor:create）。三项都有才算有权限；否则按“没有权限”处理（可以换塘，配置留待同步）。
 * 塘范围（两只盒子所在塘都可见）只能由后台核对，不满足时同步会被拒并显示原因。本地演练（没有路由权限表）放行。
 */
export const syncConfigPermissions = ['gateway:update', 'sensor:update', 'sensor:create'] as const
export function canSyncConfig(access: FunctionAccess | undefined, organizationId?: string): boolean {
  if (!access?.route_permissions) return true
  const granted = companyFunctionAccess(access, organizationId)?.effective_permissions ?? []
  return syncConfigPermissions.every(code => granted.includes(code))
}

/** 去重：同一次换盒的同一侧只算一次。 */
export function uniquePending(changes: ReadonlyArray<PendingChange>): PendingChange[] {
  const seen = new Set<string>()
  return changes.filter(c => { const key = c.change_id + ':' + c.plan; if (seen.has(key)) return false; seen.add(key); return true })
}

/**
 * 同步配置：按换盒登记逐份重读配置计划，把还没导入的那一侧导入（已导入的跳过）。
 * commandIds 按“编号:方向”给固定操作编号（重试时沿用）；不给时每次新编号。
 */
export async function syncPending(c: FarmClient, org: string, changes: ReadonlyArray<PendingChange>, reason = '设备中心同步配置', commandIds?: Map<string, string>) {
  const byChange = new Map<string, Set<PendingChange['plan']>>()
  for (const item of uniquePending(changes)) byChange.set(item.change_id, (byChange.get(item.change_id) ?? new Set()).add(item.plan))
  for (const [changeId, sides] of byChange) {
    const plan = await transferApi.plan(c, org, changeId)
    for (const side of ['SOURCE', 'TARGET'] as const) {
      if (!sides.has(side) || (side === 'SOURCE' ? plan.source : plan.target).already_configured) continue
      await transferApi.importPlan(c, org, plan, side, reason, commandIds?.get(`${changeId}:${side}`))
    }
  }
}
