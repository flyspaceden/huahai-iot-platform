// 按公司取数的页面外框：公司由顶栏选，这里统一处理读取中、读不到、没有公司，并在换公司时重新挂载页面。
import { Fragment, type ReactNode } from 'react'
import { CompanyIdContext, useMyCompanies, useSelectedCompanyId } from './companySelection'
import { EmptyState, ErrorState, Loading } from './design'

export default function CompanyScope({ children }: { children: ReactNode }) {
  const { state, companies, reload } = useMyCompanies()
  const selected = useSelectedCompanyId()
  if (state === 'loading') return <Loading label="正在读取公司…" />
  if (state === 'failed') return <ErrorState title="公司没有读取成功" onRetry={reload} />
  if (!companies.length) return <EmptyState title="还没有加入任何公司" />
  // 不属于自己的公司不认；外壳随后会换成可用的公司
  const id = companies.some(company => company.organization_id === selected) ? selected : ''
  if (!id) return <Loading label="正在读取公司…" />
  return <CompanyIdContext.Provider value={id}><Fragment key={id}>{children}</Fragment></CompanyIdContext.Provider>
}
