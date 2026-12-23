// 地块画面的测试数据（数据约定 B）。名字都是示例：荔枝一区、示例检测中心。
import { pondCatalog, pondIds } from './screenPond.fixtures'
import type { ScreenPondCatalog, ScreenPondFrame } from './screenPondData'

export const fieldIds = { a: 'd0000000-0000-4000-8000-000000000001', b: 'd0000000-0000-4000-8000-000000000002', document: 'e0000000-0000-4000-8000-000000000001', alert: 'f0000000-0000-4000-8000-000000000001', weatherAlert: 'f0000000-0000-4000-8000-000000000002' }
export const fieldOptions = [
  { unit_id: fieldIds.a, code: 'F1', name: '荔枝一区', unit_type: 'FIELD' as const },
  { unit_id: fieldIds.b, code: 'F2', name: '荔枝二区', unit_type: 'FIELD' as const },
]

/** 目录：按给定种类放塘口（34、35 号塘）和/或地块（荔枝一区、二区），塘口在前。 */
export function catalogWith(kinds: ('POND' | 'FIELD')[]): ScreenPondCatalog {
  const base = pondCatalog()
  const items = [
    ...(kinds.includes('POND') ? base.items.map(item => ({ ...item, unit_type: 'POND' as const })) : []),
    ...(kinds.includes('FIELD') ? structuredClone(fieldOptions) : []),
  ]
  return { ...base, items, total: items.length }
}

function frame(catalog: ScreenPondCatalog = pondCatalog()): ScreenPondFrame {
  const { viewer_id, organization_id, station_id, revision_id, membership_version, scope_checked_at, scope_fingerprint, data_truth, source_type, test_only, synthetic_observations_allowed, truth_label } = catalog
  return { viewer_id, organization_id, station_id, revision_id, membership_version, scope_checked_at, scope_fingerprint, data_truth, source_type, test_only, synthetic_observations_allowed, truth_label }
}

const now = () => new Date().toISOString()
const reading = (code: number, label: string, value: string | null, unit: string | null, state: string) => ({ code, label, value_text: value, unit, observed_at: value === null ? null : state === 'STALE' ? new Date(Date.now() - 45 * 60_000).toISOString() : now(), state })
const nutrient = (code: 'N' | 'P' | 'K', element: string, name: string, value: string | null, grade: number | null, label: string | null, range: string | null) =>
  ({ code, element, name, value_text: value, unit: 'mg/kg', grade, grade_label: label, range_text: range })

