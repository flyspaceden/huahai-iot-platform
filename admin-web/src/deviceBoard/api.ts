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
