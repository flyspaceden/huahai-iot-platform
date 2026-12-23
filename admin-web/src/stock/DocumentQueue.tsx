// 还没用完的单据：识别中的自动刷新，识别好的去核对，没读出来的重试或手工填。
import { useCallback, useEffect, useState } from 'react'
import { Button, Dialog, ListFrame, Pill, useListView } from '../design'
import { when } from '../devices/box/Line'
import { uiError } from '../uiError'
import { TRY_AGAIN, useCommand } from '../useCommand'
import { stockApi, type Doc, type Purpose, type WaitingDoc } from './stock.api'

const POLL_MS = 3000
const reading = (doc: Doc) => doc.state === 'QUEUED' || doc.state === 'RUNNING'
const UNREADABLE = 'STOCK_DOCUMENT_UNREADABLE'
const FAILURES: Record<string, string> = {
  STOCK_RECOGNITION_FAILED: '没读出来', STOCK_RECOGNITION_INTERRUPTED: '识别中断了', STOCK_DOCUMENT_PAGES: '超过 10 页，没有识别', [UNREADABLE]: '这个文件读不了，请重新拍照上传',
}
/** 接口一次最多给这么多份，新的在前。 */
const MOST = 50
const filesText = (doc: Doc) => doc.files.some(file => file.content_type === 'application/pdf') ? `${doc.files.length} 个文件` : `${doc.files.length} 页`

/** revision 变了就重读；canRead：自动识别开着。 */
export function DocumentQueue({ purpose, revision, canRead, onReview, onResume }: { purpose: Purpose; revision: number; canRead: boolean; onReview: (doc: Doc) => void; onResume: (doc: Doc) => void }) {
  const [docs, setDocs] = useState<WaitingDoc[]>([]), [error, setError] = useState(''), [tick, setTick] = useState(0), [discarding, setDiscarding] = useState<Doc | null>(null)
  const reload = useCallback(() => setTick(value => value + 1), [])
  useEffect(() => {
    let live = true
    stockApi.documents(purpose).then(items => { if (live) { setDocs(items); setError('') } }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [purpose, revision, tick])
  const waiting = docs.some(reading)
  useEffect(() => {
    if (!waiting) return
    const timer = window.setInterval(() => { if (!window.document.hidden) reload() }, POLL_MS)
    return () => window.clearInterval(timer)
  }, [waiting, reload])
  const list = useListView(docs, {
    id: `stock.queue.${purpose}`, size: 10, text: doc => [doc.party_name, doc.created_by_name],
    filters: { state: { all: '全部', label: '状态', kind: 'chips', of: doc => reading(doc) ? 'READING' : doc.state, options: [{ value: 'READY', label: '可以核对' }, { value: 'READING', label: '正在识别' }, { value: 'FAILED', label: '没读出来' }, { value: 'DRAFT', label: '没传完' }] } },
  })
  if (!docs.length) return error ? <p role="alert" className="stock-error">单据没读出来：{error}<Button size="sm" variant="text" onClick={reload}>重新读取</Button></p> : null
  return <section aria-label="待核对"><h2 className="stock-section">待核对</h2>
    <ListFrame list={list} label="单据" unit="份" search="对方名称、上传的人"><ul className="stock-rows">{list.rows.map(doc => <li key={doc.document_id} className="stock-row">
      <span className="stock-row__name">{doc.party_name || (purpose === 'RECEIPT' ? '进货单据' : '出库单据')} {filesText(doc)}<small>{when(doc.created_at)}{doc.created_by_name && ` ${doc.created_by_name}`}</small></span>
      <span>{doc.state === 'READY' ? <Pill tone="ok">可以核对</Pill> : reading(doc) ? <Pill tone="info">正在识别</Pill> : doc.state === 'DRAFT' ? <Pill tone="warn">没传完</Pill> : <Pill tone="crit">{FAILURES[doc.error_code ?? ''] ?? '没读出来'}</Pill>}</span>
      <DocumentActions doc={doc} canRead={canRead} onReview={() => onReview(doc)} onResume={() => onResume(doc)} onDiscard={() => setDiscarding(doc)} onChanged={reload} />
    </li>)}</ul></ListFrame>
    {docs.length >= MOST && <p className="stock-more">只列出最近 {MOST} 份，处理完会接着列</p>}
    {discarding && <DiscardDialog doc={discarding} onClose={() => { setDiscarding(null); reload() }} />}
  </section>
}

function DocumentActions({ doc, canRead, onReview, onResume, onDiscard, onChanged }: { doc: Doc; canRead: boolean; onReview: () => void; onResume: () => void; onDiscard: () => void; onChanged: () => void }) {
  const retry = useCommand<Doc>(key => stockApi.documentStep(doc.document_id, 'retry', doc.version, key), async () => { onChanged(); return undefined }, TRY_AGAIN)
  return <span className="stock-row__actions">
    {doc.state === 'READY' && <Button variant="primary" onClick={onReview}>去核对</Button>}
    {reading(doc) && <Button onClick={onReview}>不等了，手工填</Button>}
    {doc.state === 'DRAFT' && <Button variant="primary" onClick={onResume}>接着传</Button>}
    {doc.state === 'FAILED' && <>{canRead && doc.error_code !== UNREADABLE && <Button loading={retry.busy} onClick={() => { void retry.run().then(saved => { if (saved) onChanged() }) }}>重新识别</Button>}<Button variant="primary" disabled={retry.busy} onClick={onReview}>手工填</Button></>}
    <Button variant="text" onClick={onDiscard}>不要了</Button>
    {retry.error && <span role="alert" className="stock-error">{retry.error}</span>}
  </span>
}

function DiscardDialog({ doc, onClose }: { doc: Doc; onClose: () => void }) {
  const [version, setVersion] = useState(doc.version)
  const { run, busy, uncertain, error } = useCommand<Doc>(key => stockApi.documentStep(doc.document_id, 'discard', version, key), async () => {
    const latest = await stockApi.document(doc.document_id)
    setVersion(latest.version)
    return latest.state === 'DISCARDED' ? latest : undefined
  }, TRY_AGAIN)
  return <Dialog open role="alertdialog" title="这份单据不要了？" onClose={onClose} closeDisabled={busy || uncertain}
    footer={<><Button disabled={busy || uncertain} onClick={onClose}>留着</Button><Button variant="danger" loading={busy} onClick={() => { void run().then(saved => { if (saved) onClose() }) }}>不要了</Button></>}>
    {error && <p role="alert" className="stock-error">{error}</p>}
  </Dialog>
}