export function fieldSnapshotFixture(unit = fieldIds.a) {
  return {
    ...frame(),
    unit_id: unit, unit_type: 'FIELD', name: '荔枝一区', station_name: '本地滨海基地', crop: { code: 'lychee', name: '荔枝' }, as_of: now(),
    readings: [
      reading(41301, '土壤温度', '22.4', '℃', 'AVAILABLE'),
      reading(41302, '土壤湿度', '31.5', '%VWC', 'STALE'),
      reading(41303, '土壤电导率', null, 'mS/cm', 'NO_DATA'),
      reading(41304, '土壤pH', '5.8', null, 'AVAILABLE'),
    ],
    nutrients: {
      available: true, sampled_on: '2026-11-05', institution: '示例检测中心', document_id: fieldIds.document, version: 1, stale: false, basis: '全国第二次土壤普查养分分级',
      items: [
        nutrient('N', '氮', '碱解氮', '96', 3, '三级中等', '90–120 为中等'),
        nutrient('P', '磷', '有效磷', '4', 5, '五级缺乏', '3–5 为缺乏'),
        nutrient('K', '钾', '速效钾', '80', 4, '四级偏低', '50–100 为偏低'),
      ],
      // 历次化验，日期早的在前；春天那次没化验钾
      trend: [
        { sampled_on: '2026-04-10', N: { value_text: '72.5', grade_short: '偏低' }, P: { value_text: '6', grade_short: '偏低' }, K: null },
        { sampled_on: '2026-11-05', N: { value_text: '96', grade_short: '中等' }, P: { value_text: '4', grade_short: '缺乏' }, K: { value_text: '80', grade_short: '偏低' } },
      ],
    },
    base_fields: [
      { unit_id: fieldIds.a, name: '荔枝一区', crop_name: '荔枝', selected: true, N: { value_text: '96', grade_short: '中等' }, P: { value_text: '4', grade_short: '缺乏' }, K: { value_text: '80', grade_short: '偏低' } },
      { unit_id: fieldIds.b, name: '荔枝二区', crop_name: '荔枝', selected: false, N: { value_text: '130', grade_short: '较丰富' }, P: null, K: null },
    ],
    base_fields_more: 0,
    weather: {
      configured: true, station_name: '本地滨海基地',
      // 与后端 weather_observed.observed 同一结构：七项固定顺序，标签、单位照平台指标登记，雨量写“近 24 小时雨量”
      items: [
        { code: 'air_temp', label: '空气温度', value_text: '24.1', unit: '℃', observed_at: now(), state: 'AVAILABLE' },
        { code: 'humidity', label: '相对湿度', value_text: '76', unit: '%', observed_at: now(), state: 'AVAILABLE' },
        { code: 'pressure', label: '大气压力', value_text: '1008.6', unit: 'hPa', observed_at: now(), state: 'AVAILABLE' },
        { code: 'wind_speed', label: '风速', value_text: '3.4', unit: 'm/s', observed_at: now(), state: 'AVAILABLE' },
        { code: 'wind_dir', label: '风向', value_text: '东南', unit: null, observed_at: now(), state: 'AVAILABLE' },
        { code: 'rain_24h', label: '近 24 小时雨量', value_text: '3.2', unit: 'mm', observed_at: now(), state: 'AVAILABLE' },
        { code: 'light', label: '光照强度', value_text: null, unit: 'lux', observed_at: null, state: 'NO_DATA' },
      ],
    },
    alerts: {
      items: [
        { alert_id: fieldIds.alert, organization_id: pondIds.organization, unit_id: unit, station_id: pondIds.base, base_name: '本地滨海基地', pond_code: 'F1', pond_name: '荔枝一区', location_label: '荔枝一区', show_base_name: false, alert_type: 'METRIC_LOW', kind: 'SOIL', handling: 'NONE', display_state: 'ACTIVE', type_label: '土壤湿度偏低', metric_code: 41302, metric_label: '土壤湿度', severity: 'WARNING', status: 'ACTIVE', value: '12', unit: '%', threshold_text: '低于设置下限', title: '土壤湿度偏低', message: '土壤湿度低于设置下限', triggered_at: now(), observed_at: now(), recovered_at: null, notification_generation: 1, muted: false, test_only: false, source_type: 'DEVICE' },
        { alert_id: fieldIds.weatherAlert, organization_id: pondIds.organization, unit_id: null, station_id: pondIds.base, base_name: '本地滨海基地', pond_code: null, pond_name: null, location_label: '本地滨海基地', show_base_name: false, alert_type: 'WEATHER', kind: 'WEATHER', handling: 'NONE', display_state: 'ACTIVE', type_label: '暴雨预警', metric_code: null, metric_label: null, severity: 'WARNING', status: 'ACTIVE', value: null, unit: null, threshold_text: null, title: '暴雨预警', message: '未来 24 小时有暴雨', triggered_at: now(), observed_at: null, recovered_at: null, notification_generation: 1, muted: false, test_only: false, source_type: 'WEATHER' },
      ],
      has_more: false, module_status: 'OK',
    },
    module_status: { readings: 'OK', nutrients: 'OK', alerts: 'OK', weather: 'OK' },
    read_only: true,
  }
}

/** 空地块：没装探头、没化验、基地没配气象站。 */
export function emptyFieldSnapshotFixture(unit = fieldIds.a) {
  const full = fieldSnapshotFixture(unit)
  return {
    ...full,
    readings: full.readings.map(item => ({ ...item, value_text: null, observed_at: null, state: 'NO_DATA' })),
    nutrients: { available: false, items: [] },
    base_fields: [{ unit_id: unit, name: '荔枝一区', crop_name: null, selected: true, N: null, P: null, K: null }],
    weather: { configured: false, station_name: '本地滨海基地', items: [] },
    alerts: { items: [], has_more: false, module_status: 'OK' },
  }
}
