import { useRef, useState, type ReactNode } from 'react'
import type { FarmPage, FarmResource } from './farmTypes'

interface Props {
  value: FarmPage<FarmResource>
  cursor?: string
  error?: string
  format: (value: unknown, field: string) => string
  renderRaw: (value: unknown) => ReactNode
  onPage: (cursor?: string) => Promise<void>
}

const amount = (value: unknown) => typeof value === 'number' || typeof value === 'string' && value.trim() !== '' ? String(value) : '未知'

export default function FarmDailyTotals({ value, cursor, error, format, renderRaw, onPage }: Props) {
  const [busy, setBusy] = useState(false), [pageError, setPageError] = useState('')
  const lock = useRef(false)
  const rows = Array.isArray(value?.items) && value.items.every(row => row && typeof row === 'object' && !Array.isArray(row)) ? value.items : null
  const more = value?.has_more === true
  const next = typeof value?.next_cursor === 'string' && value.next_cursor.trim() && value.next_cursor !== cursor ? value.next_cursor : undefined
  async function load(nextCursor?: string) {
    if (lock.current) return
    lock.current = true; setBusy(true); setPageError('')
    try { await onPage(nextCursor) }
    catch { setPageError('日汇总未能继续读取，请重试。') }
    finally { lock.current = false; setBusy(false) }
  }
  return <section aria-label="日汇总">
    {(error || pageError) && <p role="alert" className="form-error">{error || pageError}</p>}
    {!rows ? <p role="alert">日汇总资料未完整读取。</p> : rows.length ? <div className="table-frame"><table>
      <caption>按日作业汇总</caption>
      <thead><tr>{['日期', '作业', '方向', '笔数', '数量', '重量（公斤）', '投喂（公斤）'].map(label => <th key={label}>{label}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => {
        const feed = row.event_type === 'FEED'
        return <tr key={index}>
          <td data-label="日期">{amount(row.business_date)}</td>
          <td data-label="作业">{format(row.event_type, 'event_type')}</td>
          <td data-label="方向">{format(row.direction, 'direction')}</td>
          <td data-label="笔数">{amount(row.event_count)}</td>
          <td data-label="数量">{feed ? '—' : row.count_is_complete === true ? amount(row.count) : '未知'}</td>
          <td data-label="重量（公斤）">{feed ? '—' : row.weight_is_complete === true ? amount(row.weight_kg) : '未知'}</td>
          <td data-label="投喂（公斤）">{feed ? amount(row.feed_kg) : '—'}</td>
        </tr>
      })}</tbody>
    </table></div> : <p>本页暂无作业日汇总。</p>}
    {more && !next && <p role="status" className="boundary-note">还有更多结果，但分页信息未完整提供；请重新读取。</p>}
    {value?.has_more !== true && value?.has_more !== false && <p role="status" className="boundary-note">更多结果状态尚未确认。</p>}
    {(cursor || more && next) && <div className="farm-pagination">
      <button className="secondary" disabled={busy || !cursor} onClick={() => { void load() }}>回到首页</button>
      <span>{busy ? '正在读取…' : `当前页 ${rows?.length ?? '未知'} 条`}</span>
      {more && next && <button className="secondary" disabled={busy} onClick={() => { void load(next) }}>下一页</button>}
    </div>}
    <details className="farm-audit"><summary>已记小计与完整资料</summary>{renderRaw(value)}</details>
  </section>
}
