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
