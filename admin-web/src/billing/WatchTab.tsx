import { useCallback, useEffect, useState } from 'react'
import { ErrorState, ListFrame, Loading, Segmented, Table, useListView, type TableColumn } from '../design'
import { FEATURE_FALLBACK, type BillingFeature } from './billing.api'
import { DENY_TEXT, fetchWatchlist, membershipErrorText, type Watchlist } from './membership.api'

type DenyRow = Watchlist['would_deny'][number]
type ProjectionRow = Watchlist['projection'][number]
/** 接口最多给这么多行，到顶时要说一声。 */
const CAP = 1000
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
  const deny = useListView(state.data?.would_deny, {
    id: 'billing.watch', scope: days, text: row => [company(row.tenant_id)],
    filters: {
      feature: { all: '全部功能', of: row => row.feature_code, text: feature },
      reason: { all: '全部原因', of: row => row.reason, text: code => DENY_TEXT[code] ?? code },
    },
    sorts: { tenant: { label: '公司', of: row => company(row.tenant_id) }, count: { label: '次数', of: row => Number(row.count) || 0, first: 'desc' } },
    sort: { key: 'count', dir: 'desc' },
  })
  const projection = useListView(state.data?.projection, {
    id: 'billing.projection', text: row => [company(row.tenant_id)],
    sorts: { tenant: { label: '公司', of: row => company(row.tenant_id) }, percent: { label: '上周会用掉', of: row => row.percent, first: 'desc' } },
    sort: { key: 'percent', dir: 'desc' },
  })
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
          <ListFrame list={deny} label="会被拦的调用" search="公司名" empty="这段时间没有会被拦的调用。">
            <Table columns={denyColumns} rows={deny.rows} rowKey={row => `${row.tenant_id}|${row.feature_code}|${row.reason}`} caption={`最近 ${days} 天会被拦的调用`} list={deny} />
          </ListFrame>
          {data.would_deny.length >= CAP && <p className="billing-muted">{`只列次数最多的 ${CAP} 条。`}</p>}
          <section className="billing-section" aria-label="如果全部开通">
            <h2 className="billing-subtitle">如果全部开通，上周会用掉百分之几</h2>
            <p className="billing-muted">还没开通、但已经核定了塘或地块的公司：按上周的实际用量，算出全部开通后会用掉每周额度的百分之几（超过 100% 说明额度不够）。</p>
            <ListFrame list={projection} label="公司" unit="家" search="公司名" empty="没有需要估算的公司。">
              <Table columns={projectionColumns} rows={projection.rows} rowKey="tenant_id" caption="如果全部开通，上周会用掉百分之几" list={projection} />
            </ListFrame>
            {data.projection.length >= CAP && <p className="billing-muted">{`最多估算 ${CAP} 家，可能还有没列出来的。`}</p>}
          </section>
        </>
      )}
    </div>
  )
}
