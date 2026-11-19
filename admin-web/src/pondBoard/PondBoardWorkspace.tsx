import { useCallback, useEffect, useState } from 'react'
import { Checkbox, EmptyState, ErrorState, Loading, PageHeader, Select, Tabs, Toolbar, tabPanelProps } from '../design'
import { plainError, pondApi, type PondCard } from './api'
import FeedReconcile from './FeedReconcile'
import PondCards from './PondCards'
import PondDetailDrawer from './PondDetailDrawer'
import QuickRecordDialog, { type QuickKind } from './QuickRecordDialog'
import ReviewDays from './ReviewDays'
import './pondBoard.css'
import { useFarmCompany } from './useFarmCompany'

type Tab = 'ponds' | 'review' | 'feed'

export default function PondBoardWorkspace({ local = false }: { local?: boolean }) {
  const { client, companies, org, bootstrap, error, setError, choose, permissions } = useFarmCompany(local)
  const [stationId, setStationId] = useState('')
  const [mine, setMine] = useState(false)
  const [tab, setTab] = useState<Tab>('ponds')
  const [cards, setCards] = useState<PondCard[] | null>(null)
  const [notice, setNotice] = useState('')
  const [quick, setQuick] = useState<{ pond: PondCard; kind: QuickKind } | null>(null)
  const [opened, setOpened] = useState<PondCard | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)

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

  const canRecord = ['production.feed', 'production.mortality', 'production.harvest', 'production.stock'].some(p => permissions.has(p))
  const canReview = permissions.has('records.review') && (Boolean(bootstrap?.member.is_reviewer) || permissions.has('members.permission_manage'))
  const canReconcile = permissions.has('records.correct') && permissions.has('inventory.read')
  const stations = bootstrap?.stations ?? []
  const tabs = [
    { key: 'ponds', label: '塘' },
    ...(canReview ? [{ key: 'review', label: '待确认' }] : []),
    ...(canReconcile ? [{ key: 'feed', label: '饲料核销' }] : []),
  ]

  function saved(message: string) {
    setQuick(null)
    setNotice(message)
    setRefreshKey(k => k + 1)
  }

  return (
    <section className="board pond-board">
      <PageHeader title="塘总览" description="每口塘在养什么、今天喂了多少、死了多少，一眼看清；点开塘看最近记录。" />
      {companies && (companies.length > 1 || stations.length > 1 || org) && (
        <Toolbar label="筛选">
          {companies.length > 1 && (
            <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)}
              options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
          )}
          {stations.length > 1 && (
            <Select label="基地" value={stationId} onChange={e => setStationId(e.target.value)}
              options={[{ value: '', label: '全部基地' }, ...stations.map(s => ({ value: String(s.station_id), label: String(s.name) }))]} />
          )}
          {org && <Checkbox label="只看我负责的塘" checked={mine} onChange={e => setMine(e.target.checked)} />}
        </Toolbar>
      )}

      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && !companies.length && <EmptyState title="还没有加入任何公司" description="请在小程序里申请加入，或请公司负责人把你加进来。" />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" description="在上方“公司”里选一家公司后显示它的塘。" compact />}
      {!companies && !error && <Loading label="正在读取公司…" />}

      {org && (
        <>
          {tabs.length > 1 && <Tabs label="塘总览功能" idPrefix="pond-board" items={tabs} value={tab} onChange={key => { setTab(key as Tab); setNotice('') }} />}
          {notice && <p className="board-notice" role="status">{notice}</p>}
          <div className="board-panel" {...(tabs.length > 1 ? tabPanelProps('pond-board', tab) : {})}>
            {tab === 'ponds' && (cards
              ? <PondCards items={cards} canRecord={canRecord} onRecord={(pond, kind) => setQuick({ pond, kind })} onOpen={setOpened} />
              : <Loading label="正在读取塘…" />)}
            {tab === 'review' && canReview && <ReviewDays client={client} org={org} stationId={stationId || undefined} onChanged={() => setRefreshKey(k => k + 1)} />}
            {tab === 'feed' && canReconcile && <FeedReconcile client={client} org={org} onChanged={() => setRefreshKey(k => k + 1)} />}
          </div>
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
