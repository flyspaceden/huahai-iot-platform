// 大屏本机样张的假数据：只在 vite dev 的 screen-local.html 使用，不进生产构建。
// 名称刻意取长（长中文公司/基地/塘/探头名），用来检查文字溢出与错位。
import type { WaterSnapshot } from '../WaterMonitor'
import adviceFixtures from './aeration-fixtures.json'
import { validAerationAdvice } from '../AerationAdviceCard'

const provinces: Array<[string, string, number, number]> = [
  ['广东省', '阳江市', 21.68, 111.96], ['广东省', '茂名市', 21.48, 111.02], ['广东省', '湛江市', 21.27, 110.36], ['湖南省', '长沙市', 28.18, 113.04],
  ['福建省', '漳州市', 24.4, 117.65], ['广西壮族自治区', '北海市', 21.48, 109.12], ['海南省', '文昌市', 19.54, 110.8], ['江苏省', '盐城市', 33.35, 120.16],
  ['浙江省', '宁波市', 29.87, 121.55], ['山东省', '东营市', 37.43, 118.67], ['湖北省', '荆州市', 30.33, 112.24], ['四川省', '眉山市', 30.05, 103.83],
]
const longNames = [
  '阳江永兴水产养殖专业合作社第三生产基地（高位池示范区）',
  '茂名市电白区沙琅镇南美白对虾工厂化循环水养殖示范园',
  '湛江东海岛深海网箱金鲳鱼养殖与种苗繁育综合基地',
  '长沙望城区稻渔综合种养示范片区',
  '漳州诏安县东山湾鲍鱼海带立体生态养殖基地',
  '北海铁山港区对虾苗种场',
  '文昌冯家湾海水池塘生态养殖产业园（二期）',
  '盐城大丰区河蟹与小龙虾轮作示范基地',
  '宁波象山港大黄鱼深远海养殖平台',
  '东营黄河口刺参池塘养殖基地',
  '荆州监利稻虾共作万亩连片示范区',
  '眉山东坡区冷水鱼循环水养殖车间',
]
const companies = [
  { organization_id: 'org-yongxing', name: '阳江永兴水产养殖专业合作社联合社有限公司' },
  { organization_id: 'org-maoming', name: '茂名南海渔业科技发展股份有限公司' },
  { organization_id: 'org-huahai', name: '华海农科（广东）农业物联网技术服务有限公司' },
  { organization_id: 'org-hunan', name: '湖南洞庭湖区生态农业开发集团' },
]
export const stationCount = 36
export const screenStations = Array.from({ length: stationCount }, (_, index) => {
  const [province, city, lat, lng] = provinces[index % provinces.length]
  const name = index < longNames.length ? longNames[index] : `${city}第${index + 1}号水产养殖基地${index % 3 === 0 ? '（循环水车间与高位池联合示范区）' : ''}`
  const status = index % 11 === 7 ? 'INACTIVE' : 'ACTIVE'
  const published = status === 'ACTIVE' && index % 5 !== 4
  return {
    station_id: `station-${index + 1}`, station_name: name, slug: `base-${index + 1}`, organization_id: companies[index % companies.length].organization_id,
    province, city, latitude: lat + (index % 3) * .12, longitude: lng + (index % 4) * .1, source_type: index % 4 === 0 ? 'TEST_GENERATOR' : 'DEVICE',
    data_truth: index % 3 === 0 ? 'TEST_ONLY' : index % 3 === 1 ? 'FIELD_UNVERIFIED' : 'FIELD_VERIFIED', status, version: 3,
    published_revision_id: published ? `rev-${index + 1}` : undefined, can_configure: true, station_type: 'AQUACULTURE', screen_status: status,
  }
})
export const screenCompanies = companies

export const metrics = [
  { code: 41201, name: '水温', unit: '℃' }, { code: 41206, name: '溶解氧（饱和度修正）', unit: 'mg/L' }, { code: 41202, name: '水体 pH', unit: '' },
  { code: 41204, name: '电导率（25℃ 温度补偿）', unit: 'μS/cm' }, { code: 41207, name: '氨氮（总氨氮折算）', unit: 'mg/L' }, { code: 41208, name: '亚硝酸盐', unit: 'mg/L' },
  { code: 41209, name: '蓝绿藻浓度', unit: 'cells/mL' },
]
const points = ['3号高位池东北角溶氧探头（底层 1.5 米）', '1号塘进水口多参数水质仪', '循环水车间生物滤池出水口', '7号育苗池']
export const channels = points.flatMap((point, pointIndex) => metrics.slice(0, pointIndex === 0 ? 7 : 4).map(metric => ({
  gateway_id: `gw-${pointIndex}`, channel_id: `ch-${pointIndex}-${metric.code}`, asset_id: `probe-${pointIndex}`, point_id: `point-${pointIndex}`,
  point_name: point, name: metric.name, metric_code: metric.code, unit: metric.unit,
})))
const values: Record<number, number> = { 41201: 28.65, 41206: 4.82, 41202: 7.62, 41204: 12608.5, 41207: 0.083, 41208: 0.031, 41209: 1250000 }

