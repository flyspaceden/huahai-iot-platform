import { useMemo } from 'react'
import { Button, EmptyState, ListFrame, Pill, Truncate, compareValues, useListView } from '../design'
import type { PondCard, StockEstimate } from './api'
import type { QuickKind } from './QuickRecordDialog'

export function stockText(stock: StockEstimate) {
  if (stock.basis === 'UNKNOWN') return '数量未知'
  const prefix = stock.basis === 'ESTIMATED' ? '约 ' : ''
  const parts = [stock.count && `${Number(stock.count).toLocaleString('zh-CN')} 尾`, stock.weight_kg && `${Number(stock.weight_kg).toLocaleString('zh-CN')} 公斤`].filter(Boolean)
  return prefix + parts.join(' / ')
}

const fmt = (value: string | null, unit: string) => (value === null ? '—' : `${Number(value).toLocaleString('zh-CN')} ${unit}`)

/** 种植地块：没有养殖轮次可言，不写“空塘”，也不给放苗。 */
export const isField = (pond: PondCard) => pond.unit_type === 'FIELD' && !pond.cycle

/** 每口塘未结束的预警：数量 + 是否有严重级（卡片上的预警红点）。 */
export type PondAlertSummary = Record<string, { count: number; critical: boolean }>

interface Props {
  items: PondCard[]
  /** 公司 + 基地：换了就从头开始翻。 */
  scope: string
  alerts?: PondAlertSummary
  canRecord: boolean
  onRecord: (pond: PondCard, kind: QuickKind) => void
  onOpen: (pond: PondCard) => void
}

export default function PondCards({ items, scope, alerts, canRecord, onRecord, onOpen }: Props) {
  // 我负责的在前，再在养的在前；接口按普通字符排塘名，这里让 2 号塘排在 10 号塘前面
  const ponds = useMemo(() => [...items].sort((a, b) => Number(b.responsible) - Number(a.responsible)
    || Number(Boolean(b.cycle)) - Number(Boolean(a.cycle)) || compareValues(a.name, b.name, 'asc')), [items])
  const list = useListView(ponds, {
    id: 'pondBoard.cards', scope,
    text: pond => [pond.name, pond.code],
    filters: {
      state: {
        all: '全部', label: '塘和地块的情况', kind: 'chips',
        of: pond => [alerts?.[pond.unit_id] || pond.cycle?.conflict || pond.cycle?.unreconciled_feeds ? 'todo' : '', pond.cycle ? 'stocked' : isField(pond) ? 'field' : 'empty'],
        options: [{ value: 'todo', label: '有预警或待办' }, { value: 'stocked', label: '在养' }, { value: 'empty', label: '空塘' },
          ...(ponds.some(isField) ? [{ value: 'field', label: '地块' }] : [])],
      },
    },
    sorts: {
      name: { label: '名称', of: pond => pond.name },
      days: { label: '养殖天数', of: pond => pond.cycle?.days, first: 'desc' },
      alerts: { label: '预警多少', of: pond => alerts?.[pond.unit_id]?.count ?? 0, first: 'desc' },
    },
    natural: '我负责的在前',
  })
  if (!items.length) {
    return <EmptyState title="还没有可以查看的塘或地块" description="请先在“基地”里建好塘或地块，或请公司负责人给你分配。" />
  }
  return (
    <ListFrame list={list} label="塘/地块" unit={ponds.some(isField) ? '个' : '口'} search="塘名、地块名" sortable>
    <ul className="board-ponds" aria-label="塘和地块列表">
      {list.rows.map(pond => {
        const cycle = pond.cycle
        const field = isField(pond)
        const alert = alerts?.[pond.unit_id]
        return (
          <li key={pond.unit_id} className="board-pond">
            <button type="button" className="board-pond__open" onClick={() => onOpen(pond)} aria-label={`查看${pond.name}详情`} title={pond.name}>
              <span className="board-pond__head">
                <Truncate className="board-pond__name" text={pond.name} />
                <Pill tone={cycle ? 'ok' : 'neutral'} dot={!field}>{cycle ? '在养' : field ? '地块' : '空塘'}</Pill>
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
                <span className="board-pond__line">{field ? '种植地块' : '空塘，未在养'}</span>
              )}
            </button>
            {canRecord && !field && (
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
    </ListFrame>
  )
}
