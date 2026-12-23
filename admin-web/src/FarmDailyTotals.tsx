import type { FarmResource } from './farmTypes'
import { ListFrame, Table, useListView, type TableColumn } from './design'
import './farmLists.css'

interface Props {
  /** 接口一次给全这口塘的日汇总。 */
  value: { items: FarmResource[]; has_more?: boolean }
  /** 哪口塘：换塘就从第一页、无条件开始。 */
  scope: string
  error?: string
  format: (value: unknown, field: string) => string
}

const known = (value: unknown) => typeof value === 'number' || typeof value === 'string' && value.trim() !== ''
const amount = (value: unknown) => known(value) ? String(value) : '未知'
/** 有没填数的作业时合计算不出来：写“未知”，把已经记下的小计写在下面。 */
function Total({ row, field, complete, sum }: { row: FarmResource; field: string; complete: string; sum: string }) {
  if (row.event_type === 'FEED') return <>—</>
  if (row[complete] === true) return <>{amount(row[field])}</>
  return <>未知{known(row[sum]) && <span className="farm-cell-sub">已记 {String(row[sum])}</span>}</>
}

export default function FarmDailyTotals({ value, scope, error, format }: Props) {
  const rows = Array.isArray(value?.items) && value.items.every(row => row && typeof row === 'object' && !Array.isArray(row)) ? value.items : null
  const day = (row: FarmResource) => known(row.business_date) ? String(row.business_date) : ''
  const list = useListView(rows, {
    id: 'farm.daily', scope,
    filters: { event_type: { all: '全部作业', of: row => known(row.event_type) ? String(row.event_type) : null, text: code => format(code, 'event_type') }, time: { all: '全部日期', kind: 'time', of: day } },
    sorts: { business_date: { label: '日期', of: day, first: 'desc' }, event_type: { label: '作业', of: row => format(row.event_type, 'event_type') } }, sort: { key: 'business_date', dir: 'desc' },
  })
  const columns: TableColumn<FarmResource>[] = [
    { key: 'business_date', title: '日期', width: 120, render: row => amount(row.business_date) },
    { key: 'event_type', title: '作业', width: 100, render: row => format(row.event_type, 'event_type') },
    { key: 'direction', title: '方向', width: 80, render: row => format(row.direction, 'direction') },
    { key: 'event_count', title: '笔数', width: 70, align: 'right', render: row => amount(row.event_count) },
    { key: 'count', title: '数量', width: 110, align: 'right', render: row => <Total row={row} field="count" complete="count_is_complete" sum="known_count" /> },
    { key: 'weight_kg', title: '重量（公斤）', width: 120, align: 'right', render: row => <Total row={row} field="weight_kg" complete="weight_is_complete" sum="known_weight_kg" /> },
    { key: 'feed_kg', title: '投喂（公斤）', width: 120, align: 'right', render: row => row.event_type === 'FEED' ? amount(row.feed_kg) : '—' },
  ]
  return <section aria-label="日汇总">
    {error && <p role="alert" className="form-error">{error}</p>}
    {!rows ? <p role="alert">日汇总资料未完整读取。</p> : <ListFrame list={list} label="日汇总" empty="还没有作业日汇总"><Table label="按日作业汇总" columns={columns} rows={list.rows} rowKey={(row, index) => [row.business_date, row.event_type, row.direction, index].join(':')} list={list} /></ListFrame>}
    {value?.has_more === true && <p role="status" className="boundary-note">还有更多结果没有读到；请重新读取。</p>}
    {value?.has_more !== true && value?.has_more !== false && <p role="status" className="boundary-note">更多结果状态尚未确认。</p>}
  </section>
}
