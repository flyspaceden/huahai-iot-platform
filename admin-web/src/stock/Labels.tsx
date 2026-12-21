// 打印标签：一台一张，二维码里只有编号。打印时页面别的内容都不出现（样式在 stock.css 的 @media print）。
import { useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import QRCode from 'qrcode'
import { Button, Dialog, Segmented } from '../design'

export type LabelItem = { code: string; model: string }
function qrSource(text: string): string {
  let svg = ''
  QRCode.toString(text, { type: 'svg', margin: 0, errorCorrectionLevel: 'M' }, (_error, out) => { svg = out ?? '' })
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}
const Label = ({ item }: { item: LabelItem & { qr: string } }) => <div className="stock-label" data-long={item.code.length > 11 || undefined}><strong>{item.code}</strong><img src={item.qr} alt={`二维码 ${item.code}`} /><span>{item.model}</span></div>

export function Labels({ items, onClose }: { items: LabelItem[]; onClose: () => void }) {
  const [paper, setPaper] = useState('label')
  const labels = useMemo(() => items.map(item => ({ ...item, qr: qrSource(item.code) })), [items])
  return <>
    <Dialog open title={`打印标签 ${items.length} 张`} onClose={onClose} footer={<><Button onClick={onClose}>关闭</Button><Button variant="primary" onClick={() => window.print()}>打印</Button></>}>
      <div className="stock-print-setup">
        <Segmented label="纸张" options={[{ value: 'label', label: '40×30 毫米' }, { value: 'a4', label: 'A4 纸' }]} value={paper} onChange={setPaper} />
        <Label item={labels[0]} />
      </div>
    </Dialog>
    {createPortal(<div className="stock-print" data-paper={paper} aria-hidden="true">{labels.map(item => <Label key={item.code} item={item} />)}</div>, document.body)}
  </>
}
