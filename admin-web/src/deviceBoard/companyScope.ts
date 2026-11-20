// 加盒子 / 加探头里定下（或改选）公司时，同步到地址栏 company_id 并通知顶栏，顶栏显示“公司：名称”。
// 事件名与 useFarmCompany 的 FARM_COMPANY_EVENT、companyContext.useCurrentCompanyId 监听的相同。
const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'

export function announceCompany(organizationId: string) {
  if (!organizationId) return
  const q = new URLSearchParams(window.location.search)
  if (q.get('company_id') === organizationId) return
  q.set('company_id', organizationId)
  window.history.replaceState(window.history.state, '', window.location.pathname + '?' + q + window.location.hash)
  window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: organizationId }))
}
