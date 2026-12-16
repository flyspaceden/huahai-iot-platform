// 加盒子 / 加探头的公司范围：
// - 定下（或改选）公司时同步到地址栏 company_id 并通知顶栏，顶栏显示“公司：名称”；
// - 公司下拉与顶栏要的公司名：直接打开这两页时缓存里可能还没有（平台管理员不一定是这些公司的成员，
//   “我的公司”覆盖不到），缺的按后台公司详情（/organizations/{id}，按访问权限返回）补读，永不显示编号片段。
import { useEffect, useState } from 'react'
import { adminApi } from '../api'
import { rememberCompanyNames, useCompanyNames } from '../companyContext'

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
