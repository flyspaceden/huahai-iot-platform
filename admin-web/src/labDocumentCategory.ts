// 资料分类与归属：后台检测资料页、大屏资料共用的常量与纯函数。
export type LabCategory = 'QUALIFICATION' | 'LAB_REPORT' | 'OTHER'
export type LabScope = 'COMPANY' | 'STATION' | 'UNIT'

export const LAB_CATEGORIES: LabCategory[] = ['QUALIFICATION', 'LAB_REPORT', 'OTHER']
export const LAB_SCOPES: LabScope[] = ['COMPANY', 'STATION', 'UNIT']
export const CATEGORY_LABELS: Record<LabCategory, string> = { QUALIFICATION: '资质证照', LAB_REPORT: '检测报告', OTHER: '其他资料' }
export const SCOPE_LABELS: Record<LabScope, string> = { COMPANY: '公司', STATION: '基地', UNIT: '本塘' }

const QUALIFICATION_WORDS = ['执照', '许可', '证书', '资质', '荣誉', '合格证', '养殖证', '登记证']
const LAB_REPORT_WORDS = ['检测', '检验', '报告', '化验', '水质', '药残']

export const isLabCategory = (value: unknown): value is LabCategory => LAB_CATEGORIES.includes(value as LabCategory)
export const isLabScope = (value: unknown): value is LabScope => LAB_SCOPES.includes(value as LabScope)
/** 旧资料没有分类/归属：按检测报告、本塘处理。 */
export const labCategoryOf = (row: { category?: unknown } | null | undefined): LabCategory => isLabCategory(row?.category) ? row.category : 'LAB_REPORT'
export const labScopeOf = (row: { scope_level?: unknown } | null | undefined): LabScope => isLabScope(row?.scope_level) ? row.scope_level : 'UNIT'

/** 单元类型的叫法：资料可以挂塘口和地块；其他类型不在可选目录里。 */
export const UNIT_TYPE_WORDS: Record<string, string> = { POND: '塘口', FIELD: '地块' }

/** 下拉 / 多选里的单元名称：带类型前缀（“塘口 · 东平 / 1 号塘”）；不知道类型时不加。 */
export function unitOptionLabel(item: { unit_type?: string; base_name: string; name: string }): string {
  const word = item.unit_type ? UNIT_TYPE_WORDS[item.unit_type] : undefined
  return (word ? word + ' · ' : '') + item.base_name + ' / ' + item.name
}

/** 批次选项：系统编的批次号是一长串，光看它分不清，写上品种、在哪口塘、哪天开始，搜塘名也找得到。 */
export function batchOptionLabel(batch: { batch_code: string; species_name: string | null; unit_ids: string[]; start_date: string | null; status: string }, units: Array<{ unit_id: string; name: string }>): string {
  const names = units.filter(unit => batch.unit_ids.includes(unit.unit_id)).map(unit => unit.name), code = String(batch.batch_code || '')
  return [batch.species_name || '品种未填写', names.length > 3 ? names.slice(0, 3).join('、') + '等 ' + names.length + ' 口' : names.join('、'), batch.start_date?.slice(0, 10),
    code && '批次 ' + (code.startsWith('FARM-') ? code.slice(-8) : code), batch.status === 'COMPLETED' ? '已结束' : ''].filter(Boolean).join(' / ')
}

/** 单元级资料的归属标签：全是地块写“地块”，全是塘口保持原文字，两种都有写“塘口和地块”；有不知道类型的单元时保持原文字。 */
export function unitScopeLabel(unitIds: readonly string[] | null | undefined, units: ReadonlyArray<{ unit_id: string; unit_type?: string }>, original: string): string {
  const types = (unitIds ?? []).map(id => units.find(item => item.unit_id === id)?.unit_type)
  if (!types.length || types.some(type => type !== 'POND' && type !== 'FIELD')) return original
  if (types.every(type => type === 'FIELD')) return '地块'
  return types.some(type => type === 'FIELD') ? '塘口和地块' : original
}

/** 按文件名猜分类：先资质、后检测，都不中为其他。 */
export function guessCategory(filename: string): LabCategory {
  const name = String(filename || '')
  if (QUALIFICATION_WORDS.some(word => name.includes(word))) return 'QUALIFICATION'
  if (LAB_REPORT_WORDS.some(word => name.includes(word))) return 'LAB_REPORT'
  return 'OTHER'
}

/** 默认标题：去掉最后一个扩展名。 */
export function titleFromFilename(filename: string): string {
  const name = String(filename || '').trim()
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(0, dot) : name
}

/** 今天的日期（Asia/Shanghai，YYYY-MM-DD）。 */
export function shanghaiToday(now: Date = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(now)
}

/** 有效期已过：当天日期晚于有效期（有效期当天仍有效）。 */
export function isExpired(validUntil: string | null, today: string): boolean {
  return Boolean(validUntil) && today > String(validUntil)
}

/** 大屏分组：资质证照 → 检测报告 → 其他资料；组内 公司 → 基地 → 本塘，同层新的在前；空组不返回。 */
export function groupScreenDocuments<T extends { category: LabCategory; scope_level: LabScope; created_at: string }>(rows: T[]): { category: LabCategory; items: T[] }[] {
  const scopeRank = (scope: LabScope) => LAB_SCOPES.indexOf(scope)
  return LAB_CATEGORIES.map(category => ({
    category,
    items: rows.filter(row => row.category === category).map((row, index) => ({ row, index })).sort((a, b) => scopeRank(a.row.scope_level) - scopeRank(b.row.scope_level) || (a.row.created_at < b.row.created_at ? 1 : a.row.created_at > b.row.created_at ? -1 : a.index - b.index)).map(item => item.row),
  })).filter(group => group.items.length > 0)
}
