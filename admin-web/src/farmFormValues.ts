export function templateFieldRows(value: string) {
  const rows = value.split('\n').map(line => line.trim()).filter(Boolean), keys = new Set<string>()
  if (rows.length > 100) throw new Error('模板最多100个字段。')
  return rows.map((line, index) => {
    const cells = line.split(/[,，]/).map(part => part.trim()), [key, label, value_type, unit, required] = cells
    if (cells.length !== 5 || !/^[a-zA-Z][a-zA-Z0-9_]{0,63}$/.test(key) || !label || label.length > 200 || !['STRING', 'NUMBER', 'BOOLEAN', 'DATE'].includes(value_type) || unit.length > 30 || !['是', '否'].includes(required)) throw new Error(`第${index + 1}行请填写5列：英文编号,标签,STRING／NUMBER／BOOLEAN／DATE,单位,是／否。编号须以字母开头，最多64字符。`)
    if (keys.has(key)) throw new Error(`第${index + 1}行字段编号“${key}”重复。`)
    keys.add(key)
    return { key, label, value_type, unit: unit || null, required: required === '是' }
  })
}

export function preserveTemplateFormulas(rows: ReturnType<typeof templateFieldRows>, previous: Array<Record<string, unknown>>) {
  for (const field of previous) if (field.compute && !rows.some(row => row.key === field.key)) throw new Error('含公式的字段不能通过高级文本编辑删除，请在公司公式设置中先处理。')
  return rows.map(row => {
    const existing = previous.find(field => field.key === row.key)
    if (existing?.compute && row.value_type !== 'NUMBER') throw new Error('含公式的字段必须保持数字类型，请先在公司公式设置中移除公式。')
    return { ...existing, ...row }
  })
}
