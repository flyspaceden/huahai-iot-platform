// 顶栏选公司：我的公司列表（每次登录读一次）、当前公司（地址栏 company_id）、切换与“没保存先问”。
// 选公司的顺序：地址栏 → 本用户上次用的 → 第一家。
import { createContext, useEffect, useLayoutEffect, useMemo, useSyncExternalStore } from 'react'
import { adminApi } from './api'
import { rememberCompanyNames, rememberMyCompanies } from './companyContext'

export type MyCompany = { organization_id: string; name: string }
type CompanyList = { state: 'idle' | 'loading' | 'ready' | 'failed'; companies: readonly MyCompany[] }

/** 与 useFarmCompany 中的 FARM_COMPANY_EVENT 同名（这里不引用 pondBoard，避免外壳首屏带上页面代码）。 */
export const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'
/** 属于某一家公司的地址栏参数：换公司时去掉。 */
const COMPANY_SCOPED_KEYS = ['base_id', 'station_id', 'unit_id', 'gateway_id', 'device_id', 'people_member_id', 'quality-report', 'device_station', 'device_pond', 'install', 'replace', 'order_id', 'old_disposition', 'sensor_bus', 'sensor_address', 'check', 'act', 'template', 'device_view', 'q']

/** 分页读全“我的公司”，读不全就报错，不把一部分当成全部（农事接口按需动态加载，不进外壳首屏）。 */
async function loadMyCompanies() {
  const { FarmClient } = await import('./api/farm')
  const client = new FarmClient()
  const found = new Map<string, MyCompany>(), cursors = new Set<string>()
  let cursor = ''
  for (let page = 0; page < 100; page += 1) {
    const query = new URLSearchParams({ limit: '200' })
    if (cursor) query.set('cursor', cursor)
    const result = await client.request<{ items: MyCompany[]; has_more: boolean; next_cursor: string | null }>('/me/companies?' + query)
    if (!Array.isArray(result?.items) || typeof result.has_more !== 'boolean' || result.items.some(item => !item || typeof item.organization_id !== 'string' || !item.organization_id || typeof item.name !== 'string')) throw new Error('公司列表响应不完整')
    for (const item of result.items) found.set(item.organization_id, item)
    if (found.size > 10000) throw new Error('公司列表过多')
    if (!result.has_more) return [...found.values()]
    if (typeof result.next_cursor !== 'string' || !result.next_cursor || cursors.has(result.next_cursor)) throw new Error('公司列表分页未完成')
    cursor = result.next_cursor
    cursors.add(cursor)
  }
  throw new Error('公司列表分页过多')
}

const idle: CompanyList = { state: 'idle', companies: [] }
let list: CompanyList = idle
let ticket = 0
const listeners = new Set<() => void>()
const publish = (next: CompanyList) => { list = next; for (const listener of listeners) listener() }
const subscribeList = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } }

function load() {
  const mine = ++ticket
  // 重新读取时保留已有列表，页面不闪回“读取中”
  if (list.state !== 'ready') publish({ state: 'loading', companies: [] })
  void loadMyCompanies().then(companies => {
    if (mine !== ticket) return
    rememberMyCompanies(companies)
    publish({ state: 'ready', companies })
  }, () => { if (mine === ticket && list.state !== 'ready') publish({ state: 'failed', companies: [] }) })
}

/** 我的公司（平台人员返回全部公司）。读不到不自动重试，由 reload 重读。 */
export function useMyCompanies(): { state: 'loading' | 'ready' | 'failed'; companies: readonly MyCompany[]; reload: () => void } {
  const { state, companies } = useSyncExternalStore(subscribeList, () => list)
  const online = adminApi.mode === 'api'
  useEffect(() => { if (online && list.state === 'idle') load() }, [online, state])
  return { state: !online ? 'ready' : state === 'idle' ? 'loading' : state, companies, reload: reloadMyCompanies }
}
/** 公司有增减或改名后重读。 */
export function reloadMyCompanies() { if (adminApi.mode === 'api') load() }

/** 页面读到的公司名比列表新（如刚改过名）：顶栏跟着换。 */
export function noteCompanyName(id: string, name: string) {
  if (!name) return
  rememberCompanyNames([{ organization_id: id, name }])
  if (list.companies.some(company => company.organization_id === id && company.name !== name))
    publish({ ...list, companies: list.companies.map(company => company.organization_id === id ? { ...company, name } : company) })
}

export function pickCompany(companies: readonly MyCompany[], requested: string, remembered: string | null): string {
  const mine = (id: string | null) => companies.find(company => company.organization_id === id)?.organization_id
  return mine(requested) ?? mine(remembered) ?? companies[0]?.organization_id ?? ''
}

const storageKey = (userId?: string) => `huahai.admin.company.${userId ?? 'anonymous'}`
export function rememberedCompany(userId?: string): string | null {
  try { return window.localStorage.getItem(storageKey(userId)) } catch { return null }
}
function rememberCompany(userId: string | undefined, id: string) {
  try { window.localStorage.setItem(storageKey(userId), id) } catch { /* 本机存储不可用时只是下次不记住。 */ }
}

