// 进货、出库两个标签的骨架：拍单、手工填、待核对的单据、开过的单。
import { useEffect, useState, type ReactNode } from 'react'
import { Button, EmptyState, ErrorState, Loading, Pill } from '../design'
import { uiError } from '../uiError'
import { DocumentQueue } from './DocumentQueue'
import { moneyText, quantityText } from './money'
import type { ReviewStart } from './Review'
import { slipTotal, type Doc, type Page, type Purpose, type ReceiptRow, type ShipmentRow } from './stock.api'
import { UploadDocument } from './UploadDocument'

export type SlipListProps = { revision: number; canRead: boolean; onReview: (start: ReviewStart) => void; onOpen: (id: string) => void }
export function SlipList<T extends ReceiptRow | ShipmentRow>({ purpose, revision, canRead, onReview, onOpen, load, row, emptyText, actions }: SlipListProps & {
  purpose: Purpose; load: (after?: string) => Promise<Page<T>>; row: (slip: T) => { id: string; no: string; who: ReactNode }; emptyText: string; actions?: ReactNode
}) {
  const [slips, setSlips] = useState<Page<T> | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [more, setMore] = useState(false)
  const [uploading, setUploading] = useState<{ existing?: Doc } | null>(null)
  useEffect(() => {
    let live = true
    load().then(page => { if (live) { setSlips(page); setError('') } }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [load, revision, attempt])
  const loadMore = async () => {
    if (!slips?.next || more) return
    setMore(true)
    try { const page = await load(slips.next); setSlips({ items: [...slips.items, ...page.items], next: page.next }); setError('') } catch (reason) { setError(uiError(reason)) } finally { setMore(false) }
  }
  return <div className="stock-tab">
    <div className="stock-start"><Button variant="primary" onClick={() => setUploading({})}>拍单 / 上传</Button><Button onClick={() => onReview({ purpose, documentId: null })}>手工填</Button>{actions}</div>
    <DocumentQueue purpose={purpose} revision={revision + attempt} canRead={canRead} onReview={doc => onReview({ purpose, documentId: doc.document_id })} onResume={existing => setUploading({ existing })} />
    {error && !slips ? <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} /> : !slips ? <Loading label="正在读取…" /> : !slips.items.length ? <EmptyState title={emptyText} /> : <ul className="stock-rows">
      {slips.items.map(slip => { const { id, no, who } = row(slip), { label, amount } = slipTotal(slip.total_amount, slip.lines_total, slip.total_complete); return <li key={id} className="stock-row stock-row--slip" data-void={slip.status === 'VOID' || undefined}>
        <button type="button" className="stock-row__open" onClick={() => onOpen(id)}>{no}</button>
        <span>{who}{slip.contract_no && <small>合同 {slip.contract_no}</small>}</span>
        <span>{slip.summary.map(item => `${item.model_name}×${quantityText(item.quantity)}`).join('，')}</span>
        <span className="stock-row__money">{slip.status === 'VOID' ? <Pill tone="neutral">作废</Pill> : <>{label === '合同' ? '合同 ' : label && <small>{label}</small>}{moneyText(amount)}</>}</span>
      </li> })}
    </ul>}
    {slips && error && <p role="alert" className="stock-error">{error}</p>}
    {slips?.next && <Button className="stock-more" loading={more} onClick={() => { void loadMore() }}>看更多</Button>}
    {uploading && <UploadDocument purpose={purpose} existing={uploading.existing} onClose={() => { setUploading(null); setAttempt(attempt + 1) }} onDone={doc => { setUploading(null); setAttempt(attempt + 1); if (doc.state === 'READY') onReview({ purpose, documentId: doc.document_id }) }} />}
  </div>
}
