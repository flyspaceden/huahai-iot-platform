import { useCallback, useEffect, useRef, useState } from 'react'
import { Checkbox, ErrorState, Loading, PageHeader, Select, Tabs, Toolbar, tabPanelProps } from '../design'
import { plainError, pondApi, type PondCard } from './api'
import FeedReconcile from './FeedReconcile'
import PondCards, { type PondAlertSummary } from './PondCards'
import { ALERTS_CHANGED_EVENT, alertsApi } from '../alerts/api'
import type { FarmClient } from '../api/farm'
import PondDetailDrawer from './PondDetailDrawer'
import QuickRecordDialog, { type QuickKind } from './QuickRecordDialog'
import ReviewDays from './ReviewDays'
import '../board.css'
import './pondBoard.css'
import { useFarmCompany } from './useFarmCompany'

type Tab = 'ponds' | 'review' | 'feed'

export const POND_ALERT_POLL_MS = 60_000
/** 每种状态最多读这么多页（每页 200 条）：远超一家公司同时进行中的预警数，只防服务端游标异常时死循环。 */
const POND_ALERT_MAX_PAGES = 25

/** 进行中 + 处理中的预警按塘汇总（数量、是否有严重）；按游标读完全部页，同一条预警只算一次。 */
export async function summarizePondAlerts(client: FarmClient, org: string): Promise<PondAlertSummary> {
  const seen = new Set<string>()
  const summary: PondAlertSummary = {}
  for (const status of ['active', 'handling'] as const) {
    let cursor: string | null = null
    for (let page = 0; page < POND_ALERT_MAX_PAGES; page += 1) {
      const result = await alertsApi.list(client, org, { status, limit: 200, cursor })
      for (const row of result.items) {
        if (!row.unit_id || seen.has(row.alert_id)) continue
        seen.add(row.alert_id)
        const entry = summary[row.unit_id] ?? { count: 0, critical: false }
        summary[row.unit_id] = { count: entry.count + 1, critical: entry.critical || row.severity === 'CRITICAL' }
      }
      if (!result.next_cursor || result.next_cursor === cursor) break
      cursor = result.next_cursor
    }
  }
  return summary
}