export function observations() {
  const now = Date.now()
  return channels.map((channel, index) => ({
    ...channel, value: values[channel.metric_code] + index * .01, quality: index % 5 === 3 ? 'BAD' : index % 3 === 0 ? 'GOOD' : 'SUSPECT',
    source_type: 'DEVICE', observed_at: new Date(now - (index % 4) * 25 * 60_000).toISOString(),
  }))
}
const alertTitles = [
  ['3号高位池东北角 · 溶解氧持续低于 3.0 mg/L 已超过 45 分钟', 'CRITICAL', '底层溶氧连续 9 次采样低于阈值，夜间增氧机已开 2 台，请现场复核增氧机运行与投喂量，并记录处置结论与证据。'],
  ['循环水车间生物滤池出水口 · 氨氮升高', 'HIGH', '总氨氮折算值 0.83 mg/L，较昨日同期上升 62%，建议检查生物滤料与换水记录。'],
  ['7号育苗池 · 探头通信中断（最近采样 2 小时前）', 'WARNING', '网关在线但 RS485 总线地址 12 无响应，请检查探头供电、接线与防水接头。'],
  ['1号塘进水口 · pH 波动超过 0.8', 'WARNING', '进水口 pH 在 6.9–7.8 之间波动，可能与降雨后外源水进入有关。'],
  ['湛江东海岛深海网箱 · 水温骤降 2.4℃', 'HIGH', '冷空气过境导致表层水温下降，请关注金鲳鱼摄食与应激情况。'],
  ['2号塘 · 蓝绿藻浓度偏高', 'WARNING', '蓝绿藻浓度 125 万 cells/mL，建议减少投喂并安排换水。'],
]
export function alerts(count = alertTitles.length) {
  return alertTitles.slice(0, count).map(([title, severity, message], index) => ({ alert_id: `alert-${index + 1}`, title, severity, status: 'OPEN', message, detected_at: new Date(Date.now() - index * 3_600_000).toISOString() }))
}
export const devices = Array.from({ length: 8 }, (_, index) => ({
  gateway_id: `gw-${index}`, gateway_code: index % 2 ? `阳江永兴三号高位池边缘网关-${index + 1}` : `GW-YJ-${String(index + 1).padStart(4, '0')}`,
  online_status: index % 3 === 2 ? 'OFFLINE' : 'ONLINE', last_seen_at: new Date(Date.now() - index * 600_000).toISOString(),
}))
export const inspections = Array.from({ length: 5 }, (_, index) => ({
  inspection_id: `insp-${index}`, title: `第 ${index + 1} 批南美白对虾药物残留与重金属抽检（广东省水产品质量安全检测中心）`, result: index % 4 === 3 ? 'FAILED' : 'PASSED',
  sampled_at: new Date(Date.now() - index * 86_400_000).toISOString(), status: 'APPROVED',
}))

export function config(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: 1, title: '华海AI水产指挥大屏 · 粤西沿海高位池与循环水养殖示范区', company_name: '华海农科（广东）农业物联网技术服务有限公司', footer: '数据来源：现场物联网网关与人工复核记录；仅展示当前账号获授权基地。',
    theme: 'forest', font_size: 'normal', layout: 'standard', modules: ['overview', 'metrics', 'trends', 'devices', 'alerts', 'inspections', 'advice'], metric_codes: [], refresh_seconds: 300, trend_hours: 6, ...overrides,
  }
}

