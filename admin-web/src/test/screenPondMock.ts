// 塘口模式大屏的本机假数据（screen-local.html?pond=1）：在浏览器里拦截 /api/iot/admin/v1 的 fetch，
// 用测试夹具的结构生成 12 个塘、多个探头通道、本塘与其他塘紧急预警、塘口资料；名称刻意取长。
import { okAnalysis, pondCatalog, pondEvent, pondIds, pondSnapshot } from '../screenPond.fixtures'

const uuid = (prefix: string, n: number) => `${prefix}0000000-0000-4000-8000-${String(n).padStart(12, '0')}`
// ?prod=1：按线上形状（单塘“测试1塘”、预警行带 display_state/handling、一条 SUSPECT 读数、通道带总线地址、设备带 config_pending）
const prodShape = typeof location !== 'undefined' && new URLSearchParams(location.search).has('prod')
// 默认带 AI 水质分析面板；?nowater=1 看没有该面板时的右栏
const withWater = !(typeof location !== 'undefined' && new URLSearchParams(location.search).has('nowater'))
const ponds = prodShape ? [{ unit_id: uuid('d', 1), code: '1', name: '测试1塘' }] : Array.from({ length: 12 }, (_, i) => ({ unit_id: uuid('d', i + 1), code: String(30 + i), name: i % 3 === 0 ? `${30 + i}号高位池（东北角 · 南美白对虾标粗池 · 循环水二期）` : `${30 + i}号塘` }))
const baseName = '阳江永兴水产养殖专业合作社第三生产基地（高位池示范区）'
const metrics = [{ code: 41206, name: '溶解氧（饱和度修正）', unit: 'mg/L' }, { code: 41201, name: '水温', unit: '℃' }, { code: 41202, name: '水体 pH', unit: '' }, { code: 41207, name: '氨氮（总氨氮折算）', unit: 'mg/L' }, { code: 41208, name: '亚硝酸盐', unit: 'mg/L' }, { code: 41204, name: '电导率（25℃ 温度补偿）', unit: 'μS/cm' }, { code: 41209, name: '蓝绿藻浓度', unit: 'cells/mL' }]
const values: Record<number, string> = { 41206: '2.85', 41201: '28.65', 41202: '7.62', 41207: '0.083', 41208: '0.031', 41204: '12608.5', 41209: '1250000' }

