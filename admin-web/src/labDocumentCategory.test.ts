import { groupScreenDocuments, guessCategory, isExpired, titleFromFilename, unitOptionLabel, unitScopeLabel } from './labDocumentCategory'

it('按文件名猜分类：先资质后检测，都不中为其他', () => {
  expect(guessCategory('营业执照.pdf')).toBe('QUALIFICATION')
  expect(guessCategory('2026水质检测报告.pdf')).toBe('LAB_REPORT')
  expect(guessCategory('资质荣誉.pdf')).toBe('QUALIFICATION')
  expect(guessCategory('合同.pdf')).toBe('OTHER')
})

it('默认标题去掉最后一个扩展名，有效期当天仍有效', () => {
  expect(titleFromFilename('资质荣誉.pdf')).toBe('资质荣誉')
  expect(titleFromFilename('a.b.pdf')).toBe('a.b')
  expect(isExpired('2026-11-28', '2026-11-29')).toBe(true)
  expect(isExpired('2026-11-29', '2026-11-29')).toBe(false)
  expect(isExpired(null, '2026-11-29')).toBe(false)
})

it('大屏分组：资质→检测→其他，组内公司→基地→本塘、同层新的在前，空组不返回', () => {
  const row = (id: string, category: 'QUALIFICATION' | 'LAB_REPORT' | 'OTHER', scope_level: 'COMPANY' | 'STATION' | 'UNIT', created_at: string) => ({ id, category, scope_level, created_at })
  const groups = groupScreenDocuments([
    row('r1', 'LAB_REPORT', 'UNIT', '2026-11-01T00:00:00Z'),
    row('q-unit', 'QUALIFICATION', 'UNIT', '2026-11-05T00:00:00Z'),
    row('q-old', 'QUALIFICATION', 'COMPANY', '2026-10-01T00:00:00Z'),
    row('q-new', 'QUALIFICATION', 'COMPANY', '2026-11-02T00:00:00Z'),
    row('q-station', 'QUALIFICATION', 'STATION', '2026-11-09T00:00:00Z'),
  ])
  expect(groups.map(group => group.category)).toEqual(['QUALIFICATION', 'LAB_REPORT'])
  expect(groups[0].items.map(item => item.id)).toEqual(['q-new', 'q-old', 'q-station', 'q-unit'])
})

it('单元级资料的归属标签按关联单元类型：全地块写地块，混合写塘口和地块，不知道类型保持原文字', () => {
  const units = [{ unit_id: 'p', unit_type: 'POND' }, { unit_id: 'f', unit_type: 'FIELD' }, { unit_id: 'x' }]
  expect(unitScopeLabel(['f'], units, '本塘')).toBe('地块')
  expect(unitScopeLabel(['p'], units, '本塘')).toBe('本塘')
  expect(unitScopeLabel(['p', 'f'], units, '本塘')).toBe('塘口和地块')
  expect(unitScopeLabel(['f', 'x'], units, '本塘')).toBe('本塘')
  expect(unitScopeLabel(['gone'], units, '本塘')).toBe('本塘')
  expect(unitScopeLabel([], units, '本塘')).toBe('本塘')
  expect(unitOptionLabel({ unit_type: 'FIELD', base_name: '东平', name: '荔枝一区' })).toBe('地块 · 东平 / 荔枝一区')
  expect(unitOptionLabel({ base_name: '东平', name: '1 号塘' })).toBe('东平 / 1 号塘')
})
