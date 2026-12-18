// 盒子的设置：读现在这份、存一份改过的。改地址和改通信参数共用。
import type { usePondApi } from '../../AdminPondContext'
import { emptyConfiguration } from '../../busName'
import { usableConfiguration, type CollectionConfig, type Snapshot } from '../../collectionConfig'
import { REASONS } from '../box/settingsText'
import { explained } from './shared'

type PondApi = ReturnType<typeof usePondApi>
export type BoxConfiguration = {
  configuration: CollectionConfig; revision: number
  /** 从来没存过设置。 */
  empty: boolean
  /** 盒子已经收到最新设置。 */
  applied: boolean
}
const path = (gatewayId: string) => `/gateways/${encodeURIComponent(gatewayId)}/configuration`

export async function readBoxConfiguration(api: PondApi, gatewayId: string): Promise<BoxConfiguration> {
  const snapshot = await api.read<Snapshot>(path(gatewayId))
  const { binding_current, desired_revision: revision, reported_revision, sync_status } = snapshot
  if (!snapshot.payload) return { configuration: emptyConfiguration(snapshot.node_id, snapshot.bus_ids), revision, empty: true, applied: false }
  const { schema: _schema, revision: _revision, ...value } = JSON.parse(snapshot.payload)
  // 读不懂的设置不能当成空的去覆盖
  if (!usableConfiguration(value)) throw new Error('unreadable configuration')
  return { configuration: value, revision, empty: false, applied: binding_current && sync_status === 'APPLIED' && reported_revision === revision }
}

const TEXT: Record<string, string> = {
  ...REASONS,
  MODBUS_ADDRESS_CONFLICT: '这一路上已经有这个地址的探头。',
  DEVICE_PROFILE_NOT_VERIFIED: '这台盒子还没上线过，上线后再改。',
}
/** 先检查再存，两次用同一个编号；别人刚改过时回 VERSION_CONFLICT。 */
export async function saveBoxConfiguration(api: PondApi, gatewayId: string, configuration: CollectionConfig, revision: number, key: string): Promise<true> {
  const { node_id, buses, devices } = configuration, body = { desired: { node_id, buses, devices }, expected_revision: revision }
  const save = async () => {
    await api.mutate(path(gatewayId) + '/preview', 'POST', body, { idempotencyKey: key + '-preview' })
    await api.mutate(path(gatewayId), 'POST', body, { idempotencyKey: key })
    return true as const
  }
  return explained(save(), TEXT).catch((error: unknown) => {
    if (error && typeof error === 'object' && 'reasonCode' in error && error.reasonCode === 'CONFIG_VERSION_CONFLICT') throw { reasonCode: 'VERSION_CONFLICT', status: 409 }
    throw error
  })
}
