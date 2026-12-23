// 公司大屏选中地块时的快照（第 5 期“数据约定 B”）：核对授权范围、整理成画面要用的结构；结论句纯函数。
// 地块快照和塘口快照走同一个接口（…/ponds/{unit_id}/snapshot），后端按单元类型分流；这里只认地块结构。
import type { ObservedItem } from './insurerScreen/insurerScreen.api'
import type { PondAlert } from './pondAlertTypes'
import { screenPondFrame, type ScreenPondCatalog, type ScreenPondFrame } from './screenPondData'
import { screenPondUuid } from './screenPondSelection'

type Row = Record<string, unknown>
/** 30 分钟内 AVAILABLE；30 分钟到 6 小时 STALE；更久或没有 NO_DATA；被大屏指标白名单排除 NOT_PUBLISHED。 */
export type FieldReadingState = 'AVAILABLE' | 'STALE' | 'NO_DATA' | 'NOT_PUBLISHED'
export type FieldReading = { code: number; label: string; value_text: string | null; unit: string | null; observed_at: string | null; state: FieldReadingState }
export type NutrientItem = { code: 'N' | 'P' | 'K'; element: string; name: string; value_text: string | null; unit: string | null; grade: number | null; grade_label: string | null; range_text?: string | null }
export type FieldNutrients = { available: boolean; sampled_on?: string | null; institution?: string | null; document_id?: string | null; version?: number | null; stale?: boolean; basis?: string | null; items: NutrientItem[]; trend?: NutrientSample[] }
export type BaseFieldValue = { value_text: string; grade_short: string } | null
/** 一次化验的三项；大屏没开趋势栏目或没有带日期的化验时，快照里的 trend 是空的。 */
export type NutrientSample = { sampled_on: string; N: BaseFieldValue; P: BaseFieldValue; K: BaseFieldValue }
export type BaseFieldRow = { unit_id: string; name: string; crop_name: string | null; selected: boolean; N: BaseFieldValue; P: BaseFieldValue; K: BaseFieldValue }
export type FieldWeather = { configured: boolean; station_name?: string | null; items: ObservedItem[]; error?: boolean }
/** 预警项与塘口快照的预警项同一结构；基地天气预警不挂单元（unit_id 为空）。 */
export type FieldAlerts = { items: PondAlert[]; has_more: boolean; module_status: string }
export type ScreenFieldSnapshot = ScreenPondFrame & {
  unit_id: string; unit_type: 'FIELD'; name: string; station_name: string | null; crop: { code?: string; name: string } | null; as_of: string
  readings: FieldReading[]; nutrients: FieldNutrients; base_fields: BaseFieldRow[]; base_fields_more: number
  weather: FieldWeather; alerts: FieldAlerts; module_status: Record<string, string>
}

const row = (value: unknown): value is Row => !!value && typeof value === 'object' && !Array.isArray(value)
const instant = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value))
const optionalText = (value: unknown) => value === null || value === undefined || typeof value === 'string'
const invalid = (): never => { throw new Error('SCREEN_POND_RESPONSE_INVALID') }
const READING_STATES = ['AVAILABLE', 'STALE', 'NO_DATA', 'NOT_PUBLISHED']
export const NUTRIENT_CODES = ['N', 'P', 'K'] as const
export type NutrientCode = typeof NUTRIENT_CODES[number]

