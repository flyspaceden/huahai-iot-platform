import { useCallback, useEffect, useState } from 'react'
import { ErrorState, Loading, Segmented, Table, type TableColumn } from '../design'
import { FEATURE_FALLBACK, type BillingFeature } from './billing.api'
import { DENY_TEXT, fetchWatchlist, membershipErrorText, type Watchlist } from './membership.api'

type DenyRow = Watchlist['would_deny'][number]
type ProjectionRow = Watchlist['projection'][number]
const DAYS = ['7', '14', '30'] as const

/** “观察清单”：观察档下“如果打开真拦截”会被拦的调用，和还没开通的公司“如果全部开通，上周会用掉百分之几”。 */
export default function WatchTab({ companyNames, features }: { companyNames: ReadonlyMap<string, string>; features: BillingFeature[] | null }) {
  const [days, setDays] = useState<(typeof DAYS)[number]>('7')
  const [state, setState] = useState<{ data: Watchlist | null; error: string }>({ data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  useEffect(() => {
    let alive = true
    setState({ data: null, error: '' })
    fetchWatchlist(Number(days))
      .then(data => { if (alive) setState({ data, error: '' }) })
      .catch(reason => { if (alive) setState({ data: null, error: membershipErrorText(reason) }) })
    return () => { alive = false }
  }, [days, attempt])

  const company = (id: string) => companyNames.get(id) ?? id
  const feature = (code: string) => features?.find(item => item.feature_code === code)?.name ?? FEATURE_FALLBACK[code] ?? code
  const denyColumns: TableColumn<DenyRow>[] = [
    { key: 'tenant', title: '公司', minWidth: 140, truncate: true, render: row => company(row.tenant_id) },
    { key: 'feature', title: '功能', minWidth: 140, truncate: true, render: row => feature(row.feature_code) },
    { key: 'reason', title: '原因', width: 110, render: row => DENY_TEXT[row.reason] ?? row.reason },
    { key: 'count', title: '次数', width: 90, align: 'right', render: row => (Number(row.count) || 0).toLocaleString('en-US') },
  ]
  const projectionColumns: TableColumn<ProjectionRow>[] = [
    { key: 'tenant', title: '公司', minWidth: 160, truncate: true, render: row => company(row.tenant_id) },
    { key: 'percent', title: '上周会用掉', width: 130, align: 'right', render: row => `${row.percent}%` },
  ]

  const { data, error } = state
  return (
    <div className="billing-stack">
      <div className="billing-row">
        <p className="billing-muted billing-grow">只在“观察”档记录：现在照常放行，下面是“如果打开真拦截”会被拦的调用。</p>
        <Segmented label="时间范围" value={days} onChange={value => setDays(value as (typeof DAYS)[number])}
          options={DAYS.map(value => ({ value, label: `最近 ${value} 天` }))} />
      </div>
      {!data ? (error ? <ErrorState title="观察清单读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取观察清单…" />) : (
        <>
          <Table columns={denyColumns} rows={data.would_deny} rowKey={row => `${row.tenant_id}|${row.feature_code}|${row.reason}`}
            caption={`最近 ${days} 天会被拦的调用`} emptyText="这段时间没有会被拦的调用。" />
          <section className="billing-section" aria-label="如果全部开通">
            <h2 className="billing-subtitle">如果全部开通，上周会用掉百分之几</h2>
            <p className="billing-muted">还没开通、但已经核定了塘或地块的公司：按上周的实际用量，算出全部开通后会用掉每周额度的百分之几（超过 100% 说明额度不够）。</p>
            <Table columns={projectionColumns} rows={data.projection} rowKey="tenant_id" caption="如果全部开通，上周会用掉百分之几" emptyText="没有需要估算的公司。" />
          </section>
        </>
      )}
    </div>
  )
}
