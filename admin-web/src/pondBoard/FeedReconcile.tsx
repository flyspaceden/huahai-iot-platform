import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Card, ErrorState, ListFrame, Select, timeValue, useListView } from '../design'
import { plainError, pondApi, type FeedSource, type UnreconciledFeed } from './api'
import { recordTime } from './time'

interface Props { client: FarmClient; org: string; stationId?: string; onChanged: () => void }

/** 一笔喂料：可能用了几种料，几行合成一笔，一起核销。 */
interface Feeding { record_id: string; unit_id: string; unit_name: string | null; occurred_at: string; lines: UnreconciledFeed[] }
function feedings(items: UnreconciledFeed[]): Feeding[] {
  const found = new Map<string, Feeding>()
  for (const item of items) {
    const same = found.get(item.record_id)
    if (same) same.lines.push(item)
    else found.set(item.record_id, { record_id: item.record_id, unit_id: item.unit_id, unit_name: item.unit_name, occurred_at: item.occurred_at, lines: [item] })
  }
  return [...found.values()]
}
const feedText = (feeding: Feeding) => feeding.lines.map(line => `${line.feed_name} ${Number(line.quantity_kg)} 公斤`).join('、')

/** 仓管核销：给现场记的喂料选上实际领用的批号；同一笔记录作为更正保存，不会重复计量。 */
export default function FeedReconcile({ client, org, stationId, onChanged }: Props) {
  const place = `${org}|${stationId ?? ''}`
  const [loaded, setLoaded] = useState<{ place: string; items: UnreconciledFeed[]; more: boolean } | null>(null)
  const items = loaded?.place === place ? loaded.items : null
  const [sources, setSources] = useState<Record<string, FeedSource[]>>({})
  const [picked, setPicked] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const asked = useRef(0)
  const load = useCallback(async () => {
    const turn = ++asked.current
    setError('')
    try {
      const result = await pondApi.unreconciled(client, org, stationId)
      if (turn === asked.current) setLoaded({ place, items: result.items, more: Boolean(result.has_more) })
    } catch (reason) { if (turn === asked.current) setError(plainError(reason, '待核销喂料没有读取成功。')) }
  }, [client, org, stationId, place])
  useEffect(() => { void load() }, [load])

  // 选好没提交的批号（picked）按记录存在这里，翻页、筛选、换基地都不丢
  const records = useMemo(() => items && feedings(items), [items])
  const list = useListView(records, {
    id: 'pondBoard.feed', scope: place,
    text: feeding => [feeding.unit_name, ...feeding.lines.map(line => line.feed_name)],
    filters: { time: { all: '全部时间', kind: 'time', of: feeding => feeding.occurred_at } },
    sorts: {
      occurred_at: { label: '喂料时间', of: feeding => timeValue(feeding.occurred_at) },
      unit: { label: '塘名', of: feeding => feeding.unit_name },
    },
    sort: { key: 'occurred_at', dir: 'asc' },
  })

  // 这一页一出来就把页上各塘可选的领料批号读好，用户直接选，不用先点开等加载；每口塘只读一次。
  const reading = useRef(new Set<string>())
  const [missed, setMissed] = useState<Record<string, boolean>>({})
  const [attempt, setAttempt] = useState(0)
  const units = [...new Set(list.rows.map(feeding => feeding.unit_id))].join('|')
  useEffect(() => {
    for (const unitId of units.split('|').filter(id => id && !reading.current.has(id))) {
      reading.current.add(unitId)
      setMissed(prev => ({ ...prev, [unitId]: false }))
      pondApi.feedSources(client, org, unitId)
        .then(result => setSources(prev => ({ ...prev, [unitId]: result.items })))
        .catch(() => { reading.current.delete(unitId); setMissed(prev => ({ ...prev, [unitId]: true })) })
    }
  }, [units, client, org, records, attempt])

  async function reconcile(item: Feeding) {
    const source = sources[item.unit_id]?.find(s => s.source_id === picked[item.record_id])
    if (!source) { setError('请先选择这笔喂料用的是哪批饲料'); return }
    setBusy(item.record_id)
    setError('')
    setNotice('')
    try {
      const record = await pondApi.record(client, org, item.record_id)
      const payload = { ...record.payload }
      const lines = (payload.feed_items as Array<{ quantity_kg: string }> | undefined) ?? []
      delete payload.feed_items
      payload.feeds = lines.map(line => ({
        issue_line_id: source.issue_line_id,
        source_binding_revision_id: source.source_binding_revision_id,
        ...(source.allocation_id ? { allocation_id: source.allocation_id, allocation_revision_id: source.allocation_revision_id } : {}),
        lot_id: source.lot_id,
        quantity_kg: line.quantity_kg,
      }))
      await pondApi.correct(client, org, item.record_id, record.record.current_version, '饲料核销', payload)
      setNotice(`${item.unit_name ?? ''} ${feedText(item)}：已核销到批号 ${source.lot_number}`)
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
    <section className="board-panel" aria-label="待核销喂料">
      <p className="board-muted">现场喂料先记下来，仓管在这里选上实际领用的批号即可。不核销也不影响现场记录和统计。</p>
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {error && <p className="board-error" role="alert">{error}</p>}
      {items && loaded?.more && <p className="board-muted">只显示最早的 {records?.length} 笔，核销后会继续出现。</p>}
      <ListFrame list={list} label="待核销喂料" unit="笔" search="塘名、饲料名" sortable empty="没有待核销的喂料">
      <ul className="board-review board-feeds">
        {list.rows.map(item => {
          const options = sources[item.unit_id]
          return (
            <li key={item.record_id}>
              <Card title={item.unit_name ?? '未命名塘'} headingLevel={3}
                description={`${recordTime(item.occurred_at)} · ${feedText(item)}`}>
                <div className="board-reconcile">
                  <Select label="用的是哪批饲料" value={picked[item.record_id] ?? ''} disabled={!options?.length}
                    placeholder={options ? (options.length ? '选用的是哪批饲料' : '这口塘还没有领料记录，请先在仓库登记领料') : missed[item.unit_id] ? '领料记录没有读取成功' : '读取中…'}
                    onChange={e => setPicked({ ...picked, [item.record_id]: e.target.value })}
                    options={(options ?? []).map(s => ({
                      value: s.source_id,
                      label: `${[s.brand, s.feed_name].filter(Boolean).join(' ')} · 批号 ${s.lot_number} · ${recordTime(s.occurred_at)} 领 ${Number(s.source_quantity_kg)} 公斤`,
                    }))} />
                  {!options && missed[item.unit_id] ? <Button onClick={() => setAttempt(n => n + 1)}>重新读取</Button>
                    : <Button variant="primary" loading={busy === item.record_id} disabled={!picked[item.record_id]} onClick={() => void reconcile(item)}>
                      {busy === item.record_id ? '核销中…' : '核销'}
                    </Button>}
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