function reading(value: unknown): value is FieldReading {
  return row(value) && Number.isInteger(value.code) && typeof value.label === 'string' && optionalText(value.value_text) && optionalText(value.unit) &&
    (value.observed_at === null || value.observed_at === undefined || instant(value.observed_at)) && READING_STATES.includes(String(value.state)) &&
    // AVAILABLE / STALE 必须带数值；其余状态画面上不显示数值
    (value.state !== 'AVAILABLE' && value.state !== 'STALE' || typeof value.value_text === 'string')
}
function nutrientItem(value: unknown): value is NutrientItem {
  return row(value) && NUTRIENT_CODES.includes(value.code as 'N') && typeof value.element === 'string' && typeof value.name === 'string' && optionalText(value.value_text) && optionalText(value.unit) &&
    (value.grade === null || value.grade === undefined || Number.isInteger(value.grade) && Number(value.grade) >= 1 && Number(value.grade) <= 6) && optionalText(value.grade_label) && optionalText(value.range_text)
}
const baseValue = (value: unknown) => value === null || value === undefined || row(value) && typeof value.value_text === 'string' && typeof value.grade_short === 'string'
function baseField(value: unknown): value is BaseFieldRow {
  return row(value) && screenPondUuid(value.unit_id) && typeof value.name === 'string' && optionalText(value.crop_name) && typeof value.selected === 'boolean' && NUTRIENT_CODES.every(code => baseValue(value[code]))
}
function nutrientSample(value: unknown): value is NutrientSample {
  return row(value) && typeof value.sampled_on === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value.sampled_on) && instant(value.sampled_on) && NUTRIENT_CODES.every(code => baseValue(value[code]))
}
function observedItem(value: unknown): value is ObservedItem {
  return row(value) && typeof value.code === 'string' && typeof value.label === 'string' && optionalText(value.value_text) && optionalText(value.unit) && ['AVAILABLE', 'STALE', 'NO_DATA'].includes(String(value.state))
}

/** 地块快照：先核对授权范围（与目录指纹等不一致时抛 SCREEN_POND_SCOPE_CHANGED），再核对结构；不合格抛 SCREEN_POND_RESPONSE_INVALID。 */
export function parseScreenFieldSnapshot(raw: unknown, catalog: ScreenPondCatalog, unitId: string): ScreenFieldSnapshot {
  screenPondFrame(raw, catalog.station_id, catalog)
  const data = raw as Row
  if (data.unit_id !== unitId || data.unit_type !== 'FIELD' || typeof data.name !== 'string' || !optionalText(data.station_name) || !instant(data.as_of)) return invalid()
  if (data.crop !== null && data.crop !== undefined && !(row(data.crop) && typeof data.crop.name === 'string')) return invalid()
  if (!Array.isArray(data.readings) || data.readings.length > 20 || !data.readings.every(reading)) return invalid()
  const nutrients = data.nutrients
  if (!row(nutrients) || typeof nutrients.available !== 'boolean' || !Array.isArray(nutrients.items) || nutrients.items.length > 3 || !nutrients.items.every(nutrientItem) ||
    !optionalText(nutrients.sampled_on) || !optionalText(nutrients.institution) || !(nutrients.document_id === null || nutrients.document_id === undefined || screenPondUuid(nutrients.document_id)) ||
    !(nutrients.trend === undefined || Array.isArray(nutrients.trend) && nutrients.trend.length <= 60 && nutrients.trend.every(nutrientSample))) return invalid()
  if (!Array.isArray(data.base_fields) || data.base_fields.length > 12 || !data.base_fields.every(baseField)) return invalid()
  const more = data.base_fields_more ?? 0
  if (!Number.isSafeInteger(more) || Number(more) < 0) return invalid()
  const weather = data.weather
  if (!row(weather) || typeof weather.configured !== 'boolean' || !Array.isArray(weather.items) || weather.items.length > 20 || !weather.items.every(observedItem)) return invalid()
  const alerts = data.alerts
  if (!row(alerts) || !Array.isArray(alerts.items) || alerts.items.length > 200 || !alerts.items.every(item => row(item) && screenPondUuid(item.alert_id) && item.station_id === catalog.station_id &&
    (item.unit_id === null || item.unit_id === undefined || item.unit_id === unitId) && ['WARNING', 'CRITICAL'].includes(String(item.severity)) && instant(item.triggered_at))) return invalid()
  const status = data.module_status ?? {}
  if (!row(status) || !Object.values(status).every(value => typeof value === 'string')) return invalid()
  return {
    ...(raw as ScreenFieldSnapshot),
    base_fields_more: Number(more),
    module_status: status as Record<string, string>,
    alerts: { items: alerts.items as PondAlert[], has_more: alerts.has_more === true, module_status: typeof alerts.module_status === 'string' ? alerts.module_status : 'OK' },
  }
}

