import { Button, EmptyState, Pill, Truncate } from '../design'
import type { PondCard, StockEstimate } from './api'
import type { QuickKind } from './QuickRecordDialog'

export function stockText(stock: StockEstimate) {
  if (stock.basis === 'UNKNOWN') return '数量未知'
  const prefix = stock.basis === 'ESTIMATED' ? '约 ' : ''
  const parts = [stock.count && `${Number(stock.count).toLocaleString('zh-CN')} 尾`, stock.weight_kg && `${Number(stock.weight_kg).toLocaleString('zh-CN')} 公斤`].filter(Boolean)
  return prefix + parts.join(' / ')
}

const fmt = (value: string | null, unit: string) => (value === null ? '—' : `${Number(value).toLocaleString('zh-CN')} ${unit}`)

/** 每口塘未结束的预警：数量 + 是否有严重级（卡片上的预警红点）。 */
export type PondAlertSummary = Record<string, { count: number; critical: boolean }>

interface Props {
  items: PondCard[]
  alerts?: PondAlertSummary
  canRecord: boolean
  onRecord: (pond: PondCard, kind: QuickKind) => void
  onOpen: (pond: PondCard) => void
}

export default function PondCards({ items, alerts, canRecord, onRecord, onOpen }: Props) {
  if (!items.length) {
    return <EmptyState title="还没有可以查看的塘" description="请先在“基地”里建好塘，或请公司负责人给你分配塘。" />
  }
  return (
    <ul className="board-ponds" aria-label="塘列表">
      {items.map(pond => {
        const cycle = pond.cycle
        const alert = alerts?.[pond.unit_id]
        return (
          <li key={pond.unit_id} className="board-pond">
            <button type="button" className="board-pond__open" onClick={() => onOpen(pond)} aria-label={`查看${pond.name}详情`} title={pond.name}>
              <span className="board-pond__head">
                <Truncate className="board-pond__name" text={pond.name} />
                <Pill tone={cycle ? 'ok' : 'neutral'}>{cycle ? '在养' : '空塘'}</Pill>
              </span>
              {(alert || pond.responsible || cycle?.conflict || (cycle && cycle.unreconciled_feeds > 0)) && (
                <span className="board-pond__tags">
                  {alert && <Pill tone={alert.critical ? 'crit' : 'warn'}>{`${alert.count} 条预警`}</Pill>}
                  {pond.responsible && <Pill tone="info" dot={false}>我负责</Pill>}
                  {cycle?.conflict && <Pill tone="warn">轮次需核对</Pill>}
                  {cycle && cycle.unreconciled_feeds > 0 && <Pill tone="neutral" dot={false}>{`${cycle.unreconciled_feeds} 笔喂料待核销`}</Pill>}
                </span>
              )}
              {cycle ? (
                <>
                  <span className="board-pond__line">{cycle.species || '品种未填'} · 第 {cycle.days} 天{cycle.opening_balance ? ' · 期初建账' : ''}</span>
                  <span className="board-pond__stock">{stockText(cycle.stock)}</span>
                  <span className="board-pond__today">今天：喂料 {fmt(pond.today.feed_kg, '公斤')} · 死鱼 {fmt(pond.today.mortality_count, '尾')}</span>
                </>
              ) : (
                <span className="board-pond__line">空塘，未在养</span>
              )}
            </button>
            {canRecord && (
              <div className="board-pond__actions">
                {cycle ? (
                  <>
                    <Button variant="primary" size="sm" onClick={() => onRecord(pond, 'FEED')}>喂料</Button>
                    <Button size="sm" onClick={() => onRecord(pond, 'MORTALITY')}>死鱼</Button>
                    <Button size="sm" onClick={() => onRecord(pond, 'HARVEST')}>捕捞</Button>
                  </>
                ) : (
                  <>
                    <Button variant="primary" size="sm" onClick={() => onRecord(pond, 'STOCK')}>放苗</Button>
                    <Button size="sm" onClick={() => onRecord(pond, 'OPENING')}>已在养，期初建账</Button>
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
