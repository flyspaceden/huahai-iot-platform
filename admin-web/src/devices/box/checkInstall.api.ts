// 核对安装记录和控制暂停用的请求（原来在“设备换塘”里）。
import type { FarmClient } from '../../api/farm'
import type { Expected } from '../devices.api'

export type CheckAction = 'REGISTER' | 'CORRECT' | 'VOID' | 'REVIEW'
export type Change = {
  change_id: string; change_kind: string; operation: string; occurred_at: string; reason: string
  source_id: string | null; review_status: string; business_timezone: string | null
  expected: Expected[]; allowed_actions: string[]
}
export type Candidate = { technical_asset_id: string; name: string; bus_id: string; modbus_address: number; physical_asset_id: string | null; registration_state: 'NEW' | 'ASSIGNED' | 'RESTORABLE'; expected: Expected[] }
type Control = { state: 'PAUSED' | 'RECONFIRMED'; confirmation_snapshot: { generation: number; deployment_version: number; unit_id: string; equipment_set_hash: string } | null }
export type Options = {
  expected: Expected[]
  source: { business_timezone: string | null; config_revision: number; physical_asset_id?: string | null; registration_candidates: Candidate[]; control?: Control }
  gateways: Array<{ gateway_id: string; name: string; version: number; config_revision: number; station_id: string; buses: Array<{ bus_id: string }>; registration_candidates: Candidate[] }>
  units: Array<{ unit_id: string; station_id: string; name: string }>
  change: (Change & { target_unit_id?: string; target_gateway_id?: string; target_bus_id?: string; target_modbus_address?: number }) | null
}
export type PendingReading = { event_id: string; gateway_id: string; channel_id: string; observed_at: string; metric_code: number; metric_name: string | null; unit: string | null; value_text: string | null; source_type: string }
export type Page<T> = { items: T[]; has_more: boolean; next_cursor: string | null }

const id = encodeURIComponent
const read = <T,>(client: FarmClient, org: string, path: string) => client.request<T>(client.organizationPath(org, '/collection' + path))
const query = (values: Record<string, string | undefined>) => '?' + new URLSearchParams(Object.entries(values).filter((entry): entry is [string, string] => !!entry[1]))

export const checkApi = {
  /** 只要牵涉这台盒子的，新的在前；换盒子的记录两台盒子都算。 */
  changes: (client: FarmClient, org: string, gatewayId: string, limit: number, cursor?: string) => read<Page<Change>>(client, org, '/changes' + query({ gateway_id: gatewayId, limit: String(limit), cursor })),
  change: (client: FarmClient, org: string, changeId: string) => read<Change>(client, org, '/changes/' + id(changeId)),
  /** 这只探头对不上的是哪几条记录。 */
  conflicts: async (client: FarmClient, org: string, probeId: string) =>
    (await read<{ discrepancy?: { change_ids: string[] } }>(client, org, '/equipment/sensors/' + id(probeId))).discrepancy?.change_ids ?? [],
  options: (client: FarmClient, org: string, kind: CheckAction | 'CONTROL_PAUSE' | 'CONTROL_RECONFIRM', sourceId: string, more: { occurred_at?: string; change_id?: string } = {}) =>
    read<Options>(client, org, '/options' + query({ kind, source_id: sourceId, ...more })),
  pending: (client: FarmClient, org: string, probeId: string, window: { time_from: string; time_to: string }, limit: number, cursor?: string) =>
    read<Page<PendingReading>>(client, org, `/equipment/sensors/${id(probeId)}/pending-readings` + query({ limit: String(limit), ...window, cursor })),
  /** 回应不完整时不知道有没有存上：当作结果不明。 */
  send: async (client: FarmClient, org: string, path: string, body: object, key: string) => {
    const value = await client.request<{ change_id?: string }>(client.organizationPath(org, '/collection' + path), 'POST', { client_command_id: key, ...body })
    if (typeof value?.change_id !== 'string') throw { reasonCode: 'ADMIN_RESPONSE_INVALID' }
    return value
  },
}
