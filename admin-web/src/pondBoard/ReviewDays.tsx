import { useCallback, useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Card, Checkbox, EmptyState, ErrorState, Loading, Pill } from '../design'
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

  if (error && !items) return <ErrorState title="没有读取成功" message={error} onRetry={() => void load()} compact />
  if (!items) return <Loading label="正在读取待确认记录…" />
  return (
    <section className="board-panel" aria-label="待确认记录">
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {error && <p className="board-error" role="alert">{error}</p>}
      {!items.length && <EmptyState title="没有需要确认的记录" description="最近 7 天没有需要你确认的记录。" />}
      <ul className="board-review">
        {items.map(group => {
          const key = group.unit_id + group.date
          const normal = group.records.filter(r => !r.flags.length)
          const flagged = group.records.filter(r => r.flags.length)
          const chosen = includeFlagged[key] ? group.records : normal
          return (
            <li key={key}>
              <Card title={`${group.unit_name ?? '未命名塘'} · ${group.date}`} headingLevel={3} tone={flagged.length ? 'warn' : undefined}
                description={`${group.records.length} 条${flagged.length ? `，其中 ${flagged.length} 条需要留意` : ''}`}>
                <ul className="board-timeline">
                  {group.records.map(r => (
                    <li key={r.revision_id} className={r.flags.length ? 'is-flagged' : undefined}>
                      <span className="board-time">{shortTime(r.occurred_at)}</span>
                      <span className="board-what"><b>{kindNames[r.record_kind] ?? r.record_kind}</b><span>{amount(r)}</span></span>
                      <span className="board-tags">{r.flags.length > 0 && <Pill tone="crit">需要留意</Pill>}</span>
                      {/* 标红原因审核人必须读完：整句换行显示，不截断 */}
                      {r.flags.map(f => <p key={f.code} className="board-flag">{f.message}</p>)}
                      {r.note && <p className="board-note">{r.note}</p>}
                    </li>
                  ))}
                </ul>
                <div className="board-review__foot">
                  {flagged.length > 0 && (
                    <Checkbox label="我已看过标红的记录，一起确认" checked={Boolean(includeFlagged[key])}
                      onChange={e => setIncludeFlagged({ ...includeFlagged, [key]: e.target.checked })} />
                  )}
                  <Button variant="primary" loading={busy === key} disabled={!chosen.length} onClick={() => void confirm(group, chosen)}>
                    {busy === key ? '确认中…' : `确认这 ${chosen.length} 条`}
                  </Button>
                </div>
              </Card>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