// 气象各项的项名 → 指标编码（与后端 weather_observed.ITEMS、EXTRA_ITEMS 一致），感知能力页按编码归类
const WEATHER_CODES: Record<string, number> = { air_temp: 41101, humidity: 41102, pressure: 41103, wind_speed: 41104, wind_dir: 41115, rain_24h: 41117, light: 41105, co2: 41107 }
/** 地块快照 → 感知能力页的观测：只取有数值的项（后端只给真实设备的合格读数），没有数据的不补。 */
export function fieldSensing(field: ScreenFieldSnapshot) {
  const shown = (item: { state: string; value_text: string | null }) => (item.state === 'AVAILABLE' || item.state === 'STALE') && !!item.value_text
  const observation = (code: number, item: { label: string; value_text: string | null; unit: string | null; observed_at: string | null; incomplete?: boolean }) =>
    ({ metric_code: code, metric_name: item.label, incomplete: item.incomplete, value_text: item.value_text, unit: item.unit, observed_at: item.observed_at, source_type: 'DEVICE', quality: 'GOOD' })
  return {
    observations: [
      ...field.readings.filter(shown).map(item => observation(item.code, item)),
      ...field.weather.items.filter(item => shown(item) && WEATHER_CODES[item.code]).map(item => observation(WEATHER_CODES[item.code], item)),
    ],
    // 没配气象站时就是没有数据，不说成“未加入大屏”（口径同 ScreenFieldView 的气象块）
    module_status: { metrics: field.module_status.readings, weather: field.weather.error ? 'UNAVAILABLE' : field.weather.configured ? field.module_status.weather : 'OK' },
  }
}

const SHORT: Record<number, string> = { 1: '丰富', 2: '较丰富', 3: '中等', 4: '偏低', 5: '缺乏', 6: '极缺' }
/** 分级简称：按级别给；级别缺失时去掉 grade_label 的“三级”等前缀。 */
export function gradeShort(item: Pick<NutrientItem, 'grade' | 'grade_label'>): string {
  if (item.grade && SHORT[item.grade]) return SHORT[item.grade]
  return (item.grade_label ?? '').replace(/^[一二三四五六]级/, '')
}
const ELEMENTS: Record<string, string> = { N: '氮', P: '磷', K: '钾' }

/**
 * 结论句：按氮、磷、钾顺序把相同分级的合在一起。
 * 两项以上都“中等”写“都在中等水平”，三项同一级写“都 X”，其余直接接分级；没化验的项写“这次没有化验”。
 */
export function nutrientConclusion(items: NutrientItem[]): string {
  const groups: { grade: string; elements: string[] }[] = [], missing: string[] = []
  for (const code of NUTRIENT_CODES) {
    const item = items.find(entry => entry.code === code)
    const element = item?.element || ELEMENTS[code]
    const grade = item && item.value_text !== null && item.value_text !== '' ? gradeShort(item) : ''
    if (!grade) { missing.push(element); continue }
    const group = groups.find(entry => entry.grade === grade)
    if (group) group.elements.push(element)
    else groups.push({ grade, elements: [element] })
  }
  if (!groups.length) return ''
  const parts = groups.map(({ grade, elements }) => {
    const who = elements.join('、')
    if (elements.length > 1 && grade === '中等') return `${who}都在中等水平`
    if (elements.length === 3) return `${who}都${grade}`
    return who + grade
  })
  if (missing.length) parts.push(`${missing.join('、')}这次没有化验`)
  return parts.join('，') + '。'
}
