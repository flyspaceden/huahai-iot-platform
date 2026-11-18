import { useCallback, useEffect, useMemo, useState } from 'react'
import { FarmClient } from '../api/farm'
import type { FarmBootstrap, FarmOrganization, FarmPage } from '../farmTypes'
import { plainError, pondApi, type PondCard } from './api'
import FeedReconcile from './FeedReconcile'
import PondCards from './PondCards'
import PondDetailDrawer from './PondDetailDrawer'
import QuickRecordDialog, { type QuickKind } from './QuickRecordDialog'
import ReviewDays from './ReviewDays'
import './pondBoard.css'

type Tab = 'ponds' | 'review' | 'feed'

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

export default function PondBoardWorkspace({ local = false }: { local?: boolean }) {
  const client = useMemo(() => new FarmClient(local), [local])
  const [companies, setCompanies] = useState<FarmOrganization[] | null>(null)
  const [org, setOrg] = useState('')
  const [bootstrap, setBootstrap] = useState<FarmBootstrap | null>(null)
  const [stationId, setStationId] = useState('')
  const [mine, setMine] = useState(false)
  const [tab, setTab] = useState<Tab>('ponds')
  const [cards, setCards] = useState<PondCard[] | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [quick, setQuick] = useState<{ pond: PondCard; kind: QuickKind } | null>(null)
  const [opened, setOpened] = useState<PondCard | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)

  useEffect(() => {
    const profile = new URLSearchParams(window.location.search).get('profile')
    const session = local
      ? client.localSession(profile === 'farmer' || profile === 'reviewer' ? profile : 'admin')
      : Promise.resolve(null)
    session.then(() => loadCompanies(client))
      .then(list => {
        setCompanies(list)
        const requested = new URLSearchParams(window.location.search).get('company_id')
        const initial = list.find(c => c.organization_id === requested) ?? (list.length === 1 ? list[0] : undefined)
        if (initial) void choose(initial.organization_id)
      })
      .catch(reason => setError(plainError(reason, '公司列表没有读取成功，请刷新页面。')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, local])

  async function choose(id: string) {
    setOrg('')
    setBootstrap(null)
    setCards(null)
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
    } catch (reason) {
      setError(plainError(reason, '这家公司的资料没有读取成功。'))
    }
  }

  const loadCards = useCallback(async () => {
    if (!org) return
    try {
      const result = await pondApi.cards(client, org, { station_id: stationId || undefined, mine })
      setCards(result.items)
    } catch (reason) {
      setError(plainError(reason, '塘的情况没有读取成功。'))
    }
  }, [client, org, stationId, mine])
  useEffect(() => { void loadCards() }, [loadCards, refreshKey])

  const permissions = new Set(bootstrap?.member.permissions ?? [])
  const canRecord = ['production.feed', 'production.mortality', 'production.harvest', 'production.stock'].some(p => permissions.has(p))
  const canReview = permissions.has('records.review') && (Boolean(bootstrap?.member.is_reviewer) || permissions.has('members.permission_manage'))
  const canReconcile = permissions.has('records.correct') && permissions.has('inventory.read')
  const stations = bootstrap?.stations ?? []

  function saved(message: string) {
    setQuick(null)
    setNotice(message)
    setRefreshKey(k => k + 1)
  }

  return (
    <section className="farm-workspace pond-board">
      <header className="pond-head">
        <h1>塘总览</h1>
        <div className="pond-filters">
          {companies && companies.length > 1 && (
            <label>公司
              <select value={org} onChange={e => void choose(e.target.value)}>
                <option value="">请选择公司</option>
                {companies.map(c => <option key={c.organization_id} value={c.organization_id}>{c.name}</option>)}
              </select>
            </label>
          )}
          {stations.length > 1 && (
            <label>基地
              <select value={stationId} onChange={e => setStationId(e.target.value)}>
                <option value="">全部基地</option>
                {stations.map(s => <option key={String(s.station_id)} value={String(s.station_id)}>{String(s.name)}</option>)}
              </select>
            </label>
          )}
          {org && <label className="pond-check"><input type="checkbox" checked={mine} onChange={e => setMine(e.target.checked)} />只看我负责的塘</label>}
        </div>
      </header>

      {error && <p className="form-error" role="alert">{error}</p>}
      {companies && !companies.length && <p className="pond-empty">你还没有加入任何公司。请在小程序里申请加入，或请公司负责人把你加进来。</p>}
      {companies && companies.length > 1 && !org && !error && <p className="pond-empty">请先在右上角选择公司。</p>}

      {org && (
        <>
          <nav className="pond-tabs" aria-label="塘总览功能">
            <button type="button" aria-pressed={tab === 'ponds'} onClick={() => { setTab('ponds'); setNotice('') }}>塘</button>
            {canReview && <button type="button" aria-pressed={tab === 'review'} onClick={() => { setTab('review'); setNotice('') }}>待确认</button>}
            {canReconcile && <button type="button" aria-pressed={tab === 'feed'} onClick={() => { setTab('feed'); setNotice('') }}>饲料核销</button>}
          </nav>
          {notice && <p className="pond-notice" role="status">{notice}</p>}
          {tab === 'ponds' && (cards ? (
            <PondCards items={cards} canRecord={canRecord} onRecord={(pond, kind) => setQuick({ pond, kind })} onOpen={setOpened} />
          ) : <p className="pond-muted">读取中…</p>)}
          {tab === 'review' && canReview && <ReviewDays client={client} org={org} stationId={stationId || undefined} onChanged={() => setRefreshKey(k => k + 1)} />}
          {tab === 'feed' && canReconcile && <FeedReconcile client={client} org={org} onChanged={() => setRefreshKey(k => k + 1)} />}
        </>
      )}

      {opened && org && (
        <PondDetailDrawer client={client} org={org} pond={opened} refreshKey={refreshKey} canRecord={canRecord}
          onRecord={(pond, kind) => setQuick({ pond, kind })} onClose={() => setOpened(null)} />
      )}
      {quick && org && bootstrap && (
        <QuickRecordDialog client={client} org={org} pond={quick.pond} kind={quick.kind}
          species={bootstrap.species} feedProducts={bootstrap.feed_products} ponds={cards ?? []}
          onClose={() => setQuick(null)} onSaved={saved} />
      )}
    </section>
  )
}
