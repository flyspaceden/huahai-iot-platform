// 顶栏左侧“当前上下文”用的公司名目录与当前公司。
// 公司名来自各页面已经读到的资料（农事页面的“我的公司”列表、侧栏红点读的公司、管理快照里的公司），
// 顶栏自己不额外发请求；当前公司 = 地址栏 company_id，农事页面切换公司时（FARM_COMPANY_EVENT）同步更新。
import { useEffect, useState, useSyncExternalStore } from 'react'
import type { AdminPage } from './AdminSidebar'

const names = new Map<string, string>()
let version = 0
const listeners = new Set<() => void>()

/** 记住读到的公司名（同一公司后读到的覆盖先读到的）。 */
export function rememberCompanyNames(items: ReadonlyArray<{ organization_id?: unknown; id?: unknown; name?: unknown }>) {
  let changed = false
  for (const item of items) {
    const id = typeof item.organization_id === 'string' ? item.organization_id : typeof item.id === 'string' ? item.id : ''
    const name = typeof item.name === 'string' ? item.name.trim() : ''
    if (!id || !name || names.get(id) === name) continue
    names.set(id, name)
    changed = true
  }
  if (!changed) return
  version += 1
  for (const listener of listeners) listener()
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } }
const snapshot = () => version

/** 已知公司名（只读）；有新公司名时组件重新渲染。 */
export function useCompanyNames(): ReadonlyMap<string, string> {
  useSyncExternalStore(subscribe, snapshot, snapshot)
  return names
}

/** 与 useFarmCompany 中的 FARM_COMPANY_EVENT 同名（这里不引用 pondBoard，避免外壳首屏带上页面代码）。 */
const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'
const urlCompany = () => new URLSearchParams(window.location.search).get('company_id') ?? ''

/** 当前公司：地址栏 company_id；农事页面切换公司、浏览器前进后退时更新。 */
export function useCurrentCompanyId(page: AdminPage): string {
  const [company, setCompany] = useState(urlCompany)
  // 切页时页面可能改写了地址栏，重新读一次
  useEffect(() => setCompany(urlCompany()), [page])
  useEffect(() => {
    const switched = (event: Event) => { const id = (event as CustomEvent<unknown>).detail; setCompany(typeof id === 'string' ? id : urlCompany()) }
    const sync = () => setCompany(urlCompany())
    window.addEventListener(FARM_COMPANY_EVENT, switched)
    window.addEventListener('popstate', sync)
    return () => { window.removeEventListener(FARM_COMPANY_EVENT, switched); window.removeEventListener('popstate', sync) }
  }, [])
  return company
}

/** 平台全局页面：顶栏显示“平台管理”。 */
export const PLATFORM_CONTEXT = '平台管理'
export const platformPages: readonly AdminPage[] = ['identity', 'organizations', 'health', 'audit', 'recovery', 'approvals', 'permissions']
/** 公司级新页面（与 AdminSidebar 的 farmSidePages 相同；这里不引用侧栏模块，页面代码不必带上侧栏样式）。 */
export const companyPages: readonly AdminPage[] = ['farm', 'ponds', 'devices', 'people', 'alerts', 'alert-settings']

export interface TopbarContextInput {
  page: AdminPage
  /** 地址栏 / 农事页面当前选中的公司。 */
  companyId?: string
  /** 基地页“按公司查看基地”（stations?company_id=）时按公司页处理。 */
  companyBases?: boolean
  /** 基地级旧页面的当前基地。 */
  station?: { organizationId?: string; organization?: string } | null
  names: ReadonlyMap<string, string>
  /** 非超管且只属一家公司时，这家公司的编号。 */
  soleCompanyId?: string
}

/**
 * 顶栏左侧文字：
 * - 非超管且只属一家公司 → 始终该公司名；
 * - 平台全局页面 → “平台管理”；
 * - 公司级新页面（地址栏带 company_id） → 该公司名；
 * - 基地级旧页面 → 当前基地所属公司名；
 * - 尚未选公司或公司名未知 → “平台管理”。
 */
export function topbarContextName({ page, companyId, companyBases, station, names: known, soleCompanyId }: TopbarContextInput): string {
  const stationCompany = station ? (station.organizationId && known.get(station.organizationId)) || station.organization?.trim() || '' : ''
  if (soleCompanyId) {
    const sole = known.get(soleCompanyId) || (station?.organizationId === soleCompanyId ? stationCompany : '')
    if (sole) return sole
  }
  if (platformPages.includes(page)) return PLATFORM_CONTEXT
  if (companyPages.includes(page) || companyBases) return (companyId && known.get(companyId)) || PLATFORM_CONTEXT
  return stationCompany || PLATFORM_CONTEXT
}

/** 非超管账号只属一家公司时返回这家公司的编号（看功能权限里的公司列表，没有时看管理快照里的公司）。 */
export function soleCompanyOf(roles: readonly string[], access?: { organization_id?: string; organization_permissions?: ReadonlyArray<{ organization_id: string }> }, organizations?: ReadonlyArray<{ id: string }>): string | undefined {
  if (roles.includes('PLATFORM_SUPER_ADMIN')) return undefined
  const fromAccess = new Set((access?.organization_permissions ?? []).map(item => item.organization_id).filter(Boolean))
  if (!fromAccess.size && access?.organization_id) fromAccess.add(access.organization_id)
  if (fromAccess.size) return fromAccess.size === 1 ? [...fromAccess][0] : undefined
  return organizations?.length === 1 ? organizations[0].id : undefined
}
