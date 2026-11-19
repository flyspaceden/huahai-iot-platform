import { useCallback, useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Card, EmptyState, ErrorState, Loading, Select } from '../design'
import { plainError, pondApi, type FeedSource, type UnreconciledFeed } from './api'
import { shortTime } from './time'

interface Props { client: FarmClient; org: string; onChanged: () => void }

/** 仓管核销：给现场记的喂料选上实际领用的批号；同一笔记录作为更正保存，不会重复计量。 */
export default function FeedReconcile({ client, org, onChanged }: Props) {
  const [items, setItems] = useState<UnreconciledFeed[] | null>(null)
  const [sources, setSources] = useState<Record<string, FeedSource[]>>({})
  const [picked, setPicked] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const load = useCallback(async () => {
    setError('')
    try { setItems((await pondApi.unreconciled(client, org)).items) }
    catch (reason) { setError(plainError(reason, '待核销喂料没有读取成功。')) }
  }, [client, org])
  useEffect(() => { void load() }, [load])

  // 列表出来就把各塘可选的领料批号一起读好，用户直接选，不用先点开等加载。
  useEffect(() => {
    if (!items) return
    const units = [...new Set(items.map(i => i.unit_id))].filter(u => !sources[u])
    for (const unitId of units) {
      pondApi.feedSources(client, org, unitId)
        .then(result => setSources(prev => ({ ...prev, [unitId]: result.items })))
        .catch(reason => setError(plainError(reason, '领料记录没有读取成功。')))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items, client, org])

  async function reconcile(item: UnreconciledFeed) {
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
      setNotice(`${item.unit_name ?? ''} ${item.feed_name} ${Number(item.quantity_kg)} 公斤：已核销到批号 ${source.lot_number}`)
      await load()
      onChanged()
    } catch (reason) {
      setError(plainError(reason))
    } finally {
      setBusy('')
    }
  }

  if (error && !items) return <ErrorState title="没有读取成功" message={error} onRetry={() => void load()} compact />
  if (!items) return <Loading label="正在读取待核销喂料…" />
  const records = [...new Map(items.map(i => [i.record_id, i])).values()]
  return (
    <section className="board-panel" aria-label="待核销喂料">
      <p className="board-muted">现场喂料先记下来，仓管在这里选上实际领用的批号即可。不核销也不影响现场记录和统计。</p>
      {notice && <p className="board-notice" role="status">{notice}</p>}
      {error && <p className="board-error" role="alert">{error}</p>}
      {!records.length && <EmptyState title="没有待核销的喂料" compact />}
      <ul className="board-review">
        {records.map(item => {
          const options = sources[item.unit_id]
          return (
            <li key={item.record_id}>
              <Card title={item.unit_name ?? '未命名塘'} headingLevel={3}
                description={`${shortTime(item.occurred_at)} · ${item.feed_name} ${Number(item.quantity_kg)} 公斤`}>
                <div className="board-reconcile">
                  <Select label="用的是哪批饲料" value={picked[item.record_id] ?? ''} disabled={!options?.length}
                    placeholder={options ? (options.length ? '请选择' : '这口塘还没有领料记录，请先在仓库登记领料') : '读取中…'}
                    onChange={e => setPicked({ ...picked, [item.record_id]: e.target.value })}
                    options={(options ?? []).map(s => ({
                      value: s.source_id,
                      label: `${[s.brand, s.feed_name].filter(Boolean).join(' ')} · 批号 ${s.lot_number} · ${shortTime(s.occurred_at)} 领 ${Number(s.source_quantity_kg)} 公斤`,
                    }))} />
                  <Button variant="primary" loading={busy === item.record_id} disabled={!picked[item.record_id]} onClick={() => void reconcile(item)}>
                    {busy === item.record_id ? '核销中…' : '核销'}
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
