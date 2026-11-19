// 新版页面共用：读取我能进入的公司、切换公司上下文、读取公司基础资料。
import { useCallback, useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import type { FarmBootstrap, FarmOrganization, FarmPage } from '../farmTypes'
import { plainError } from './api'
import { rememberCompanyNames } from '../companyContext'

async function loadCompanies(client: FarmClient) {
  const companies: FarmOrganization[] = []
  let cursor = ''
  for (let page = 0; page < 20; page += 1) {
    const query = new URLSearchParams({ limit: '200' })
    if (cursor) query.set('cursor', cursor)
    const result = await client.request<FarmPage<FarmOrganization>>('/me/companies?' + query)
    companies.push(...result.items)
    if (!result.has_more || !result.next_cursor) break
    cursor = result.next_cursor
  }
  return companies
}

/** 农事页面选定公司后派发（detail = organization_id），侧栏红点据此立即切到这家公司。 */
export const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'

export function useFarmCompany(local = false) {
  const client = useMemo(() => new FarmClient(local), [local])
  const [companies, setCompanies] = useState<FarmOrganization[] | null>(null)
  const [org, setOrg] = useState('')
  const [bootstrap, setBootstrap] = useState<FarmBootstrap | null>(null)
  const [error, setError] = useState('')

  const choose = useCallback(async (id: string) => {
    setOrg('')
    setBootstrap(null)
    setError('')
    if (!id) return
    try {
      await client.companyContext(id)
      const data = await client.request<FarmBootstrap>(client.organizationPath(id, '/bootstrap'))
      setBootstrap(data)
      setOrg(id)
      const url = new URL(window.location.href)
      url.searchParams.set('company_id', id)
      window.history.replaceState(window.history.state, '', url.pathname + url.search)
      window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: id }))
    } catch (reason) {
      setError(plainError(reason, '这家公司的资料没有读取成功。'))
      // 没进成这家公司：通知顶栏与侧栏红点不再显示上一家公司
      window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: '' }))
    }
  }, [client])

  useEffect(() => {
    const profile = new URLSearchParams(window.location.search).get('profile')
    const session = local
      ? client.localSession(profile === 'farmer' || profile === 'reviewer' ? profile : 'admin')
      : Promise.resolve(null)
    session.then(() => loadCompanies(client))
      .then(list => {
        setCompanies(list)
        rememberCompanyNames(list) // 顶栏显示当前公司名
        const requested = new URLSearchParams(window.location.search).get('company_id')
        const initial = list.find(c => c.organization_id === requested) ?? (list.length === 1 ? list[0] : undefined)
        if (initial) void choose(initial.organization_id)
      })
      .catch(reason => setError(plainError(reason, '公司列表没有读取成功，请刷新页面。')))
  }, [client, local, choose])

  const permissions = useMemo(() => new Set(bootstrap?.member.permissions ?? []), [bootstrap])
  return { client, companies, org, bootstrap, error, setError, choose, permissions }
}
