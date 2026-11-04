import { preserveTemplateFormulas, templateFieldRows, templateSections, templateFieldTypeText } from './farmFormValues'
it.each([['文本', 'STRING'], ['数字', 'NUMBER'], ['是或否', 'BOOLEAN'], ['日期', 'DATE']])('模板类型显示%s，兼容旧英文输入但提交值仍为%s', (label, type) => {
  const expected = [{ key: 'custom_key', label: '公司自定义字段', value_type: type, unit: null, required: false }]
  expect(templateFieldRows(`custom_key,公司自定义字段,${label},,否`)).toEqual(expected)
  expect(templateFieldRows(`custom_key,公司自定义字段,${type},,否`)).toEqual(expected)
  expect(templateFieldTypeText(type)).toBe(label)
})
it('模板类型不接受对象原型名，也不向用户暴露未知类型代码', () => {
  expect(() => templateFieldRows('custom_key,字段,constructor,,否')).toThrow('第1行')
  expect(templateFieldTypeText('NEW_TYPE')).toBe('类型待核对')
})
it('高级字段表完整验证列数、必填值、编号和重复项，空单位仍有效', () => {
  expect(templateFieldRows('ph,酸碱度,NUMBER,,是')).toEqual([{ key: 'ph', label: '酸碱度', value_type: 'NUMBER', unit: null, required: true }])
  expect(() => templateFieldRows('ph,酸碱度,NUMBER,,true')).toThrow('第1行')
  expect(() => templateFieldRows('ph,酸碱度,NUMBER,,是,group,extra')).toThrow('第1行')
  expect(() => templateFieldRows('1ph,酸碱度,NUMBER,,是')).toThrow('第1行')
  expect(() => templateFieldRows('ph,酸碱度,NUMBER,,是\nph,酸度,NUMBER,,否')).toThrow('重复')
})
it('普通模板五列编辑保留公式和适用事件，不能无声删除公式字段或改变类型', () => {
  const compute = { expression: 'n * 2', scope: 'RECORD', inputs: [{ name: 'n', source: 'EXTRA_VALUE', field_key: 'manual' }], precision: 2 }
  const fields = [{ key: 'ref', label: '参考', value_type: 'NUMBER', event_types: ['FEED'], compute }]
  expect(preserveTemplateFormulas(templateFieldRows('ref,参考量,NUMBER,公斤,否'), fields)[0]).toMatchObject({ label: '参考量', compute, event_types: ['FEED'] })
  expect(() => preserveTemplateFormulas([], fields)).toThrow('公司公式设置')
  expect(() => preserveTemplateFormulas(templateFieldRows('ref,参考,STRING,,否'), fields)).toThrow('数字类型')
})

it('分组按显式顺序维护，字段六列可归组或清空，旧五列编辑保留原分组', () => {
  const fields = [{ key: 'ph', section: '水质', event_types: ['OBSERVATION'] }]
  expect(preserveTemplateFormulas(templateFieldRows('ph,pH,NUMBER,,否'), fields)[0]).toMatchObject({ section: '水质' })
  const changed = preserveTemplateFormulas(templateFieldRows('ph,pH,NUMBER,,否,现场'), fields)
  expect(templateSections('现场\n水质', changed)).toEqual(['现场', '水质'])
  expect(() => templateSections('水质', changed)).toThrow('分组不存在')
  expect(() => templateSections('水质\n水质', changed)).toThrow('唯一')
  expect(preserveTemplateFormulas(templateFieldRows('ph,pH,NUMBER,,否,'), fields)[0].section).toBeNull()
})
