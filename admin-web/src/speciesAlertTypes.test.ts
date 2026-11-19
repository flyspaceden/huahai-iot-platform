import { compareAlertBounds, validAlertBound, validSpeciesCatalog } from './speciesAlertTypes'

const unit = { unit_id: 'pond', station_id: 'base', name: '旧塘', base_name: '基地' }
const catalog = { version: 0, standards: [], species_options: [], metric_options: [], permissions: { can_manage_standards: false, can_manage_species: false } }

it.each([undefined, null, '', '34', '旧编号'])('塘号%s不阻断阶段目录的其它有效资料', code => {
  expect(validSpeciesCatalog({ ...catalog, unit_options: [{ ...unit, ...(code === undefined ? {} : { code }) }] })).toBe(true)
})

it.each([0, true, {}, []])('塘号非字符串%s仍拒绝整份目录', code => {
  expect(validSpeciesCatalog({ ...catalog, unit_options: [{ ...unit, code }] })).toBe(false)
})

it('可选塘号不放宽必需身份字段或重复塘校验', () => {
  for (const key of ['unit_id', 'station_id', 'name', 'base_name']) {
    const broken: Record<string, unknown> = { ...unit }
    delete broken[key]
    expect(validSpeciesCatalog({ ...catalog, unit_options: [broken] })).toBe(false)
  }
  expect(validSpeciesCatalog({ ...catalog, unit_options: [unit, unit] })).toBe(false)
})

// 原在 SpeciesAlertStandards.test.tsx（随旧鱼种标准页下线），纯函数仍被保留模块使用，测试移到这里。
it('保护边界按精确十进制比较与校验，不能把不同低位数当同一回执', () => {
  expect(compareAlertBounds('999999999999999999.000000000001', '999999999999999999.000000000002')).toBe(-1)
  expect(compareAlertBounds('-0.000000000001', '0')).toBe(-1); expect(compareAlertBounds('6.0', '6')).toBe(0)
  expect(validAlertBound('1e3')).toBe(false); expect(validAlertBound(' 4 ')).toBe(false)
})