function forecast(stationId: string) {
  const value = structuredClone(adviceFixtures.low)
  const shift = Date.now() - Date.parse(value.generated_at)
  const move = (time: string) => new Date(Date.parse(time) + shift).toISOString()
  value.generated_at = move(value.generated_at); value.valid_until = move(value.valid_until)
  value.horizon_end_at = move(value.horizon_end_at); value.switch_at = move(value.switch_at); value.review_at = move(value.review_at)
  value.schedule = value.schedule.map(row => ({ ...row, start_at: move(row.start_at), end_at: move(row.end_at) }))
  value.baseline_schedule = value.baseline_schedule.map(row => ({ ...row, start_at: move(row.start_at), end_at: move(row.end_at) }))
  value.evidence.observed_at = value.generated_at
  value.station_id = stationId
  return validAerationAdvice(value, stationId) ? value : null
}

export function waterSnapshot(stationId: string): WaterSnapshot {
  const time = new Date().toISOString()
  return {
    station_id: stationId, source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING', version: 1, state_version: 1,
    config: { enabled: true, unit_name: '3号高位池东北角（粤西沿海高位池示范区）', note: 'TEST_ONLY', rules: [] }, candidates: [],
    events: Array.from({ length: 6 }, (_, index) => ({ id: 'event-' + index, key: 'event-' + index, kind: 'quality', label: '溶解氧采样质量待核对（底层探头） ' + index, detail: '核对采样时间、探头清洁记录与现场便携仪复测结果，确认后再登记处置。', status: index < 4 ? 'OPEN' : 'RESOLVED', first_seen_at: time, resolved_at: index < 4 ? undefined : time, context: '完整复核依据：近 24 小时采样序列、校准记录与现场照片。'.repeat(20) })),
    checked_at: null, retrieved_at: time, evaluation_mode: 'HISTORICAL_ONLY', read_only: true, current_evaluation_enabled: false, poll_seconds: 15,
    aeration_advice: forecast(stationId), metrics: [],
    readings: metrics.slice(0, 4).map((metric, index) => ({ metric_code: [41201, 41206, 41202, 41204][index], label: metric.name, unit: metric.unit, value: [28.6, 4.8, 7.62, 1260][index], observed_at: time, quality: 'SUSPECT', calibration_state: 'UNVERIFIED', point_name: points[0], channel_id: 'ch-0-' + metric.code })),
  } as unknown as WaterSnapshot
}
export const adviceStationId = adviceFixtures.low.station_id

// 遥感：每个基地一份候选（名称与结论刻意取长），详情含多块候选水体
export function remoteSummary(stationId: string, index = 0) {
  return { dataset_id: `rs-${stationId}`, version: 'v3', name: `平冈镇沿海高位池真实遥感样区（Sentinel-2 L2A · 第 ${index + 1} 期）`, station_id: stationId, association: 'BASE_CLIPPED', ownership_status: index % 2 ? 'UNCONFIRMED' : 'CONFIRMED', observed_at: '2026-11-10T03:11:53Z', source: 'Sentinel-2 L2A', analysis_pixel_m: 20, valid_area_pct: 90.81, candidate_count: 6, water_area_mu: 125.4, water_area_m2: 83600, bbox_wgs84: [111.85, 21.68, 111.95, 21.78], image_size: [100, 100], conclusions: ['影像当日识别有水，候选待核验；云量 8%，东北角有薄云遮挡，面积可能偏小。', '与上一期相比，3 号与 5 号候选水体面积减少超过 15%，建议现场核对是否排水晒塘。'], credit: 'Copernicus Sentinel (2026)', automatic_refresh: true, last_checked_at: '2026-11-15T01:30:00Z', next_check_at: '2026-11-20T01:30:00Z', update_status: 'NO_USABLE_IMAGE', update_message: '最近一次检查没有合格影像（云量过高），保留上一期影像与候选。' }
}
export function remoteDetail(stationId: string) {
  const summary = remoteSummary(stationId)
  return { ...summary, image_url: `/api/iot/admin/v1/remote-sensing/${encodeURIComponent(summary.dataset_id)}/image`, features: Array.from({ length: 6 }, (_, i) => ({ id: `water-${i}`, label: `PG-0${i + 21}（东北角高位池候选）`, path: `M${10 + i * 12},10 L${20 + i * 12},10 L${20 + i * 12},30 L${10 + i * 12},30 Z`, area_m2: 3600 + i * 900, area_mu: 5.4 + i * 1.35, longitude: 111.9, latitude: 21.73, mndwi: .3, status: 'WATER_OBSERVED', verification: 'UNVERIFIED' })), method: { grid: '20 米分析网格，每像元 400 平方米；MNDWI 阈值 0.1，连通面积小于 3 像元的候选不计入。', cloud: '使用 SCL 云掩膜，云、云影与雪像元不参与识别。' } }
}
