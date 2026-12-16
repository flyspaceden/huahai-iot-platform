// 加盒子 / 加探头的公司范围：
// - 后台里公司由顶栏定（CompanyIdContext），顶栏要先知道哪些公司有能加设备的基地（useOnboardingCompanies）；
//   以下两条是没有顶栏可选公司的地方（独立接入页、本地样张）用的：
// - 定下（或改选）公司时同步到地址栏 company_id 并通知顶栏，顶栏显示“公司：名称”；
// - 公司下拉与顶栏要的公司名：直接打开这两页时缓存里可能还没有（平台管理员不一定是这些公司的成员，
//   “我的公司”覆盖不到），缺的按后台公司详情（/organizations/{id}，按访问权限返回）补读，永不显示编号片段。
import { useEffect, useMemo, useState } from 'react'
import { adminApi } from '../api'
import { readOnboardingStations, readStationOptions } from '../api/http'
import { rememberCompanyNames, useCompanyNames } from '../companyContext'
import { useMyCompanies, useSelectedCompanyId, type MyCompany } from '../companySelection'
import type { FunctionAccess } from '../functionPermissions'

// 事件名与 useFarmCompany 的 FARM_COMPANY_EVENT、companySelection.useSelectedCompanyId 监听的相同
const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'

export function announceCompany(organizationId: string) {
  if (!organizationId) return
  const q = new URLSearchParams(window.location.search)
  if (q.get('company_id') === organizationId) return
  q.set('company_id', organizationId)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
  window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: organizationId }))
}

const NONE: readonly string[] = []
/**
 * 外壳用：能加盒子（或加探头）的基地属于哪些公司、地址栏的基地属于哪家，让顶栏和页面认同一家。
 * 只有后台范围、不是成员的公司也在里面。地址栏已经是自己的公司时不等基地读完，读到后只补上其余公司。operation 为空时不读；读不到时只按“我的公司”选。
 */
export function useOnboardingCompanies(access: FunctionAccess | undefined, operation: 'gateway:create' | 'sensor:create' | null): { pending: boolean; companies: readonly MyCompany[]; stationCompany?: string } {
  const [read, setRead] = useState<{ operation: string; owners: ReadonlyMap<string, string> } | null>(null)
  useEffect(() => {
    if (!operation || adminApi.mode !== 'api') return
    let live = true
    const done = (owners: ReadonlyMap<string, string>) => { if (live) setRead({ operation, owners }) }
    readOnboardingStations(access, operation)
      .then(rows => done(new Map(rows.flatMap(row => typeof row.station_id === 'string' && typeof row.organization_id === 'string' && row.organization_id ? [[row.station_id, row.organization_id] as const] : []))), () => done(new Map()))
    return () => { live = false }
  }, [access, operation])
  const { state, companies: mine } = useMyCompanies()
  const urlCompany = useSelectedCompanyId()
  const owners = operation && read?.operation === operation ? read.owners : undefined
  // 成员公司的名字已经有了，只补读其余的
  const others = useMemo(() => state === 'ready' && owners ? [...new Set(owners.values())].filter(id => !mine.some(company => company.organization_id === id)) : NONE, [state, owners, mine])
  const label = useCompanyLabels(others)
  const stationId = new URLSearchParams(window.location.search).get('station_id')
  return {
    pending: Boolean(operation) && adminApi.mode === 'api' && (state === 'loading' || !owners && !mine.some(company => company.organization_id === urlCompany)),
    companies: others.map(id => ({ organization_id: id, name: label(id) })),
    stationCompany: stationId ? owners?.get(stationId) : undefined,
  }
}

/** 基地页用：地址栏只有 station_id、没有公司时，读出那个基地属于哪家。读不到就按平常的规则选公司。 */
export function useStationCompany(active: boolean): { pending: boolean; companyId?: string } {
  const [read, setRead] = useState<{ stationId: string; companyId?: string } | null>(null)
  const query = new URLSearchParams(window.location.search)
  const stationId = active && adminApi.mode === 'api' && !query.get('company_id') ? query.get('station_id') ?? '' : ''
  useEffect(() => {
    if (!stationId) return
    const controller = new AbortController()
    const done = (companyId?: string) => { if (!controller.signal.aborted) setRead({ stationId, companyId }) }
    // 已停用的基地也要找得到
    readStationOptions('station:read', controller.signal, true).then(rows => {
      const owner = rows.find(row => row.station_id === stationId)?.organization_id
      done(typeof owner === 'string' ? owner : undefined)
    }, () => done())
    return () => controller.abort()
  }, [stationId])
  const found = stationId && read?.stationId === stationId ? read : null
  return { pending: Boolean(stationId) && !found, companyId: found?.companyId }
}

/** 去掉地址栏里与当前范围对不上的参数（如没有有效基地时残留的 unit_id）。 */
export function dropParams(keys: readonly string[]) {
  const q = new URLSearchParams(window.location.search)
  if (!keys.some(key => q.has(key))) return
  for (const key of keys) q.delete(key)
  window.history.replaceState(window.history.state, '', window.location.pathname + (q.size ? '?' + q : '') + window.location.hash)
}

/** 这些公司的显示名：缓存里没有的补读；读的时候显示“正在读取公司名…”，读不到显示“公司名暂未读取（第 N 家）”。 */
export function useCompanyLabels(ids: readonly string[]): (id: string) => string {
  const names = useCompanyNames()
  const [failed, setFailed] = useState<ReadonlySet<string>>(new Set())
  const key = [...ids].sort().join(',')
  useEffect(() => {
    const missing = ids.filter(id => id && !names.has(id))
    if (!missing.length || adminApi.mode !== 'api') return
    let live = true
    void Promise.allSettled(missing.map(id => adminApi.read<{ organization_id?: string; name?: string }>('/organizations/' + encodeURIComponent(id))))
      .then(results => {
        if (!live) return
        const found = results.flatMap((result, i) => (result.status === 'fulfilled' && typeof result.value?.name === 'string' && result.value.name.trim() ? [{ organization_id: missing[i], name: result.value.name }] : []))
        rememberCompanyNames(found)
        setFailed(new Set(missing.filter(id => !found.some(item => item.organization_id === id) && !names.has(id))))
      })
    return () => { live = false }
    // ids 以排序后的 key 比较
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return id => names.get(id) ?? (failed.has(id) ? `公司名暂未读取（第 ${ids.indexOf(id) + 1} 家）` : '正在读取公司名…')
}
