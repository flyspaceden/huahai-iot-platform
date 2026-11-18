export type ChannelIdentity = {
  gateway_code?: unknown; point_name?: unknown; model_name?: unknown; template_id?: unknown;
  bus_id?: unknown; modbus_address?: unknown; gateway_id?: unknown;
  asset_id?: unknown; channel_id?: unknown;
}

const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''
export function sensorIdentity(channel: ChannelIdentity): string {
  const model = text(channel.model_name) || text(channel.template_id)
  const address = Number.isInteger(channel.modbus_address)
    ? `${text(channel.bus_id) || '总线'} 地址 ${String(channel.modbus_address).padStart(2, '0')}` : ''
  const asset = text(channel.asset_id)
  if (!model && !address && !asset) return ''
  // 型号相同、测点同名时仍保留物理探头标识，不用显示名合并通道。
  return [model, text(channel.gateway_code) || text(channel.gateway_id), address, asset ? `探头 ${asset.slice(0, 8)}` : ''].filter(Boolean).join(' · ')
}

export function metricSourceName(name: string, channel: ChannelIdentity): string {
  const address = channel.modbus_address
  return typeof address === 'number' && Number.isInteger(address) && address >= 1 && address <= 247
    ? `${name}（地址${address}）` : name
}

export function channelIdentity(channel: ChannelIdentity): string {
  return [text(channel.point_name), sensorIdentity(channel) || (!text(channel.point_name) && text(channel.channel_id) ? `通道 ${text(channel.channel_id).slice(0, 8)}` : '')].filter(Boolean).join(' · ')
}
