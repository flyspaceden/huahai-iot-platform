import { busCountFrom, busName } from './busName'
import type { WaterSnapshot } from './WaterMonitor'

export type ChannelIdentity = {
  gateway_code?: unknown; point_name?: unknown; model_name?: unknown; template_id?: unknown;
  bus_id?: unknown; modbus_address?: unknown; gateway_id?: unknown;
  asset_id?: unknown; channel_id?: unknown;
}

const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''
const port = (channel: ChannelIdentity, seen?: unknown[]) => {
  const bus = text(channel.bus_id), count = busCountFrom(bus, seen)
  return { name: bus && busName(bus, count), many: count > 1 }
}
/** seen：同一台盒子其他通道的总线，用来判断它有几路 485。 */
export function sensorIdentity(channel: ChannelIdentity, seen?: unknown[]): string {
  const model = text(channel.model_name) || text(channel.template_id)
  const address = Number.isInteger(channel.modbus_address)
    ? `${port(channel, seen).name || '总线'} 地址 ${String(channel.modbus_address).padStart(2, '0')}` : ''
  const asset = text(channel.asset_id)
  if (!model && !address && !asset) return ''
  // 型号相同、测点同名时仍保留物理探头标识，不用显示名合并通道。
  return [model, text(channel.gateway_code) || text(channel.gateway_id), address, asset ? `探头 ${asset.slice(0, 8)}` : ''].filter(Boolean).join(' · ')
}

export function metricSourceName(name: string, channel: ChannelIdentity, seen?: unknown[]): string {
  const address = channel.modbus_address, bus = port(channel, seen)
  // 两路上可以有同一个地址：多路时带上第几路（不带端子名，读数卡放得下）
  const prefix = bus.many && bus.name ? bus.name.replace(/（.*）$/, '') + ' ' : ''
  return typeof address === 'number' && Number.isInteger(address) && address >= 1 && address <= 247
    ? `${name}（${prefix}地址${address}）` : name
}

const sameGateway = (a: ChannelIdentity, b: ChannelIdentity) => {
  const ids = [text(a.gateway_id), text(b.gateway_id)]
  if (ids[0] && ids[1]) return ids[0] === ids[1]
  return !!text(a.gateway_code) && text(a.gateway_code) === text(b.gateway_code)
}
/** rows：页面手里的全部通道；只取同一台盒子的来判断它有几路 485。 */
export function channelIdentity(channel: ChannelIdentity, rows: readonly ChannelIdentity[] = []): string {
  const seen = rows.filter(row => sameGateway(row, channel)).map(row => row.bus_id)
  return [text(channel.point_name), sensorIdentity(channel, seen) || (!text(channel.point_name) && text(channel.channel_id) ? `通道 ${text(channel.channel_id).slice(0, 8)}` : '')].filter(Boolean).join(' · ')
}

/** 快照里出现过的全部通道，用来判断每台盒子有几路 485 */
export const waterChannels = (snapshot?: WaterSnapshot | null): ChannelIdentity[] => snapshot
  ? [...snapshot.candidates ?? [], ...snapshot.readings ?? [], ...snapshot.metrics ?? [], ...snapshot.events ?? [], ...(snapshot.config?.rules ?? []).flatMap(rule => rule.binding ?? [])] : []