function catalog() {
  const value = pondCatalog()
  value.items = ponds; value.total = ponds.length
  value.station.station_name = baseName; value.screen.station_name = baseName
  value.config = { ...value.config, title: '华海AI水产指挥大屏 · 粤西沿海高位池与循环水养殖示范区', company_name: '华海农科（广东）农业物联网技术服务有限公司', font_size: 'normal', modules: ['overview', 'metrics', 'trends', 'devices', 'alerts', 'inspections', 'advice'] }
  return value
}
const event = (unit: typeof ponds[number], i: number, severity: 'WARNING' | 'CRITICAL') => ({
  ...pondEvent(unit.unit_id, severity), ...(prodShape ? { display_state: i % 2 ? 'CLAIMED' : 'OPEN', handling: i % 2 ? 'CLAIMED' : null } : {}), alert_id: uuid('e', i + 1), base_name: baseName, pond_code: unit.code, pond_name: unit.name,
  type_label: i % 2 ? '溶解氧持续低于设置下限（夜间增氧不足）' : '氨氮升高', value: i % 2 ? '2.1' : '0.83', threshold_text: i % 2 ? '低于设置下限 3.0 mg/L，持续 45 分钟' : '高于设置上限 0.5 mg/L',
})
function snapshot(unitId: string) {
  const unit = ponds.find(item => item.unit_id === unitId) ?? ponds[0]
  const value = pondSnapshot(pondIds.a) as unknown as Record<string, unknown> & ReturnType<typeof pondSnapshot>
  const c = catalog(), base = value.channels[0] as Record<string, unknown>
  const channels = metrics.map((metric, i) => ({ ...base, channel_id: `ch-${metric.code}`, metric_code: metric.code, unit: metric.unit, name: metric.name, point_name: i < 4 ? '3号高位池东北角溶氧探头（底层 1.5 米）' : '进水口多参数水质仪', gateway_name: '阳江永兴三号高位池边缘网关-1', ...(prodShape ? { bus_id: 'rs485-1', modbus_address: i < 4 ? 3 : 20 } : {}) }))
  const alerts = [event(unit, 0, 'CRITICAL'), event(unit, 1, 'WARNING'), event(unit, 2, 'WARNING')].map(item => ({ ...item, unit_id: unit.unit_id }))
  return {
    ...value, ...c, unit_id: unit.unit_id, unit,
    observations: channels.map(channel => ({ ...channel, organization_id: c.organization_id, station_id: c.station_id, unit_id: unit.unit_id, value: values[channel.metric_code as number], value_text: values[channel.metric_code as number], observed_at: new Date().toISOString(), quality: prodShape && channel.metric_code === 41207 ? 'SUSPECT' : 'GOOD', calibration_state: 'VERIFIED', source_type: 'DEVICE', test_only: false, control_eligible: false })),
    channels, history_channels: channels, metrics,
    devices: [0, 1, 2].map(i => ({ ...value.devices[0], equipment_id: `equipment-${i}`, name: i ? `阳江永兴三号高位池边缘网关-${i}` : 'GW-YJ-0001', ...(prodShape ? { config_pending: i === 1 } : {}) })),
    summary: { ...value.summary, point_count: 2, channel_count: channels.length, gateway_count: 3, sensor_count: 2, active_alert_count: alerts.length, critical_alert_count: 1 },
    alerts, alert_page: { ...value.alert_page!, items: alerts, location_context: { single_base: true, base_name: baseName } },
    ...(withWater ? { water_analysis: okAnalysis } : {}),
  }
}
function critical(excluded: string) {
  const items = ponds.filter(unit => unit.unit_id !== excluded).slice(0, 4).map((unit, i) => event(unit, 10 + i, 'CRITICAL'))
  return { ...catalog(), items, has_more: true, excluded_unit_id: excluded || null, module_status: 'OK' }
}
function documents(unitId: string) {
  const c = catalog()
  const items = Array.from({ length: 4 }, (_, i) => { const document_id = uuid('f', i + 1); return { document_id, title: `第 ${i + 1} 批南美白对虾药物残留与重金属抽检报告（广东省水产品质量安全检测中心）`, version: 1, current_version: 1, asset_id: uuid('b', i + 1), filename: `检测报告-${i + 1}.pdf`, content_type: 'application/pdf', byte_size: 1024 * (i + 1), sha256: 'a'.repeat(64), created_at: new Date().toISOString(), download_path: `/screens/${c.station_id}/ponds/${unitId}/documents/${document_id}/versions/1/original` } })
  return { ...c, unit_id: unitId, read_only: true, items, has_more: false, next_cursor: null }
}

export const pondStationSlug = pondIds.base
export const pondStationOrganization = pondIds.organization
export function installScreenPondMock() {
  const original = window.fetch.bind(window)
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url, location.origin)
    if (!url.pathname.startsWith('/api/iot/admin/v1/')) return original(input, init)
    const path = url.pathname.slice('/api/iot/admin/v1'.length)
    const json = (data: unknown, status = 200) => new Response(JSON.stringify(status === 200 ? { data } : { error: { reason_code: 'LOCAL_FIXTURE_MISSING' } }), { status, headers: { 'Content-Type': 'application/json' } })
    const parts = path.split('/').filter(Boolean)
    if (parts[0] === 'screens' && parts[2] === 'ponds' && parts.length === 3) return json(catalog())
    if (parts[0] === 'screens' && parts[2] === 'ponds' && parts[4] === 'snapshot') return json(snapshot(parts[3]))
    if (parts[0] === 'screens' && parts[2] === 'ponds' && parts[4] === 'documents' && parts.length === 5) return json(documents(parts[3]))
    if (parts[0] === 'screens' && parts[4] === 'alerts' && parts[6] === 'explanation') return json({ alert_id: parts[5], unit_id: parts[3], station_id: parts[1], read_only: true, alert: { alert_id: parts[5], title: '溶解氧严重预警', severity: 'CRITICAL', status: 'ACTIVE', handling: 'CLAIMED', threshold_text: '低于 3 mg/L', value: '2.6', unit: 'mg/L', triggered_at: new Date(Date.now() - 3600_000).toISOString(), recovered_at: null }, logs: [{ at: new Date(Date.now() - 3600_000).toISOString(), kind: 'OPENED', measure_labels: [] }, { at: new Date(Date.now() - 1800_000).toISOString(), kind: 'CLAIMED', measure_labels: [] }] })
    if (path === '/screen-overview/pond-alerts') return json(snapshot(url.searchParams.get('unit_id') ?? ponds[0].unit_id).alert_page)
    if (parts[0] === 'screens' && parts[2] === 'pond-critical-alerts') return json(critical(url.searchParams.get('exclude_unit_id') ?? ''))
    console.warn('本机塘口样张未提供接口', path)
    return json(null, 503)
  }
}
