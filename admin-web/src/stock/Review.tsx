// 核对页：读好单据、型号、收货方再打开表单，能自动填的一打开就已经填好。没有单据时就是手工填。
import { useCallback, useEffect, useState } from 'react'
import { confirmLeave } from '../companySelection'
import { Button, ErrorState, Loading } from '../design'
import { uiError } from '../uiError'
import { DocumentViewer } from './DocumentViewer'
import { ReceiptForm } from './ReceiptForm'
import { ShipmentForm } from './ShipmentForm'
import { stockApi, type Company, type Customer, type DocDetail, type Models, type Purpose, type Receipt, type Shipment } from './stock.api'

/** 照哪张单来：有效的单是再开一批，作废的单是重录。 */
export type ReviewStart = { purpose: Purpose; documentId: string | null; from?: Receipt | Shipment }
type Loaded = { doc: DocDetail | null; stock: Models; companies: Company[]; customers: Customer[] }

export function Review({ start, onBack, onDone }: { start: ReviewStart; onBack: () => void; onDone: (id: string) => void }) {
  const { purpose, documentId, from } = start
  const [data, setData] = useState<Loaded | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0), [fileNo, setFileNo] = useState<number>()
  useEffect(() => {
    let live = true
    setError('')
    const shipping = purpose === 'SHIPMENT'
    Promise.all([documentId ? stockApi.document(documentId) : null, stockApi.models(), shipping ? stockApi.companies() : [], shipping ? stockApi.customers() : []])
      .then(([doc, stock, companies, customers]) => { if (live) setData({ doc, stock, companies, customers }) }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [documentId, purpose, attempt])
  const doc = data?.doc ?? null
  const focusPage = useCallback((pageNo: number) => setFileNo(doc?.recognized?.pages.find(page => page.page_no === pageNo)?.file_no), [doc])
  const viewer = doc && doc.files.length > 0 ? <DocumentViewer documentId={doc.document_id} files={doc.files} fileNo={fileNo} /> : null
  return <>
    <Button className="stock-back" variant="text" onClick={() => { if (confirmLeave()) onBack() }}>返回</Button>
    <h1 className="stock-title">{purpose === 'RECEIPT' ? '进货' : '出库'}{documentId ? '核对' : ''}</h1>
    {error ? <ErrorState message={error} onRetry={() => setAttempt(attempt + 1)} /> : !data ? <Loading label="正在读取…" />
      : purpose === 'RECEIPT' ? <ReceiptForm doc={doc} from={from as Receipt | undefined} stock={data.stock} viewer={viewer} onFocusPage={focusPage} onDone={saved => onDone(saved.receipt_id)} />
        : <ShipmentForm doc={doc} from={from as Shipment | undefined} stock={data.stock} companies={data.companies} customers={data.customers} viewer={viewer} onFocusPage={focusPage} onDone={saved => onDone(saved.shipment_id)} />}
  </>
}
