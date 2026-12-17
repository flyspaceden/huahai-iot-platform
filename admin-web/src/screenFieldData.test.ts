import { expect, it } from 'vitest'
import { fieldSensing, nutrientConclusion, parseScreenFieldSnapshot, type NutrientItem } from './screenFieldData'
import { catalogWith, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'

const GRADES: Record<string, number> = { 丰富: 1, 较丰富: 2, 中等: 3, 偏低: 4, 缺乏: 5, 极缺: 6 }
const LEVEL = ['', '一级', '二级', '三级', '四级', '五级', '六级']
function items(n: string | null, p: string | null, k: string | null): NutrientItem[] {
  return ([['N', '氮', n], ['P', '磷', p], ['K', '钾', k]] as const).map(([code, element, grade]) => ({
    code, element, name: element, unit: 'mg/kg', value_text: grade ? '1' : null,
    grade: grade ? GRADES[grade] : null, grade_label: grade ? LEVEL[GRADES[grade]] + grade : null,
  }))
}

it('结论句按氮磷钾顺序合并相同分级', () => {
  expect(nutrientConclusion(items('中等', '中等', '中等'))).toBe('氮、磷、钾都在中等水平。')
  expect(nutrientConclusion(items('偏低', '偏低', '偏低'))).toBe('氮、磷、钾都偏低。')
  expect(nutrientConclusion(items('中等', '缺乏', '偏低'))).toBe('氮中等，磷缺乏，钾偏低。')
  expect(nutrientConclusion(items('较丰富', '丰富', '丰富'))).toBe('氮较丰富，磷、钾丰富。')
  expect(nutrientConclusion(items('中等', '中等', null))).toBe('氮、磷都在中等水平，钾这次没有化验。')
})

it('地块快照核对单元和授权范围', () => {
  const catalog = catalogWith(['POND', 'FIELD'])
  const parsed = parseScreenFieldSnapshot(fieldSnapshotFixture(), catalog, fieldIds.a)
  expect(parsed.readings).toHaveLength(4)
  expect(parsed.alerts.items).toHaveLength(2)
  expect(() => parseScreenFieldSnapshot(fieldSnapshotFixture(), catalog, fieldIds.b)).toThrow('SCREEN_POND_RESPONSE_INVALID')
  expect(() => parseScreenFieldSnapshot({ ...fieldSnapshotFixture(), scope_fingerprint: 'b'.repeat(64) }, catalog, fieldIds.a)).toThrow('SCREEN_POND_SCOPE_CHANGED')
  // 后端修完后的新状态：读数被白名单排除、气象未发布
  const gated = { ...fieldSnapshotFixture(), readings: fieldSnapshotFixture().readings.map(item => ({ ...item, value_text: null, observed_at: null, state: 'NOT_PUBLISHED' })), weather: { configured: true, items: [] }, module_status: { readings: 'OK', weather: 'NOT_PUBLISHED', nutrients: 'OK', alerts: 'OK' } }
  expect(parseScreenFieldSnapshot(gated, catalog, fieldIds.a).module_status.weather).toBe('NOT_PUBLISHED')
})

it('感知能力页的观测带上气象站的二氧化碳', () => {
  const full = fieldSnapshotFixture()
  const co2 = { code: 'co2', label: '二氧化碳', value_text: '757', unit: 'ppm', observed_at: new Date().toISOString(), state: 'AVAILABLE' as const }
  const field = parseScreenFieldSnapshot({ ...full, weather: { ...full.weather, items: [...full.weather.items, co2] } }, catalogWith(['POND', 'FIELD']), fieldIds.a)
  expect(fieldSensing(field).observations.find(item => item.metric_code === 41107)).toMatchObject({ metric_name: '二氧化碳', value_text: '757', unit: 'ppm' })
})
