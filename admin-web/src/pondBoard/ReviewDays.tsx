import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Card, Checkbox, ErrorState, ListFrame, Pill, Segmented, compareValues, useListView } from '../design'
import { plainError, pondApi, type ReviewDay, type ReviewRecord } from './api'
import { kindNames } from './PondDetailDrawer'
import { shortTime } from './time'

function amount(r: ReviewRecord) {
  if (r.record_kind === 'FEED') return r.feed_kg ? `${Number(r.feed_kg)} 公斤` : ''
  return [r.count && `${Number(r.count)} 尾`, r.weight_kg && `${Number(r.weight_kg)} 公斤`].filter(Boolean).join(' / ')
}

interface Props { client: FarmClient; org: string; stationId?: string; onChanged: () => void }

/** 看多久以内的：接口最多往前给 62 天。 */
const ranges = [7, 30, 62].map(days => ({ value: String(days), label: `近 ${days} 天` }))
const keyOf = (group: ReviewDay) => group.unit_id + group.date

export default function ReviewDays({ client, org, stationId, onChanged }: Props) {
  const [days, setDays] = useState('7')
  const place = `${org}|${stationId ?? ''}`, about = `${place}|${days}`
  const [loaded, setLoaded] = useState<{ about: string; items: ReviewDay[] } | null>(null)
  const items = loaded?.about === about ? loaded.items : null
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [includeFlagged, setIncludeFlagged] = useState<Record<string, boolean>>({})

  const asked = useRef(0)
  const load = useCallback(async () => {
    const turn = ++asked.current
    setError('')
    try {
      const result = await pondApi.reviewDays(client, org, stationId, Number(days))
      if (turn === asked.current) setLoaded({ about, items: result.items })
    } catch (reason) { if (turn === asked.current) setError(plainError(reason, '待确认记录没有读取成功。')) }
  }, [client, org, stationId, days, about])
  useEffect(() => { void load() }, [load])

  // 一口塘一天是一组，按组翻页：确认的就是这一组里看到的全部，不会拆到两页
  const groups = useMemo(() => items && [...items].sort((a, b) => compareValues(a.unit_name, b.unit_name, 'asc')), [items])
  const names = useMemo(() => new Map(items?.map(group => [group.unit_id, group.unit_name ?? '未命名塘'])), [items])
  const dates = useMemo(() => [...new Set(items?.map(group => group.date))].sort().reverse().map(date => ({ value: date, label: date })), [items])
  const list = useListView(groups, {
    id: 'pondBoard.review', scope: place, size: 10,
    filters: {
      unit: { all: '全部塘', of: group => group.unit_id, text: id => names.get(id) ?? '未命名塘' },
      date: { all: '全部日期', of: group => group.date, options: dates },
    },
    sorts: {
      date: { label: '日期', of: group => group.date, first: 'desc' },
      flagged: { label: '需要留意的条数', of: group => group.flagged_count, first: 'desc' },
      unit: { label: '塘名', of: group => group.unit_name },
    },
    sort: { key: 'date', dir: 'desc' },
  })

  async function confirm(group: ReviewDay, records: ReviewRecord[]) {
    const key = keyOf(group)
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
  return (
    <section className="board-panel" aria-label="待确认记录">
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {error && <p className="board-error" role="alert">{error}</p>}
      <ListFrame list={list} label="待确认记录" unit="组" sortable always empty={`最近 ${days} 天没有需要你确认的记录`}
        tools={<Segmented label="看多久以内的" value={days} onChange={setDays} options={ranges} />}>
      <ul className="board-review">
        {list.rows.map(group => {
          const key = keyOf(group)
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
      </ListFrame>
    </section>
  )
}
