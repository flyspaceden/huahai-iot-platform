// 职责与权限清单的纯计算（改动摘要、能做 / 不能做）和线性图标。
import type { PermissionCatalog, PermissionItem, RoleCode, Tier } from './roles.api'

/** 13 个类别的线性图标（24×24 描边路径，按接口返回的 icon 键）。 */
const categoryIcons: Record<string, string> = {
  eye: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  notebook: 'M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4',
  fish: 'M5 21V4h11l-2 4 2 4H5',
  check: 'M9 6h11M9 12h11M9 18h11M4 6l1 1 2-2M4 12l1 1 2-2M4 18l1 1 2-2',
  bell: 'M6 16v-5a6 6 0 1 1 12 0v5l2 2H4l2-2zM10 20a2 2 0 0 0 4 0',
  report: 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3',
  warehouse: 'M3 7l9-4 9 4v10l-9 4-9-4V7zM3 7l9 4 9-4M12 11v10',
  pond: 'M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2V6zM9 4v14M15 6v14',
  settings: 'M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M14 4v4M8 10v4M16 16v4',
  device: 'M7 7h10v10H7zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4',
  tool: 'M15 4a5 5 0 0 0-4 7l-7 7 2 2 7-7a5 5 0 0 0 7-4l-3 1-2-2 1-3z',
  screen: 'M3 4h18v12H3zM8 20h8M12 16v4M7 12l3-3 3 2 4-4',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3zM9 12l2 2 4-4',
}
/** 8 个职责的线性图标。 */
const roleIcons: Record<RoleCode, string> = {
  COMPANY_ADMIN: 'M3 19h18M4 19 3 8l5 4 4-7 4 7 5-4-1 11',
  MANAGER: 'M4 21V6l8-3 8 3v15M9 21v-5h6v5M8 9h2M14 9h2M8 13h2M14 13h2',
  TECHNICIAN: 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M7.5 15h9',
  FARMER: 'M2.5 12c3-5 9-6.5 14-2l4.5-3v10l-4.5-3c-5 4.5-11 3-14-2ZM8 11.5h.01',
  WAREHOUSE: 'M3 7l9-4 9 4v10l-9 4-9-4V7zM3 7l9 4 9-4M12 11v10',
  EQUIPMENT: 'M15 4a5 5 0 0 0-4 7l-7 7 2 2 7-7a5 5 0 0 0 7-4l-3 1-2-2 1-3z',
  OBSERVER: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  SCREEN_VIEWER: 'M3 4h18v12H3zM8 20h8M12 16v4',
}

export function LineIcon({ path, size = 20, className }: { path: string; size?: number; className?: string }) {
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={path} />
    </svg>
  )
}
export const CategoryIcon = ({ icon, size }: { icon: string; size?: number }) => <LineIcon path={categoryIcons[icon] ?? categoryIcons.check} size={size} />
export const RoleIcon = ({ code, size }: { code: string; size?: number }) => <LineIcon path={roleIcons[code as RoleCode] ?? roleIcons.FARMER} size={size} />

/** 去掉括号里的补充说明，用在摘要里：“放苗（含期初建账）”→“放苗”。 */
export const shortLabel = (label: string) => label.replace(/（[^）]*）/g, '').trim()

export function itemsIn(catalog: PermissionCatalog, category: number, tier?: Tier): PermissionItem[] {
  return catalog.items.filter(item => item.category === category && (!tier || item.tier === tier))
}
export const tierCount = (catalog: PermissionCatalog, tier: Tier) => catalog.items.filter(item => item.tier === tier).length

/** 两组项的差异（按清单顺序）：added = 新有的，removed = 去掉的。 */
export function diffItems(catalog: PermissionCatalog, before: ReadonlySet<string>, after: ReadonlySet<string>) {
  const added: PermissionItem[] = [], removed: PermissionItem[] = []
  for (const item of catalog.items) {
    if (after.has(item.key) && !before.has(item.key)) added.push(item)
    else if (!after.has(item.key) && before.has(item.key)) removed.push(item)
  }
  return { added, removed }
}
export const sameSet = (a: ReadonlySet<string>, b: ReadonlySet<string>) => a.size === b.size && [...a].every(key => b.has(key))
export const labels = (items: PermissionItem[]) => items.map(item => shortLabel(item.label)).join('、')

/** 选职责时的两行大白话：能做哪些（不含“查看”）、哪几类完全不能做。 */
export function roleSummary(catalog: PermissionCatalog, roleCode: string, keys: readonly string[]): { can: string; cannot: string } {
  if (roleCode === 'COMPANY_ADMIN') return { can: '本公司全部功能，包括管人', cannot: '无' }
  const owned = new Set(keys)
  const doing = catalog.items.filter(item => item.category !== 1 && owned.has(item.key))
  const viewing = catalog.items.filter(item => item.category === 1 && owned.has(item.key))
  // 每类轮流取一项，让“能做”一眼覆盖到各类（场长：喂料、放苗、每日确认……）
  const queues = catalog.categories.map(category => doing.filter(item => item.category === category.id)).filter(queue => queue.length)
  const picked: PermissionItem[] = []
  for (let round = 0; picked.length < 6 && queues.some(queue => queue.length > round); round += 1) {
    for (const queue of queues) if (queue[round] && picked.length < 6) picked.push(queue[round])
  }
  const shown = picked.map(item => shortLabel(item.label))
  const can = doing.length
    ? `${shown.join('、')}${doing.length > shown.length ? ` 等 ${doing.length} 项` : ''}${viewing.length ? '，以及查看' : ''}`
    : viewing.length ? `只看：${viewing.slice(0, 4).map(item => shortLabel(item.label).replace(/^看/, '')).join('、')}${viewing.length > 4 ? ' 等' : ''}` : '无'
  const empty = catalog.categories.filter(category => category.id !== 1 && !itemsIn(catalog, category.id).some(item => owned.has(item.key)))
  const cannot = [...empty.slice(0, 4).map(category => shortLabel(category.name)), ...(roleCode === 'MANAGER' ? [] : ['管人'])]
  return { can, cannot: cannot.join('、') || '无' }
}