export default function PondBoardWorkspace({ local = false }: { local?: boolean }) {
  const { client, org, bootstrap, error, setError, permissions, reload } = useFarmCompany(local)
  const [stationId, setStationId] = useState('')
  const [mine, setMine] = useState(false)
  const [tab, setTab] = useState<Tab>('ponds')
  const [loaded, setLoaded] = useState<{ place: string; items: PondCard[] } | null>(null)
  const [notice, setNotice] = useState('')
  const [quick, setQuick] = useState<{ pond: PondCard; kind: QuickKind } | null>(null)
  const [opened, setOpened] = useState<PondCard | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)
  const [alerts, setAlerts] = useState<PondAlertSummary>({})
  const canSeeAlerts = permissions.has('iot.alerts.read')

  // 卡片连同它属于哪家公司、哪个基地一起存：换了以后，上一处的塘一眼都不露
  const place = `${org}|${stationId}`
  const cards = loaded?.place === place ? loaded.items : null
  const asked = useRef(0)
  const loadCards = useCallback(async () => {
    if (!org) return
    const turn = ++asked.current
    try {
      const result = await pondApi.cards(client, org, { station_id: stationId || undefined, mine })
      if (turn === asked.current) setLoaded({ place: `${org}|${stationId}`, items: result.items })
    } catch (reason) {
      if (turn === asked.current) setError(plainError(reason, '塘和地块的情况没有读取成功。'))
    }
  }, [client, org, stationId, mine])
  useEffect(() => { void loadCards() }, [loadCards, refreshKey])
  // 公司已经读到时只重读本页：重读公司会卸掉整页，选好没提交的就没了
  const retryCards = () => { setError(''); setRefreshKey(k => k + 1) }

  // 卡片预警红点：进行中 + 处理中（数值还没恢复）的预警，按塘汇总；读不到时保留上一次的结果（换公司时清空），不影响塘卡片。
  // 每种状态按游标读完全部页（上限见 summarizePondAlerts），每 60 秒刷新；标签页隐藏时不读，回到前台、预警页认领/处理后立即刷新。
  useEffect(() => { setAlerts({}) }, [client, org, canSeeAlerts])
  useEffect(() => {
    if (!org || !canSeeAlerts) return
    let alive = true, busy = false, again = false
    async function refresh() {
      if (!alive || document.visibilityState === 'hidden') return
      if (busy) { again = true; return }
      busy = true
      try {
        const summary = await summarizePondAlerts(client, org)
        if (alive) setAlerts(summary)
      } catch {
        // 读不到时不动红点（可能只是一次网络抖动），下一轮再试
      } finally {
        busy = false
        if (again && alive) { again = false; void refresh() }
      }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), POND_ALERT_POLL_MS)
    const onVisible = () => { if (document.visibilityState !== 'hidden') void refresh() }
    const onChanged = () => void refresh()
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener(ALERTS_CHANGED_EVENT, onChanged)
    return () => {
      alive = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener(ALERTS_CHANGED_EVENT, onChanged)
    }
  }, [client, org, canSeeAlerts, refreshKey])

  const canRecord = ['production.feed', 'production.mortality', 'production.harvest', 'production.stock'].some(p => permissions.has(p))
  const canReview = permissions.has('records.review') && (Boolean(bootstrap?.member.is_reviewer) || permissions.has('members.permission_manage'))
  const canReconcile = permissions.has('records.correct') && permissions.has('inventory.read')
  const stations = bootstrap?.stations ?? []
  const tabs = [
    { key: 'ponds', label: '塘/地块' },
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
      <PageHeader title="塘/地块总览" description="塘和地块的情况一眼看清：在养什么、今天喂了多少、死了多少；点开看最近记录。" />
      {org && (
        <Toolbar label="筛选">
          {stations.length > 1 && (
            <Select label="基地" value={stationId} onChange={e => setStationId(e.target.value)}
              options={[{ value: '', label: '全部基地' }, ...stations.map(s => ({ value: String(s.station_id), label: String(s.name) }))]} />
          )}
          <Checkbox label="只看我负责的塘/地块" checked={mine} onChange={e => setMine(e.target.checked)} />
        </Toolbar>
      )}

      {error && <ErrorState title="没有读取成功" message={error} onRetry={org ? retryCards : reload} compact />}
      {!org && !error && <Loading label="正在读取公司…" />}

      {org && (
        <>
          {tabs.length > 1 && <Tabs label="塘/地块总览功能" idPrefix="pond-board" items={tabs} value={tab} onChange={key => { setTab(key as Tab); setNotice('') }} />}
          {notice && <p className="board-notice" role="status">{notice}</p>}
          <div className="board-panel" {...(tabs.length > 1 ? tabPanelProps('pond-board', tab) : {})}>
            {tab === 'ponds' && (cards
              ? <PondCards items={cards} scope={place} alerts={alerts} canRecord={canRecord} onRecord={(pond, kind) => setQuick({ pond, kind })} onOpen={setOpened} />
              : !error && <Loading label="正在读取塘和地块…" />)}
            {tab === 'review' && canReview && <ReviewDays client={client} org={org} stationId={stationId || undefined} onChanged={() => setRefreshKey(k => k + 1)} />}
            {tab === 'feed' && canReconcile && <FeedReconcile client={client} org={org} stationId={stationId || undefined} onChanged={() => setRefreshKey(k => k + 1)} />}
          </div>
        </>
      )}

      {opened && org && (
        <PondDetailDrawer client={client} org={org} pond={opened} refreshKey={refreshKey} canRecord={canRecord}
          canSeeAlerts={canSeeAlerts} canConfigureAlerts={permissions.has('iot.alerts.configure')}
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
