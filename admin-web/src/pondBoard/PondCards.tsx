import type { PondCard, StockEstimate } from './api'
import type { QuickKind } from './QuickRecordDialog'

export function stockText(stock: StockEstimate) {
  if (stock.basis === 'UNKNOWN') return '数量未知'
  const prefix = stock.basis === 'ESTIMATED' ? '约 ' : ''
  const parts = [stock.count && `${Number(stock.count).toLocaleString('zh-CN')} 尾`, stock.weight_kg && `${Number(stock.weight_kg).toLocaleString('zh-CN')} 公斤`].filter(Boolean)
  return prefix + parts.join(' / ')
}

const fmt = (value: string | null, unit: string) => (value === null ? '—' : `${Number(value).toLocaleString('zh-CN')} ${unit}`)

interface Props {
  items: PondCard[]
  canRecord: boolean
  onRecord: (pond: PondCard, kind: QuickKind) => void
  onOpen: (pond: PondCard) => void
}

export default function PondCards({ items, canRecord, onRecord, onOpen }: Props) {
  if (!items.length) {
    return <p className="pond-empty">还没有可以查看的塘。请先在“基地”里建好塘，或请公司负责人给你分配塘。</p>
  }
  return (
    <ul className="pond-grid" aria-label="塘列表">
      {items.map(pond => {
        const cycle = pond.cycle
        return (
          <li key={pond.unit_id} className={'pond-card' + (cycle ? ' stocked' : ' empty')}>
            <button type="button" className="pond-card-main" onClick={() => onOpen(pond)} aria-label={`查看${pond.name}详情`}>
              <span className="pond-card-title">
                <strong>{pond.name}</strong>
                {pond.responsible && <span className="pond-chip mine">我负责</span>}
                {cycle?.conflict && <span className="pond-chip warn">轮次需核对</span>}
              </span>
              {cycle ? (
                <>
                  <span className="pond-card-line">{cycle.species || '品种未填'} · 第 {cycle.days} 天{cycle.opening_balance ? ' · 期初建账' : ''}</span>
                  <span className="pond-card-stock">{stockText(cycle.stock)}</span>
                  <span className="pond-card-today">
                    今天：喂料 {fmt(pond.today.feed_kg, '公斤')} · 死鱼 {fmt(pond.today.mortality_count, '尾')}
                  </span>
                  {cycle.unreconciled_feeds > 0 && <span className="pond-chip info">{cycle.unreconciled_feeds} 笔喂料待核销</span>}
                </>
              ) : (
                <span className="pond-card-line">空塘，未在养</span>
              )}
            </button>
            {canRecord && (
              <div className="pond-card-actions">
                {cycle ? (
                  <>
                    <button type="button" className="primary" onClick={() => onRecord(pond, 'FEED')}>喂料</button>
                    <button type="button" className="secondary" onClick={() => onRecord(pond, 'MORTALITY')}>死鱼</button>
                    <button type="button" className="secondary" onClick={() => onRecord(pond, 'HARVEST')}>捕捞</button>
                  </>
                ) : (
                  <>
                    <button type="button" className="primary" onClick={() => onRecord(pond, 'STOCK')}>放苗</button>
                    <button type="button" className="secondary" onClick={() => onRecord(pond, 'OPENING')}>已在养，期初建账</button>
                  </>
                )}
              </div>
            )}
          </li>
        )
      })}
    </ul>
  )
}
