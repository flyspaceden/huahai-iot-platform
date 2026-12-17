// 盒子采集配置的类型、核对和改法：哪几路、接了哪些探头、采哪些指标。

export type SensorOutput = { channel_key: string; metric_code: number; unit: string; block_id: string; register_offset: number; data_type: string; byte_order: string; scale: number; offset: number; reject_negative: boolean }
export type SensorTemplate = { template_id: string; version: number; source_ref: string; blocks: Array<{ block_id: string; function: number; start: number; count: number }>; outputs: SensorOutput[] }
type Channel = { channel_id: string; channel_key: string; binding_revision: number; enabled: boolean }
export type PhysicalSensor = { asset_id: string; point_id: string; bus_id: string; modbus_address: number; interval_seconds: number; enabled: boolean; template: SensorTemplate; channels: Channel[] }
export type CollectionConfig = { node_id: string; buses: Array<{ bus_id: string; baudrate: number; data_bits: number; parity: string; stop_bits: number }>; devices: PhysicalSensor[] }
/** bus_ids：这台盒子有哪几路 485（按型号，服务端给）；旧后端没有。 */
export type Snapshot = { bus_ids?: string[]; desired_revision: number; reported_revision: number | null; sync_status: string; payload: string | null; node_id: string; binding_current: boolean }
export type Point = { point_id: string; name: string; unit_id?:string }
export type PublishedModel = { organization_id: string; model_name: string; template: SensorTemplate }
export type Reading = { source_type?: string; channel_id: string; point_id: string; asset_id: string; value: number; unit: string; observed_at_ms: number; quality: string; calibration_state: string; config_revision: number; binding_revision: number }
export type RuntimeStatus = { app_version: string | null; queue_pending: number | null; clock_valid: boolean | null; reported_at: string | null; channels: Array<{ channel_id: string; status: string; error_code?: string; reported_at?: string }> }
export type InstallationPreview = { target: CollectionConfig; added: string[]; changed: string[]; removed: string[] }
export type InstallationCheckpoint = { assetId: string; requestKey: string; revision: number; pointId: string; newPoint: string; busId: string; address: number; interval: number; enabled: boolean; selected: string[]; preview: InstallationPreview | null }
export const templateKey = (template: SensorTemplate) => `${template.template_id}:${template.version}`
export const readStatusText: Record<string, string> = { OK: '最近读取正常', TIMEOUT: '读取超时', READ_ERROR: '读取异常', DISABLED: '设备已停用' }
export const calibrationStatusText: Record<string, string> = { AUTO_CHECKED: '自动检查通过', UNVERIFIED: '未登记人工校准', VERIFIED: '已核验', VALID: '有效', EXPIRED: '已过期', REJECTED: '未通过', UNKNOWN: '待核对' }
export function usableConfiguration(value: unknown): value is CollectionConfig {
  if (!value || typeof value !== 'object') return false
  const config = value as CollectionConfig
  if (typeof config.node_id !== 'string' || !Array.isArray(config.buses) || !config.buses.length || !Array.isArray(config.devices)) return false
  if (!config.buses.every(bus => bus && typeof bus.bus_id === 'string' && typeof bus.parity === 'string' && [bus.baudrate, bus.data_bits, bus.stop_bits].every(Number.isInteger))) return false
  return config.devices.every(device => device && ['asset_id','point_id','bus_id'].every(field => typeof device[field as keyof PhysicalSensor] === 'string') && Number.isInteger(device.modbus_address) && Number.isInteger(device.interval_seconds) && typeof device.enabled === 'boolean' && Array.isArray(device.channels)
    && device.channels.every(channel => channel && typeof channel.channel_id === 'string' && typeof channel.channel_key === 'string' && Number.isInteger(channel.binding_revision) && typeof channel.enabled === 'boolean')
    && device.template && typeof device.template.template_id === 'string' && Number.isInteger(device.template.version) && Array.isArray(device.template.blocks) && device.template.blocks.length > 0 && Array.isArray(device.template.outputs)
    && device.template.outputs.every(output => output && typeof output.channel_key === 'string' && typeof output.unit === 'string' && Number.isInteger(output.metric_code)))
}

export function changeBus(configuration: CollectionConfig, busId: string, baudrate: number, parity: string, stopBits: number): CollectionConfig {
  const before = configuration.buses.find(b => b.bus_id === busId)
  if (!before) throw new Error('unknown bus')
  if (before.baudrate === baudrate && before.parity === parity && before.stop_bits === stopBits) return configuration
  return { ...configuration, buses: configuration.buses.map(b => b.bus_id === busId ? { ...b, baudrate, parity, stop_bits: stopBits } : b), devices: configuration.devices.map(d => d.bus_id === busId ? { ...d, channels: d.channels.map(c => ({ ...c, binding_revision: c.binding_revision + 1 })) } : d) }
}

type ProbeInput = Omit<PhysicalSensor, 'channels'> & {
  /** 要采的指标（channel_key）；不给时新探头全采，已装的保持原来的选择。 */
  selected?: string[]
  /** 正在改的那只探头；装新探头时不给。 */
  original?: PhysicalSensor
}
/**
 * 组出一只探头的配置。同一个指标沿用原来的通道编号；
 * 换了测点、地址、哪一路或型号时 binding_revision 加一，以前的读数和校准才不会算到新位置上。
 * 新通道的编号每次现生成：提交结果不明要重发时，用上次组好的那份，不要再组一次。
 */
export function buildProbeDevice({ selected, original, asset_id, point_id, bus_id, modbus_address, interval_seconds, enabled, template }: ProbeInput): PhysicalSensor {
  const mappingChanged = !!original && (original.point_id !== point_id || original.modbus_address !== modbus_address || original.bus_id !== bus_id || templateKey(original.template) !== templateKey(template))
  const channels = template.outputs.map(output => {
    const prior = original?.channels.find(c => c.channel_key === output.channel_key && original.template.outputs.find(o => o.channel_key === c.channel_key)?.metric_code === output.metric_code)
    return { channel_id: prior?.channel_id ?? crypto.randomUUID(), channel_key: output.channel_key, binding_revision: prior ? prior.binding_revision + (mappingChanged ? 1 : 0) : 1, enabled: selected ? selected.includes(output.channel_key) : prior?.enabled ?? true }
  })
  return { asset_id, point_id, bus_id, modbus_address, interval_seconds, enabled, template, channels }
}

/** 改已装的一只探头，只动给出的几项。停用只关探头级的 enabled，各通道的选择留着，恢复后照旧。 */
export function editProbeDevice(configuration: CollectionConfig, assetId: string, change: { interval_seconds?: number; enabled?: boolean; bus_id?: string; address?: number }): CollectionConfig {
  const before = configuration.devices.find(d => d.asset_id === assetId)
  if (!before) throw new Error('unknown probe')
  const { address = before.modbus_address, bus_id = before.bus_id, interval_seconds = before.interval_seconds, enabled = before.enabled } = change
  const moved = address !== before.modbus_address || bus_id !== before.bus_id
  const device: PhysicalSensor = { ...before, bus_id, modbus_address: address, interval_seconds, enabled, channels: moved ? before.channels.map(c => ({ ...c, binding_revision: c.binding_revision + 1 })) : before.channels }
  return { ...configuration, devices: configuration.devices.map(d => d === before ? device : d) }
}
