// 新版页面共用：按当前公司切换上下文、读取公司基础资料。公司由顶栏选（CompanyIdContext，没有时取地址栏）；
// 本地演练没有顶栏，自己读公司列表，用地址栏的公司或第一家。
import { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import { orderPlaces } from '../farmPlaces'
import type { FarmBootstrap, FarmOrganization, FarmPage } from '../farmTypes'
import { CompanyIdContext, noteCompanyName, useSelectedCompanyId } from '../companySelection'
import { plainError } from './api'

/** 农事页面进入公司后派发（detail = organization_id），侧栏红点据此立即切到这家公司。 */
export const FARM_COMPANY_EVENT = 'huahai-farm-company-changed'
const announce = (id: string) => window.dispatchEvent(new CustomEvent(FARM_COMPANY_EVENT, { detail: id }))

async function localCompany(client: FarmClient) {
  const query = new URLSearchParams(window.location.search)
  const profile = query.get('profile')
  await client.localSession(profile === 'farmer' || profile === 'reviewer' ? profile : 'admin')
  const { items } = await client.request<FarmPage<FarmOrganization>>('/me/companies?limit=200')
  const id = (items.find(item => item.organization_id === query.get('company_id')) ?? items[0])?.organization_id
  if (!id) throw new Error('还没有加入任何公司')
  return id
}

export function useFarmCompany(local = false) {
  const client = useMemo(() => new FarmClient(local), [local])
  const scoped = useContext(CompanyIdContext)
  const selected = useSelectedCompanyId()
  const companyId = local ? '' : scoped || selected
  const [loaded, setLoaded] = useState<{ org: string; bootstrap: FarmBootstrap } | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  /** 没读到时的“重试”：公司资料从头再读，页面跟着重读自己的内容。 */
  const reload = useCallback(() => setAttempt(value => value + 1), [])

  useEffect(() => {
    // 卸载或换公司后，上一家迟到的结果作废：不写页面、不派发事件
    let live = true
    setLoaded(null)
    setError('')
    if (!local && !companyId) return
    void (async () => {
      try {
        const id = local ? await localCompany(client) : companyId
        if (!live) return
        await client.companyContext(id)
        if (!live) return
        const bootstrap = await client.request<FarmBootstrap>(client.organizationPath(id, '/bootstrap'))
        if (!live) return
        setLoaded({ org: id, bootstrap: orderPlaces(bootstrap) })
        noteCompanyName(id, bootstrap.organization?.name ?? '')
        announce(id)
      } catch (reason) {
        if (!live) return
        setError(plainError(reason, '这家公司的资料没有读取成功。'))
        // 没进成这家公司：通知侧栏红点不再显示上一家公司
        announce('')
      }
    })()
    return () => { live = false }
  }, [client, local, companyId, attempt])

  // 刚换公司的那一次渲染里，不把上一家的资料当成这家的
  const current = loaded && (local || loaded.org === companyId) ? loaded : null
  const org = current?.org ?? ''
  const bootstrap = current?.bootstrap ?? null
  const permissions = useMemo(() => new Set(bootstrap?.member.permissions ?? []), [bootstrap])
  return { client, org, bootstrap, error, setError, reload, permissions }
}
