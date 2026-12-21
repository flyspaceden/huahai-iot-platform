// 顶栏左侧“当前上下文”用的公司名目录与当前公司。
// 公司名来自各页面已经读到的资料（农事页面的“我的公司”列表、侧栏红点读的公司、管理快照里的公司）；
// 当前公司与“我的公司”列表见 companySelection.ts。登出/换账号时清空（resetCompanyNames）。
import { useSyncExternalStore } from 'react'
import type { AdminPage } from './AdminSidebar'
import { isOpaqueIdentifier } from './identifierText'

const names = new Map<string, string>()
let version = 0
const listeners = new Set<() => void>()
const notify = () => { version += 1; for (const listener of listeners) listener() }

/** 记住读到的公司名（同一公司后读到的覆盖先读到的）；名称为空或是原始编号时不记。 */
export function rememberCompanyNames(items: ReadonlyArray<{ organization_id?: unknown; id?: unknown; name?: unknown }>) {
  let changed = false
  for (const item of items) {
    const id = typeof item.organization_id === 'string' ? item.organization_id : typeof item.id === 'string' ? item.id : ''
    const name = typeof item.name === 'string' ? item.name.trim() : ''
    if (!id || !name || name === id || isOpaqueIdentifier(name) || names.get(id) === name) continue
    names.set(id, name)
    changed = true
  }
  if (changed) notify()
}

/** 本会话读到的“我的公司”编号：只有一家时，公司用户在任何页面都显示这家公司。 */
let mineIds: string[] = []
/** 记住“我的公司”（由 companySelection 每次登录读一次）。 */
export function rememberMyCompanies(items: ReadonlyArray<{ organization_id: string; name: string }>) {
  mineIds = items.map(item => item.organization_id).filter(Boolean)
  rememberCompanyNames(items)
}

/** 登出、会话结束、换账号：清空公司名与“我的公司”，下一个账号不会看到上一个账号的公司名。 */
export function resetCompanyNames() {
  names.clear()
  mineIds = []
  notify()
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } }
const snapshot = () => version

/** 已知公司名（只读）；有新公司名或读取状态变化时组件重新渲染。 */
export function useCompanyNames(): ReadonlyMap<string, string> {
  useSyncExternalStore(subscribe, snapshot, snapshot)
  return names
}

/** 平台全局页面：平台管理员在这些页面上看到“全部公司”，不能选公司。 */
export const PLATFORM_CONTEXT = '全部公司'
export const platformPages: readonly AdminPage[] = ['organizations', 'health', 'audit', 'recovery', 'approvals', 'roles', 'platform-settings', 'insurers', 'crops', 'billing', 'stock', 'probe-models', 'app-versions', 'access-check']
/** 按公司取数的页面（AdminSidebar 的 farmSidePages，加上基地、加盒子、加探头、加气象站；这里不引用侧栏模块，页面代码不必带上侧栏样式）。 */
export const companyPages: readonly AdminPage[] = ['farm', 'stations', 'ponds', 'devices', 'device', 'add-box', 'add-probe', 'add-weather', 'people', 'company-settings', 'ai-membership', 'alerts', 'alert-settings']

/** 是否平台管理员（只有平台管理员会看到“全部公司”）。 */
export const isPlatformAdmin = (roles: readonly string[]) => roles.includes('PLATFORM_SUPER_ADMIN')

export interface TopbarContextInput {
  page: AdminPage
  /** 只有平台管理员在平台页面会看到“全部公司”；取不到公司名时返回空字符串（顶栏显示中性占位）。 */
  platformAdmin: boolean
  /** 地址栏 / 农事页面当前选中的公司。 */
  companyId?: string
  /** 基地级旧页面的当前基地。 */
  station?: { organizationId?: string; organization?: string } | null
  names: ReadonlyMap<string, string>
  /** 非超管且只属一家公司时，这家公司的编号。 */
  soleCompanyId?: string
  /** 非平台管理员可访问的公司编号：只在这些公司里解析公司名（防止地址栏残留的别家 company_id 显示出名字）。 */
  allowedCompanyIds?: ReadonlySet<string>
}

