// 平台“进出库”：库存、进货、出库三个标签；核对页打开时占整页。只有平台超级管理员能进。
import { useCallback, useEffect, useState } from 'react'
import { confirmLeave } from '../companySelection'
import { PageHeader, tabPanelProps, Tabs } from '../design'
import { param, writeParam } from '../platformOps/ops.api'
import { DeviceDrawer } from './DeviceDrawer'
import { Inventory } from './Inventory'
import { Labels, type LabelItem } from './Labels'
import { Receipts } from './Receipts'
import { Review, type ReviewStart } from './Review'
import { Shipments } from './Shipments'
import { SlipDrawer } from './SlipDrawer'
import { isDevice, stockApi, type Purpose } from './stock.api'
import './stock.css'

const TABS = [{ key: 'inventory', label: '库存' }, { key: 'receipts', label: '进货' }, { key: 'shipments', label: '出库' }]
const tabOf = (purpose: Purpose) => purpose === 'RECEIPT' ? 'receipts' : 'shipments'

export default function StockPage() {
  const [tab, setTab] = useState(() => TABS.find(item => item.key === param('stock_tab'))?.key ?? 'inventory')
  const [review, setReview] = useState<ReviewStart | null>(null), [revision, setRevision] = useState(0), [canRead, setCanRead] = useState(false), [parts, setParts] = useState<ReadonlySet<string> | null>(null)
  const [slip, setSlip] = useState<{ purpose: Purpose; id: string } | null>(null), [device, setDevice] = useState(''), [labels, setLabels] = useState<LabelItem[] | null>(null)
  const changed = useCallback(() => setRevision(value => value + 1), [])
  // 只用来决定显不显示“重新识别”、哪些是配件不算台数；读不到就不显示、不按台数排
  useEffect(() => { let live = true; stockApi.models().then(data => { if (live) { setCanRead(data.recognition_enabled); setParts(new Set(data.items.filter(model => !isDevice(model.kind)).map(model => model.name))) } }, () => { /* 按没打开处理 */ }); return () => { live = false } }, [revision])
  const show = (next: string) => { if (!confirmLeave()) return; setTab(next); writeParam('stock_tab', next) }
  const openSlip = (purpose: Purpose, id: string) => {
    // 从设备里点进另一张单，原来那张改了没保存先问
    if (slip && slip.id !== id && !confirmLeave()) return
    setDevice(''); setSlip({ purpose, id })
  }
  const startReview = (start: ReviewStart) => { setSlip(null); setDevice(''); setReview(start); window.scrollTo(0, 0) }
  const finish = (purpose: Purpose, id: string) => { setReview(null); setTab(tabOf(purpose)); writeParam('stock_tab', tabOf(purpose)); changed(); openSlip(purpose, id) }

  return <div className="stock">
    {review ? <Review start={review} onBack={() => { setReview(null); changed() }} onDone={id => finish(review.purpose, id)} /> : <>
      <PageHeader title="进出库" />
      <Tabs label="进出库" idPrefix="stock" items={TABS} value={tab} onChange={show} />
      <section {...tabPanelProps('stock', tab)}>
        {tab === 'inventory' ? <Inventory revision={revision} onDevice={setDevice} />
          : tab === 'receipts' ? <Receipts revision={revision} canRead={canRead} parts={parts} onReview={startReview} onOpen={id => openSlip('RECEIPT', id)} />
            : <Shipments revision={revision} canRead={canRead} parts={parts} onReview={startReview} onOpen={id => openSlip('SHIPMENT', id)} />}
      </section>
    </>}
    {slip && <SlipDrawer key={slip.id} purpose={slip.purpose} id={slip.id} onClose={() => setSlip(null)} onChanged={changed} onDevice={setDevice} onPrint={setLabels}
      onAgain={from => startReview({ purpose: slip.purpose, documentId: from.document_id, from })} />}
    {device && <DeviceDrawer key={device} code={device} onClose={() => setDevice('')} onChanged={changed} onSlip={openSlip} onPrint={setLabels} />}
    {labels && <Labels items={labels} onClose={() => setLabels(null)} />}
  </div>
}
