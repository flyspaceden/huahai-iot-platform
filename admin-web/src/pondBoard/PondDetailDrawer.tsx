import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Drawer, EmptyState, ErrorState, KPI, KPIGrid, Loading, Pill, Tabs, tabPanelProps } from '../design'
import { AlertPondSettings } from '../alerts/AlertSettings'
import { plainError, pondApi, type PondCard, type PondDetail } from './api'
import { stockText } from './PondCards'
import type { QuickKind } from './QuickRecordDialog'
import { shortTime } from './time'

export const kindNames: Record<string, string> = {
  STOCK: '放苗', SUPPLEMENT: '补苗', FEED: '喂料', MORTALITY: '死鱼', HARVEST: '捕捞', TRANSFER: '转塘', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察',
}

const kg = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('zh-CN')} 公斤`)
const tail = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('zh-CN')} 尾`)
const num = (v: string | null | undefined) => (v == null ? '—' : Number(v).toLocaleString('zh-CN'))

function amount(item: PondDetail['timeline'][number]) {
  if (item.record_kind === 'FEED') return kg(item.feed_kg)
  const parts = [item.count && tail(item.count), item.weight_kg && kg(item.weight_kg)].filter(Boolean)
  return parts.join(' / ') || ''
}

interface Props {
  client: FarmClient
  org: string
  pond: PondCard
  refreshKey: number
  canRecord: boolean
  /** 有预警查看权限时显示“提醒”页签（内嵌该塘的提醒设置）。 */
  canSeeAlerts?: boolean
  canConfigureAlerts?: boolean
  onRecord: (pond: PondCard, kind: QuickKind) => void
  onClose: () => void
}

export default function PondDetailDrawer({ client, org, pond, refreshKey, canRecord, canSeeAlerts = false, canConfigureAlerts = false, onRecord, onClose }: Props) {
  const [detail, setDetail] = useState<PondDetail | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<'records' | 'alerts'>('records')

  useEffect(() => {
    let alive = true
    setError('')
    pondApi.detail(client, org, pond.unit_id)
      .then(value => { if (alive) setDetail(value) })
      .catch(reason => { if (alive) setError(plainError(reason, '塘详情没有读取成功，请稍后再试。')) })
    return () => { alive = false }
  }, [client, org, pond.unit_id, refreshKey])

  const cycle = detail?.cycle ?? pond.cycle
  const totals = detail?.totals
  return (
    <Drawer open onClose={onClose} title={pond.name} size="md"
      description={cycle ? `${cycle.species || '品种未填'} · 第 ${cycle.days} 天 · ${cycle.opening_balance ? '期初建账' : '放苗'}于 ${shortTime(cycle.opened_at).slice(0, 5)}` : '空塘，未在养'}>
      {canSeeAlerts && (
        <Tabs label="塘详情" idPrefix="pond-detail" value={tab} onChange={key => setTab(key as 'records' | 'alerts')}
          items={[{ key: 'records', label: '记录' }, { key: 'alerts', label: '提醒' }]} />
      )}
      {tab === 'alerts' && canSeeAlerts ? (
        <div className="board-drawer" {...tabPanelProps('pond-detail', 'alerts')}>
          <AlertPondSettings client={client} org={org} unitId={pond.unit_id} canConfigure={canConfigureAlerts} />
        </div>
      ) : (
      <div className="board-drawer" {...(canSeeAlerts ? tabPanelProps('pond-detail', 'records') : {})}>
        {cycle ? (
          <section className="board-panel" aria-label="本轮概况">
            <p className="board-pond__stock">{stockText(cycle.stock)}</p>
            {totals && (
              <KPIGrid>
                <KPI label="累计放苗" value={num(totals.stocked_count)} unit="尾" />
                <KPI label="累计喂料" value={num(totals.feed_kg)} unit="公斤" />
                <KPI label="累计死鱼" value={num(totals.mortality_count)} unit="尾" />
                {totals.harvest_count != null
                  ? <KPI label="累计捕捞" value={num(totals.harvest_count)} unit="尾" />
                  : <KPI label="累计捕捞" value={num(totals.harvest_kg)} unit="公斤" />}
              </KPIGrid>
            )}
            {canRecord && (
              <div className="board-actions">
                <Button variant="primary" onClick={() => onRecord(pond, 'FEED')}>喂料</Button>
                <Button onClick={() => onRecord(pond, 'MORTALITY')}>死鱼</Button>
                <Button onClick={() => onRecord(pond, 'HARVEST')}>捕捞</Button>
                <Button onClick={() => onRecord(pond, 'TRANSFER')}>转塘</Button>
                <Button onClick={() => onRecord(pond, 'ADD')}>加苗</Button>
              </div>
            )}
          </section>
        ) : (
          <EmptyState title="这口塘现在是空的" compact />
        )}
        <section className="board-panel" aria-label="记录时间线">
          <h3 className="board-section-title">最近记录</h3>
          {error && <ErrorState message={error} compact />}
          {!detail && !error && <Loading label="正在读取记录…" compact />}
          {detail && !detail.timeline.length && <p className="board-muted">还没有记录。</p>}
          {detail && detail.timeline.length > 0 && (
            <ol className="board-timeline">
              {detail.timeline.map(item => (
                <li key={item.record_id}>
                  <span className="board-time">{shortTime(item.occurred_at)}</span>
                  <span className="board-what"><b>{item.opening_balance ? '期初建账' : kindNames[item.record_kind] ?? item.record_kind}</b><span>{amount(item)}</span></span>
                  <span className="board-tags">
                    {item.unreconciled && <Pill tone="info" dot={false}>待核销</Pill>}
                    {item.review_required && <Pill tone="warn" dot={false}>待确认</Pill>}
                    {item.has_photo && <Pill dot={false}>有照片</Pill>}
                  </span>
                  {item.note && <p className="board-note">{item.note}</p>}
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
      )}
    </Drawer>
  )
}
