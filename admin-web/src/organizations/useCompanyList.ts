// 公司名单一次读全（几十到上百家），搜索、筛选、排序、翻页都在网页里做。
// 接口不返回开通时间，只能按开通时间排：就按这个顺序读，用先后次序代替时间。
import { useEffect, useState } from 'react'
import { adminApi } from '../api'
import { uiError } from '../uiError'

export interface ListedCompany {
  organization_id: string; name: string; status: string; version: number; credit_subject_ref?: string; source_type?: string; business_type?: string
  management_summary: { permission_owners: { user_id: string; display_name: string; identity_kind: string }[]; active_member_count: number; station_count: number; public_join_enabled: boolean }
}
interface CompanyPage { items: ListedCompany[]; next_cursor: string | null; has_more: boolean }

const count = (value: unknown) => Number.isSafeInteger(value) && Number(value) >= 0
const complete = (row: ListedCompany) => {
  const summary = row?.management_summary
  return Boolean(summary) && typeof row.organization_id === 'string' && typeof row.name === 'string' && Number.isSafeInteger(row.version) && row.version >= 1
    && Array.isArray(summary.permission_owners) && summary.permission_owners.every(person => person && typeof person.user_id === 'string' && typeof person.display_name === 'string')
    && typeof summary.public_join_enabled === 'boolean' && count(summary.active_member_count) && count(summary.station_count)
}

async function readAll(signal: AbortSignal) {
  const found = new Map<string, ListedCompany>()
  let cursor = ''
  for (;;) {
    const query = new URLSearchParams({ management_summary: 'true', sort: 'created_at', limit: '200' })
    if (cursor) query.set('cursor', cursor)
    const page = await adminApi.read<CompanyPage>('/organizations?' + query, signal)
    // 少一页、缺一项都算没读到，不拿半份名单当全部
    if (!Array.isArray(page?.items) || typeof page.has_more !== 'boolean' || (page.has_more && (!page.next_cursor || page.next_cursor === cursor)) || !page.items.every(complete)) throw new Error('公司管理概况未完整读取。')
    for (const row of page.items) found.set(row.organization_id, row)
    if (!page.has_more) return [...found.values()]
    cursor = page.next_cursor!
  }
}

/** revision、authorizationFrame 变了就重读；权限变了旧名单立即收回。 */
export function useCompanyList(enabled: boolean, revision: unknown, authorizationFrame: string) {
  const [held, setHeld] = useState<{ frame: string; items: ListedCompany[] } | null>(null)
  const [error, setError] = useState(''), [denied, setDenied] = useState(false), [loading, setLoading] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!enabled || adminApi.mode !== 'api') return
    const abort = new AbortController()
    setError(''); setLoading(true)
    readAll(abort.signal).then(items => {
      if (abort.signal.aborted) return
      setDenied(false); setHeld({ frame: authorizationFrame, items })
    }).catch(reason => {
      if (abort.signal.aborted) return
      if ([401, 403].includes(Number((reason as { status?: unknown } | null)?.status))) setDenied(true)
      setHeld(null); setError(uiError(reason, '公司概况暂未读取，请重试。'))
    }).finally(() => { if (!abort.signal.aborted) setLoading(false) })
    return () => abort.abort()
  }, [enabled, revision, authorizationFrame, attempt])
  return { items: enabled && held?.frame === authorizationFrame ? held.items : null, denied, error, loading, reload: () => setAttempt(value => value + 1) }
}
