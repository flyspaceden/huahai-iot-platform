import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { plainError, pondApi, type PondCard, type PondDetail } from './api'
import { stockText } from './PondCards'
import type { QuickKind } from './QuickRecordDialog'
import { shortTime } from './time'

export const kindNames: Record<string, string> = {
  STOCK: '放苗', SUPPLEMENT: '补苗', FEED: '喂料', MORTALITY: '死鱼', HARVEST: '捕捞', TRANSFER: '转塘', CLOSE_CYCLE: '结束本轮', OBSERVATION: '观察',
}

const kg = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('zh-CN')} 公斤`)
const tail = (v: string | null | undefined) => (v == null ? '—' : `${Number(v).toLocaleString('zh-CN')} 尾`)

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
  onRecord: (pond: PondCard, kind: QuickKind) => void
  onClose: () => void
}

export default function PondDetailDrawer({ client, org, pond, refreshKey, canRecord, onRecord, onClose }: Props) {
  const [detail, setDetail] = useState<PondDetail | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    setError('')
    pondApi.detail(client, org, pond.unit_id)
      .then(value => { if (alive) setDetail(value) })
      .catch(reason => { if (alive) setError(plainError(reason, '塘详情没有读取成功，请稍后再试。')) })
    return () => { alive = false }
  }, [client, org, pond.unit_id, refreshKey])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const cycle = detail?.cycle ?? pond.cycle
  const totals = detail?.totals
  return (
    <div className="pond-modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
      <aside className="pond-drawer" role="dialog" aria-modal="true" aria-labelledby="pond-detail-title">
        <header className="pond-modal-head">
          <h2 id="pond-detail-title">{pond.name}</h2>
          <button type="button" className="text-button" onClick={onClose}>关闭</button>
        </header>
        {cycle ? (
          <section className="pond-summary" aria-label="本轮概况">
            <p className="pond-card-line">{cycle.species || '品种未填'} · 第 {cycle.days} 天 · {cycle.opening_balance ? '期初建账' : '放苗'}于 {shortTime(cycle.opened_at).slice(0, 5)}</p>
            <p className="pond-card-stock">{stockText(cycle.stock)}</p>
            {totals && (
              <dl className="pond-totals">
                <div><dt>累计放苗</dt><dd>{tail(totals.stocked_count)}</dd></div>
                <div><dt>累计喂料</dt><dd>{kg(totals.feed_kg)}</dd></div>
                <div><dt>累计死鱼</dt><dd>{tail(totals.mortality_count)}</dd></div>
                <div><dt>累计捕捞</dt><dd>{totals.harvest_count != null ? tail(totals.harvest_count) : kg(totals.harvest_kg)}</dd></div>
              </dl>
            )}
            {canRecord && (
              <div className="pond-actions">
                <button type="button" className="primary" onClick={() => onRecord(pond, 'FEED')}>喂料</button>
                <button type="button" className="secondary" onClick={() => onRecord(pond, 'MORTALITY')}>死鱼</button>
                <button type="button" className="secondary" onClick={() => onRecord(pond, 'HARVEST')}>捕捞</button>
                <button type="button" className="secondary" onClick={() => onRecord(pond, 'TRANSFER')}>转塘</button>
                <button type="button" className="secondary" onClick={() => onRecord(pond, 'ADD')}>加苗</button>
              </div>
            )}
          </section>
        ) : (
          <p className="pond-empty">这口塘现在是空的。</p>
        )}
        <section aria-label="记录时间线">
          <h3>最近记录</h3>
          {error && <p className="form-error" role="alert">{error}</p>}
          {!detail && !error && <p className="pond-muted">读取中…</p>}
          {detail && !detail.timeline.length && <p className="pond-muted">还没有记录。</p>}
          <ol className="pond-timeline">
            {detail?.timeline.map(item => (
              <li key={item.record_id}>
                <span className="pond-time">{shortTime(item.occurred_at)}</span>
                <span className="pond-kind">{item.opening_balance ? '期初建账' : kindNames[item.record_kind] ?? item.record_kind}</span>
                <span className="pond-amount">{amount(item)}</span>
                <span className="pond-tags">
                  {item.unreconciled && <span className="pond-chip info">待核销</span>}
                  {item.review_required && <span className="pond-chip">待确认</span>}
                  {item.has_photo && <span className="pond-chip">有照片</span>}
                </span>
                {item.note && <span className="pond-note">{item.note}</span>}
              </li>
            ))}
          </ol>
        </section>
      </aside>
    </div>
  )
}
