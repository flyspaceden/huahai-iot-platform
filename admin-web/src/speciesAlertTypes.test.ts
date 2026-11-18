import { validSpeciesCatalog } from './speciesAlertTypes'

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