const urlCompany = () => new URLSearchParams(window.location.search).get('company_id') ?? ''
const subscribeUrl = (listener: () => void) => {
  window.addEventListener(FARM_COMPANY_EVENT, listener)
  window.addEventListener('popstate', listener)
  return () => { window.removeEventListener(FARM_COMPANY_EVENT, listener); window.removeEventListener('popstate', listener) }
}
/** 当前公司：地址栏 company_id；顶栏切换、页面自己报出公司、浏览器前进后退时更新。 */
export function useSelectedCompanyId(): string { return useSyncExternalStore(subscribeUrl, urlCompany) }

function writeCompany(id: string, drop: readonly string[] = []) {
  const q = new URLSearchParams(window.location.search)
  for (const key of drop) q.delete(key)
  q.set('company_id', id)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
  // 侧栏红点与顶栏一起切到这家公司
  window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: id }))
}

const unsaved = new Set<object>()
/** 有没保存内容的那一页的地址：浏览器后退时地址已经变了，选“留下”要换回来。 */
let keptAddress = ''
/** 页面有没保存的内容时登记：切公司、点菜单、浏览器后退、退出登录、关标签页前先问。 */
export function useUnsavedGuard(dirty: boolean): void {
  useEffect(() => {
    if (!dirty) return
    const token = {}, warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    unsaved.add(token)
    window.addEventListener('beforeunload', warn)
    return () => { unsaved.delete(token); window.removeEventListener('beforeunload', warn) }
  }, [dirty])
  useEffect(() => { if (dirty) keptAddress = window.location.pathname + window.location.search + window.location.hash })
}

/** 有没保存的内容先问；action：要做的事。 */
export const confirmLeave = (action = '离开'): boolean => !unsaved.size || window.confirm(`还有没保存的内容，确定${action}吗？`)

/**
 * 浏览器前进后退：先问，选“留下”就把地址换回来，别的监听都收不到这次变化。必须最先登记：浏览器按登记的先后执行，捕获阶段抢不了先。
 * 页面自己换页也发 popstate，那种不是浏览器发的（isTrusted 为 false），不问。
 */
export function holdBack(event: PopStateEvent): void {
  if (!event.isTrusted || confirmLeave()) return
  event.stopImmediatePropagation()
  // 后退后再补一条，正好和后退前一样
  window.history.pushState(null, '', keptAddress)
}

/** 切公司：有没保存的先问，取消返回 false。 */
export function switchCompany(id: string, userId?: string): boolean {
  if (!id) return false
  if (id === urlCompany()) return true
  if (!confirmLeave('切换公司')) return false
  // 只记成员公司：下次打开农事页面时要能用
  if (list.state !== 'ready' || list.companies.some(company => company.organization_id === id)) rememberCompany(userId, id)
  writeCompany(id, COMPANY_SCOPED_KEYS)
  return true
}

/**
 * 外壳用：定下当前公司并写回地址栏。
 * hold：这个页面现在不自动选（平台页面、等页面自己报出公司、管理数据还没读到）。
 * stationCompany：地址栏只有基地、没有公司时，那个基地所属的公司。
 * stationCompanies：按基地取数的页面传入有基地可看的公司；不是成员的也能选，但不记成“上次用的”。
 * pending：公司还没定下来（含公司列表还在读），先不显示按公司取数的内容；options：顶栏可选的公司，读不到时为空。
 */
export function useCompanyChoice({ hold, stationCompany, stationCompanies, userId }: { hold: boolean; stationCompany?: string; stationCompanies?: readonly MyCompany[]; userId?: string }): { companyId: string; pending: boolean; options: readonly MyCompany[] } {
  const { state, companies } = useMyCompanies()
  const url = useSelectedCompanyId()
  const options = useMemo(() => state !== 'ready' ? [] : [...companies, ...(stationCompanies ?? []).filter(extra => !companies.some(company => company.organization_id === extra.organization_id))], [state, companies, stationCompanies])
  const listed = options.length > 0
  const mine = (id?: string) => Boolean(id) && (!listed || options.some(company => company.organization_id === id))
  const companyId = mine(url) ? url : !url && mine(stationCompany) ? stationCompany! : hold || !listed ? '' : pickCompany(options, '', rememberedCompany(userId))
  const write = listed && !hold && Boolean(companyId) && companyId !== url
  // 换掉不能用的公司时，属于它的参数一并去掉；别人转来的盒子链接留着盒子编号，由盒子页说明看不到，不悄悄落到列表
  useLayoutEffect(() => {
    if (!write) return
    const boxPage = new URLSearchParams(window.location.search).get('workspace') === 'device'
    writeCompany(companyId, !url ? [] : boxPage ? COMPANY_SCOPED_KEYS.filter(key => key !== 'device_id') : COMPANY_SCOPED_KEYS)
  }, [write, companyId, url])
  const member = companies.some(company => company.organization_id === companyId)
  useEffect(() => { if (member) rememberCompany(userId, companyId) }, [member, companyId, userId])
  return { companyId, options, pending: !hold && (write || state === 'loading') }
}

/** 当前公司编号；没有包在 CompanyScope 里时为空字符串。 */
export const CompanyIdContext = createContext('')

/** 登出、换账号：丢掉上一个账号的公司列表（还在读的结果也作废）。 */
export function resetCompanySelection(): void {
  ticket += 1
  list = idle
  unsaved.clear()
}
