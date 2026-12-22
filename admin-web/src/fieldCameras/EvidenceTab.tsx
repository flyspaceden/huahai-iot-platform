// 摄像头设置里的“存证”：每天一个摘要，点“核对”重新算一遍，看照片和结论有没有被改过、换过。
import { useEffect, useState } from 'react'
import { Button, ErrorState, Loading, Table, type TableColumn } from '../design'
import Identifier from '../Identifier'
import { cameraError, type CameraApi, type EvidenceDay } from './api'
import { checkLines } from './aiText'

type Outcome = { busy?: boolean; lines?: string[]; error?: string }

export function EvidenceTab({ api }: { api: CameraApi }) {
  const [days, setDays] = useState<EvidenceDay[]>([]), [before, setBefore] = useState<string | null>(null), [next, setNext] = useState<string | null>(null)
  const [loading, setLoading] = useState(true), [error, setError] = useState(''), [attempt, setAttempt] = useState(0)
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({})
  useEffect(() => {
    const abort = new AbortController()
    setLoading(true); setError('')
    api.evidence(before, abort.signal).then(page => {
      if (abort.signal.aborted) return
      setDays(previous => [...previous, ...page.items.filter(item => !previous.some(old => old.day === item.day))])
      setNext(page.next_before); setLoading(false)
    }, reason => { if (!abort.signal.aborted) { setError(cameraError(reason)); setLoading(false) } })
    return () => abort.abort()
  }, [api, before, attempt])
  async function check(day: string) {
    const put = (outcome: Outcome) => setOutcomes(previous => ({ ...previous, [day]: outcome }))
    put({ busy: true })
    try {
      const lines = checkLines(await api.evidenceCheck(day))
      put(lines.length ? { lines } : { error: '核对结果没有读全，请重试。' })
    } catch (reason) { put({ error: cameraError(reason) }) }
  }
  const columns: TableColumn<EvidenceDay>[] = [
    { key: 'day', title: '日期', width: 116 },
    { key: 'photo_count', title: '照片', width: 64, align: 'right' },
    { key: 'judgment_count', title: '结论', width: 64, align: 'right' },
    { key: 'digest', title: '摘要', width: 212, render: row => <Identifier value={row.digest} label="摘要" /> },
    { key: 'check', title: '核对', minWidth: 230, render: row => {
      const outcome = outcomes[row.day] ?? {}
      return <div className="field-cameras-check">
        <Button size="sm" loading={outcome.busy} onClick={() => void check(row.day)}>核对</Button>
        <div role="status">{outcome.lines?.map(line => <span key={line} data-bad={line.startsWith('对不上') || undefined} data-good={line === '对得上' || undefined}>{line}</span>)}{outcome.error && <span>{outcome.error}</span>}</div>
      </div>
    } },
  ]
  return <>
    {(days.length > 0 || !loading && !error) && <Table className="field-cameras-evidence" label="存证" columns={columns} rows={days} rowKey="day" emptyText="还没有摘要" rowTone={row => outcomes[row.day]?.lines?.some(line => line.startsWith('对不上')) ? 'crit' : undefined} />}
    {loading && <Loading compact label="正在读取存证…" />}
    {error && <ErrorState compact title="存证没有读取成功" message={error} onRetry={() => setAttempt(value => value + 1)} />}
    {!loading && !error && next && <Button onClick={() => setBefore(next)}>更早</Button>}
  </>
}