/**
 * 顶栏左侧文字：
 * - 平台管理员：平台页面 → “全部公司”；公司级页面 → 选中的公司；基地级页面 → 基地所属公司，没有基地时用选中的公司；取不到 → 空字符串。
 * - 其他账号（永不显示“全部公司”）：只属一家公司 → 始终该公司名；否则公司级页面用地址栏公司、基地级页面用基地所属公司，
 *   再退回任一已知公司；都取不到 → 空字符串（顶栏显示中性占位）。
 * - 公司名永远不是原始编号：基地上的公司名等于公司编号或像 UUID 时忽略。
 */
export function topbarContextName(input: TopbarContextInput): string {
  return topbarCompany(input).name
}

/**
 * 顶栏当前上下文：显示的文字（name，规则见 topbarContextName）和这段文字对应的公司编号（id）。
 * “全部公司”、中性占位、或只知道基地上的公司名而没有编号时 id 为空字符串。
 * 顶栏下的 AI 额度细线按这个 id 取数，保证细线和顶栏公司名永远是同一家。
 */
export function topbarCompany({ page, platformAdmin, companyId, station, names: known, soleCompanyId, allowedCompanyIds }: TopbarContextInput): { id: string; name: string } {
  const none = { id: '', name: '' }
  const byId = (id?: string) => {
    if (!id || (!platformAdmin && allowedCompanyIds && allowedCompanyIds.size && !allowedCompanyIds.has(id))) return none
    const name = known.get(id)
    return name && name !== id && !isOpaqueIdentifier(name) ? { id, name } : none
  }
  const stationLabel = station?.organization?.trim() ?? ''
  const stationCompany = () => {
    if (!station) return none
    const named = byId(station.organizationId)
    if (named.name) return named
    return stationLabel && stationLabel !== station.organizationId && !isOpaqueIdentifier(stationLabel) && (platformAdmin || !allowedCompanyIds?.size || !station.organizationId || allowedCompanyIds.has(station.organizationId))
      ? { id: station.organizationId ?? '', name: stationLabel } : none
  }
  const companyPage = companyPages.includes(page)
  const first = (...candidates: Array<() => { id: string; name: string }>) => {
    for (const candidate of candidates) { const value = candidate(); if (value.name) return value }
    return none
  }
  if (!platformAdmin) {
    const onlyMine = mineIds.length === 1 ? mineIds[0] : undefined
    return first(() => byId(soleCompanyId ?? onlyMine), () => companyPage ? byId(companyId) : stationCompany(), () => byId(companyId), stationCompany, () => byId(onlyMine))
  }
  if (platformPages.includes(page)) return { id: '', name: PLATFORM_CONTEXT }
  return companyPage ? byId(companyId) : first(stationCompany, () => byId(companyId))
}

/** 非平台管理员可访问的公司编号（功能权限里的公司列表；没有时看管理快照里的公司）。 */
export function accessibleCompanyIds(access?: { organization_id?: string; organization_permissions?: ReadonlyArray<{ organization_id: string }> }, organizations?: ReadonlyArray<{ id: string }>): Set<string> {
  const ids = new Set((access?.organization_permissions ?? []).map(item => item.organization_id).filter(Boolean))
  if (!ids.size && access?.organization_id) ids.add(access.organization_id)
  if (!ids.size) for (const item of organizations ?? []) if (item.id) ids.add(item.id)
  return ids
}

/** 非超管账号只属一家公司时返回这家公司的编号。 */
export function soleCompanyOf(roles: readonly string[], access?: { organization_id?: string; organization_permissions?: ReadonlyArray<{ organization_id: string }> }, organizations?: ReadonlyArray<{ id: string }>): string | undefined {
  if (isPlatformAdmin(roles)) return undefined
  const ids = accessibleCompanyIds(access, organizations)
  return ids.size === 1 ? [...ids][0] : undefined
}
