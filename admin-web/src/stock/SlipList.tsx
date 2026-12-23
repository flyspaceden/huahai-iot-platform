// 进货、出库两个标签的骨架：拍单、手工填、待核对的单据、开过的单。
import { useEffect, useState, type ReactNode } from 'react'
import { Button, ErrorState, ListFrame, Loading, Pill, useListView } from '../design'
import { uiError } from '../uiError'
import { DocumentQueue } from './DocumentQueue'
import { moneyText, quantityText, sumMoney } from './money'
import type { ReviewStart } from './Review'
import { METHODS, slipTotal, type Doc, type Method, type Purpose, type ReceiptRow, type ShipmentRow } from './stock.api'
import { UploadDocument } from './UploadDocument'

/** parts：配件的名称，算台数时不算它们；还没读到型号时是 null。 */
export type SlipListProps = { revision: number; canRead: boolean; parts: ReadonlySet<string> | null; onReview: (start: ReviewStart) => void; onOpen: (id: string) => void }
type Row = { id: string; no: string; who: string | null; on: string; method?: Method }
export function SlipList<T extends ReceiptRow | ShipmentRow>({ purpose, revision, canRead, parts, onReview, onOpen, load, row, emptyText, actions }: SlipListProps & {
  purpose: Purpose; load: () => Promise<T[]>; row: (slip: T) => Row; emptyText: string; actions?: ReactNode
}) {
  const [slips, setSlips] = useState<T[] | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0)
  const [uploading, setUploading] = useState<{ existing?: Doc } | null>(null)
  useEffect(() => {
    let live = true
    load().then(rows => { if (live) { setSlips(rows); setError('') } }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [load, revision, attempt])
  const units = (slip: T) => Number(sumMoney(slip.summary.filter(item => !parts?.has(item.model_name)).map(item => item.quantity)))
  const total = (slip: T) => slipTotal(slip.total_amount, slip.lines_total, slip.total_complete), party = purpose === 'RECEIPT' ? '供货方' : '收货方'
  const list = useListView(slips, {
    id: purpose === 'RECEIPT' ? 'stock.receipts' : 'stock.shipments',
    text: slip => [row(slip).no, row(slip).who, slip.contract_no, ...slip.summary.map(item => item.model_name)],
    filters: {
      time: { all: '全部时间', kind: 'time', of: slip => row(slip).on },
      ...(purpose === 'SHIPMENT' ? { method: { all: '全部方式', of: (slip: T) => row(slip).method, options: Object.entries(METHODS).map(([value, label]) => ({ value, label })) } } : {}),
      status: { all: '全部', label: '状态', kind: 'chips', of: slip => slip.status, options: [{ value: 'ACTIVE', label: '有效' }, { value: 'VOID', label: '作废' }] },
    },
    sorts: {
      on: { label: '日期', of: slip => row(slip).on, first: 'desc' },
      amount: { label: '金额', of: slip => { const { amount } = total(slip); return amount === null ? null : Number(amount) }, first: 'desc' },
      ...(parts ? { units: { label: '台数', of: units, first: 'desc' as const } } : {}),
    }, sort: { key: 'on', dir: 'desc' },
  })
  return <div className="stock-tab">
    <div className="stock-start"><Button variant="primary" onClick={() => setUploading({})}>拍单 / 上传</Button><Button onClick={() => onReview({ purpose, documentId: null })}>手工填</Button>{actions}</div>
    <DocumentQueue purpose={purpose} revision={revision + attempt} canRead={canRead} onReview={doc => onReview({ purpose, documentId: doc.document_id })} onResume={existing => setUploading({ existing })} />
    {error && !slips ? <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} /> : !slips ? <Loading label="正在读取…" /> : <ListFrame list={list} label={purpose === 'RECEIPT' ? '进货单' : '出库单'} unit="张" search={`单号、合同号、${party}、型号`} sortable empty={emptyText}><ul className="stock-rows">
      {list.rows.map(slip => { const { id, no, who, on } = row(slip), { label, amount } = total(slip); return <li key={id} className="stock-row stock-row--slip" data-void={slip.status === 'VOID' || undefined}>
        <span><button type="button" className="stock-row__open" onClick={() => onOpen(id)}>{no}</button><small>{on}</small></span>
        <span>{who ?? '–'}{slip.contract_no && <small>合同 {slip.contract_no}</small>}</span>
        <span>{slip.summary.map(item => `${item.model_name}×${quantityText(item.quantity)}`).join('，')}{parts && slip.summary.length > 1 && units(slip) > 0 && <small>共 {units(slip)} 台</small>}</span>
        <span className="stock-row__money">{slip.status === 'VOID' ? <Pill tone="neutral">作废</Pill> : <>{label === '合同' ? '合同 ' : label && <small>{label}</small>}{moneyText(amount)}</>}</span>
      </li> })}
    </ul></ListFrame>}
    {slips && error && <p role="alert" className="stock-error">{error}</p>}
    {uploading && <UploadDocument purpose={purpose} existing={uploading.existing} onClose={() => { setUploading(null); setAttempt(attempt + 1) }} onDone={doc => { setUploading(null); setAttempt(attempt + 1); if (doc.state === 'READY') onReview({ purpose, documentId: doc.document_id }) }} />}
  </div>
}
