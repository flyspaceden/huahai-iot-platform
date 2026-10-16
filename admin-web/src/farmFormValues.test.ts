import { preserveTemplateFormulas, templateFieldRows } from './farmFormValues'
it('高级字段表完整验证列数、必填值、编号和重复项，空单位仍有效', () => {
  expect(templateFieldRows('ph,酸碱度,NUMBER,,是')).toEqual([{ key: 'ph', label: '酸碱度', value_type: 'NUMBER', unit: null, required: true }])
  expect(() => templateFieldRows('ph,酸碱度,NUMBER,,true')).toThrow('第1行')
  expect(() => templateFieldRows('ph,酸碱度,NUMBER,,是,ignored')).toThrow('第1行')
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
