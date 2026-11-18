import { useCallback, useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { plainError, pondApi, type ReviewDay, type ReviewRecord } from './api'
import { kindNames } from './PondDetailDrawer'
import { shortTime } from './time'

function amount(r: ReviewRecord) {
  if (r.record_kind === 'FEED') return r.feed_kg ? `${Number(r.feed_kg)} 公斤` : ''
  return [r.count && `${Number(r.count)} 尾`, r.weight_kg && `${Number(r.weight_kg)} 公斤`].filter(Boolean).join(' / ')
}

interface Props { client: FarmClient; org: string; stationId?: string; onChanged: () => void }

export default function ReviewDays({ client, org, stationId, onChanged }: Props) {
  const [items, setItems] = useState<ReviewDay[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [includeFlagged, setIncludeFlagged] = useState<Record<string, boolean>>({})

  const load = useCallback(async () => {
    setError('')
    try { setItems((await pondApi.reviewDays(client, org, stationId)).items) }
    catch (reason) { setError(plainError(reason, '待确认记录没有读取成功。')) }
  }, [client, org, stationId])
  useEffect(() => { void load() }, [load])

  async function confirm(group: ReviewDay, records: ReviewRecord[]) {
    const key = group.unit_id + group.date
    setBusy(key)
    setNotice('')
    setError('')
    try {
      const result = await pondApi.confirmDay(client, org, group.unit_id, group.date, records.map(r => r.revision_id))
      const skipped = result.skipped_revision_ids.length
      setNotice(`${group.unit_name ?? ''} ${group.date}：已确认 ${result.confirmed} 条` + (skipped ? `，${skipped} 条刚被修改过，已刷新请再看一眼` : ''))
      await load()
      onChanged()
    } catch (reason) {
      setError(plainError(reason))
    } finally {
      setBusy('')
    }
  }

  if (error && !items) return <p className="form-error" role="alert">{error}</p>
  if (!items) return <p className="pond-muted">读取中…</p>
  return (
    <section aria-label="待确认记录">
      {notice && <p className="pond-notice" role="status">{notice}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {!items.length && <p className="pond-empty">最近 7 天没有需要你确认的记录。</p>}
      <ul className="pond-review-list">
        {items.map(group => {
          const key = group.unit_id + group.date
          const normal = group.records.filter(r => !r.flags.length)
          const flagged = group.records.filter(r => r.flags.length)
          const chosen = includeFlagged[key] ? group.records : normal
          return (
            <li key={key} className="pond-review-group">
              <header>
                <strong>{group.unit_name ?? '未命名塘'}</strong>
                <span>{group.date}</span>
                <span className="pond-muted">{group.records.length} 条{flagged.length ? `，其中 ${flagged.length} 条需要留意` : ''}</span>
              </header>
              <ul>
                {group.records.map(r => (
                  <li key={r.revision_id} className={r.flags.length ? 'flagged' : ''}>
                    <span className="pond-time">{shortTime(r.occurred_at)}</span>
                    <span className="pond-kind">{kindNames[r.record_kind] ?? r.record_kind}</span>
                    <span className="pond-amount">{amount(r)}</span>
                    {r.flags.map(f => <span key={f.code} className="pond-flag">{f.message}</span>)}
                    {r.note && <span className="pond-note">{r.note}</span>}
                  </li>
                ))}
              </ul>
              <div className="pond-actions">
                {flagged.length > 0 && (
                  <label className="pond-check">
                    <input type="checkbox" checked={Boolean(includeFlagged[key])} onChange={e => setIncludeFlagged({ ...includeFlagged, [key]: e.target.checked })} />
                    我已看过标红的记录，一起确认
                  </label>
                )}
                <button type="button" className="primary" disabled={busy === key || !chosen.length} onClick={() => void confirm(group, chosen)}>
                  {busy === key ? '确认中…' : `确认这 ${chosen.length} 条`}
                </button>
              </div>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
