import type { FarmClient } from '../api/farm'
import { submit } from '../pondBoard/api'

export type DataStatus = 'NORMAL' | 'DELAYED' | 'OFFLINE' | 'NO_DATA' | 'NOT_INSTALLED'
export interface Device {
  kind: 'GATEWAY' | 'SENSOR'; kind_label: string; device_id: string; gateway_id: string; name: string
  unit_id: string | null; unit_name: string | null; station_id: string | null; installed: boolean
  last_data_at: string | null; data_status: DataStatus; data_status_label: string; needs_review: boolean
  open_orders: number; can_move: boolean; expected: unknown
}
export interface DeviceBoard { items: Device[]; summary: Record<DataStatus | 'open_orders', number>; status_labels: Record<DataStatus, string> }
export interface WorkOrder {
  order_id: string; device_kind: 'GATEWAY' | 'SENSOR'; device_id: string; unit_id: string | null; title: string
  detail: string | null; status: 'OPEN' | 'IN_PROGRESS' | 'DONE'; status_label: string; resolution: string | null
  resolution_label: string | null; resolution_note: string | null; created_at: string; closed_at: string | null; version: number
}
export type Resolution = 'FIXED' | 'REPLACED' | 'RETIRED' | 'NO_FAULT'
export const resolutionLabels: Record<Resolution, string> = { FIXED: '修好了', REPLACED: '换了新设备', RETIRED: '报废', NO_FAULT: '检查没问题' }

export const deviceApi = {
  board: (c: FarmClient, org: string) => c.request<DeviceBoard>(c.organizationPath(org, '/device-board')),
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
  move: (c: FarmClient, org: string, device: Device, targetUnitId: string, occurredAt: string) =>
    submit(c, c.organizationPath(org, `/collection/gateways/${device.gateway_id}/deployment-moves`), {
      target_unit_id: targetUnitId, occurred_at: occurredAt, reason: '设备中心换塘', expected: device.expected,
    }),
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
