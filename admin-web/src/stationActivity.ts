import type { AdminSnapshot, Gateway, Station, TelemetryRecord } from './types'

export const STATION_ACTIVITY_WINDOW_MS = 5 * 60 * 1000
const FUTURE_CLOCK_SKEW_MS = 30 * 1000
const recent = (at: string, now: number) => {
  const time = Date.parse(at)
  return Number.isFinite(time) && time <= now + FUTURE_CLOCK_SKEW_MS && now - time <= STATION_ACTIVITY_WINDOW_MS
}

// Online here means recent device communication, never registry approval or measurement accuracy.
export function stationActivity(station: Station, gateways: Gateway[], telemetry: TelemetryRecord[], availability: Pick<AdminSnapshot['moduleAvailability'], 'gateways' | 'telemetry'>, now = Date.now()) {
  if (station.status === 'INACTIVE') return { label: '已停用', detail: '基地档案已停用，不能据此判断设备是否断电。' }
  if (station.status === 'MAINTENANCE') return { label: '维护中', detail: '基地处于维护状态。' }
  if (!availability.gateways || !availability.telemetry) return { label: '待核验', detail: '网关或采样模块未完整读取，暂不能判断在线状态。' }
  const ownGateways = gateways.filter(item => item.stationCode === station.code)
  const ownTelemetry = telemetry.filter(item => item.stationCode === station.code)
  const usableGateways = ownGateways.filter(item => item.status === '正常')
  if (station.source === 'TEST_GENERATOR') return { label: '测试数据', detail: '测试生成记录不作为真实设备在线依据。' }
  if (!ownGateways.length) return { label: '尚未接入', detail: '当前未读取到本站网关档案。' }
  if (!usableGateways.length) return { label: ownGateways.some(item => item.status === '已隔离') ? '网关已隔离' : '暂无可用网关', detail: '本站网关未处于允许接入状态。' }
  const deviceFacts = ownTelemetry.filter(item => item.source === 'DEVICE' && Boolean(item.gatewayId) && usableGateways.some(gateway => gateway.id === item.gatewayId))
  if (deviceFacts.some(item => recent(item.observedAt, now))) return { label: '在线', detail: '最近5分钟内收到本站设备采样；这不代表读数已标定或质量合格。' }
  if (usableGateways.some(item => item.source === 'DEVICE' && recent(item.lastSeen, now))) return { label: '通信在线', detail: '最近5分钟有设备通信，当前未读取到新的采样。' }
  if (deviceFacts.length) return { label: '数据较早', detail: '近5分钟没有有效时间的设备采样或通信；保留旧读数，不能据此认定设备离线。' }
  return { label: '等待采样', detail: '网关已登记，当前尚无本站设备采样或有效通信时间。' }
}
