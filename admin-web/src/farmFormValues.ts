const fieldTypes: Record<string, string> = { STRING: '文本', NUMBER: '数字', BOOLEAN: '是或否', DATE: '日期' }
const fieldTypeValues = Object.fromEntries(Object.entries(fieldTypes).flatMap(([code, label]) => [[code, code], [label, code]]))
export const templateFieldTypeText = (value: unknown) => Object.prototype.hasOwnProperty.call(fieldTypes, String(value)) ? fieldTypes[String(value)] : '类型待核对'

export function templateFieldRows(value: string) {
  const rows = value.split('\n').map(line => line.trim()).filter(Boolean), keys = new Set<string>()
  if (rows.length > 100) throw new Error('模板最多100个字段。')
  return rows.map((line, index) => {
    const cells = line.split(/[,，]/).map(part => part.trim()), [key, label, type, unit, required, section] = cells, value_type = Object.prototype.hasOwnProperty.call(fieldTypeValues, type) ? fieldTypeValues[type] : undefined
    if (![5, 6].includes(cells.length) || !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(key) || !label || label.length > 200 || !value_type || unit.length > 30 || !['是', '否'].includes(required) || (section?.length ?? 0) > 100) throw new Error(`第${index + 1}行请填写5至6列：字段编号,标签,文本／数字／是或否／日期,单位,是／否,分组（可空）。编号须以字母开头，最多64字符。`)
    if (keys.has(key)) throw new Error(`第${index + 1}行字段编号“${key}”重复。`)
    keys.add(key)
    return { key, label, value_type, unit: unit || null, required: required === '是', ...(cells.length === 6 ? { section: section || null } : {}) }
  })
}

export function templateSections(value: string, fields: Array<{ section?: unknown }>) {
  const sections = value.split('\n').map(name => name.trim()).filter(Boolean)
  if (sections.length > 30 || new Set(sections).size !== sections.length || sections.some(name => name.length > 100)) throw new Error('最多30个分组，名称须唯一且不超过100字符。')
  if (fields.some(field => field.section && !sections.includes(String(field.section)))) throw new Error('字段所属分组不存在，请先添加该分组或清空字段第6列。')
  return sections
}

export function preserveTemplateFormulas(rows: ReturnType<typeof templateFieldRows>, previous: Array<Record<string, unknown>>) {
  for (const field of previous) if (field.compute && !rows.some(row => row.key === field.key)) throw new Error('含公式的字段不能通过高级文本编辑删除，请在公司公式设置中先处理。')
  return rows.map(row => {
    const existing = previous.find(field => field.key === row.key)
    if (existing?.compute && row.value_type !== 'NUMBER') throw new Error('含公式的字段必须保持数字类型，请先在公司公式设置中移除公式。')
    return { ...existing, ...row }
  })
}
