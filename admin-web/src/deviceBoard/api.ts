import type { FarmClient } from '../api/farm'
import { companyFunctionAccess, type FunctionAccess } from '../functionPermissions'
import { submit } from '../pondBoard/api'

export type DataStatus = 'NORMAL' | 'DELAYED' | 'OFFLINE' | 'NO_DATA' | 'NOT_INSTALLED'
export interface Device {
  kind: 'GATEWAY' | 'SENSOR'; kind_label: string; device_id: string; gateway_id: string; name: string
  unit_id: string | null; unit_name: string | null; station_id: string | null; installed: boolean
  last_data_at: string | null; data_status: DataStatus; data_status_label: string; needs_review: boolean
  open_orders: number; can_move: boolean; expected: unknown
  /** 探头当前接在盒子哪一路、哪个地址（与名称里的“地址N”同源）；盒子、或后端还没给时为空。换塘时预填。 */
  address?: number | null; bus_id?: string | null
  /** 换盒登记后还没导入的采集配置（盒子：涉及它的；探头：它当前安装所依据的那次换盒）。旧后端不给时按没有。 */
  config_pending?: boolean; pending_changes?: PendingChange[]
}
export interface PendingChange { change_id: string; plan: 'SOURCE' | 'TARGET'; gateway_id: string }
export interface DeviceBoard { items: Device[]; summary: Record<DataStatus | 'open_orders', number>; status_labels: Record<DataStatus, string> }

export const deviceApi = {
  board: (c: FarmClient, org: string) => c.request<DeviceBoard>(c.organizationPath(org, '/device-board')),
  /** 盒子换地方（探头跟着盒子走）。body 可带固定的 client_command_id，结果不明时用原编号原内容重试。 */
  move: (c: FarmClient, org: string, gatewayId: string, body: { target_unit_id: string; occurred_at: string; expected: unknown; reason?: string; client_command_id?: string }) =>
    submit(c, c.organizationPath(org, `/collection/gateways/${gatewayId}/deployment-moves`), { reason: '换地方', ...body }),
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
export interface TransferOptions { kind: string; source_id: string; expected: Expected[]; source: { config_revision?: number; current_installation?: { gateway_id: string } | null }; gateways: TransferGateway[]; units: TransferUnit[]; base_target?: { station_id: string; station_name: string } | null }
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
  COLLECTION_INSTALLATION_UNPROVEN: '这只探头现在接在哪个盒子还没有明确记录（例如刚装好、记录待核对），暂时不能换塘或地块。请先核对安装记录，或联系管理员。',
  COLLECTION_DEPLOYMENT_UNPROVEN: '目标盒子还没有登记在这个塘或地块，不能把探头换过去。请先给它加盒子，或核对盒子装在哪里。',
  COLLECTION_BUS_UNPROVEN: '那台盒子还没有收到过设置，请稍后再试。',
  COLLECTION_ADDRESS_CONFLICT: '那台盒子上已经有这个地址的探头，请先改探头地址。',
  VERSION_CONFLICT: '设备刚被别人改过，请关闭后重新打开再试。',
  COLLECTION_GATEWAY_SCRAPPED: '这个盒子已报废，不能再装到塘或地块，也不能拆回。',
  COLLECTION_GATEWAY_NOT_INSTALLED: '这个盒子在这个时间不在任何塘或地块里，不需要拆回。',
  COLLECTION_GATEWAY_RETIRED: '这个盒子已拆回或报废，请先“装到塘或地块”再加探头或换探头。',
  GATEWAY_ACTIVE_SENSORS_PRESENT: '这台盒子还有旧版探头登记，请联系平台处理。',
}

/**
 * 能不能导入换盒配置，与后台导入接口实际核对的一致：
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
 * 按换盒登记逐份重读配置计划，把还没导入的那一侧导入（已导入的跳过）。
 * commandIds 按“编号:方向”给固定操作编号（重试时沿用）；不给时每次新编号。
 */
export async function syncPending(c: FarmClient, org: string, changes: ReadonlyArray<PendingChange>, reason = '换地方', commandIds?: Map<string, string>) {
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
