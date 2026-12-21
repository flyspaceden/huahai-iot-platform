// 改型号：名称、厂家、停用；配件多一个盘点。
import { useState } from 'react'
import { Button, Checkbox, Drawer, NumberField, Segmented, TextField } from '../design'
import { reasonOf, useCommand } from '../useCommand'
import { LIMITS } from './match'
import { quantityText, readQuantity } from './money'
import { stockApi, type Model } from './stock.api'

export function ModelDialog({ model, reload, onClose, onSaved }: { model: Model; reload: () => Promise<Model[]>; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(model.name), [maker, setMaker] = useState(model.manufacturer), [active, setActive] = useState(model.status === 'ACTIVE'), [version, setVersion] = useState(model.version)
  const [sign, setSign] = useState('-'), [count, setCount] = useState(''), [reason, setReason] = useState('')
  const { run, busy, uncertain, error } = useCommand<Model>(), locked = busy || uncertain, part = model.kind === 'PART', quantity = readQuantity(count, false), [left, setLeft] = useState(model.in_stock)
  const status = active ? 'ACTIVE' as const : 'DISABLED' as const
  const changes = { ...(name.trim() !== model.name ? { name: name.trim() } : {}), ...(maker.trim() !== model.manufacturer ? { manufacturer: maker.trim() } : {}), ...(status !== model.status ? { status } : {}) }
  const save = async () => {
    if (!Object.keys(changes).length) return onClose()
    if (await run(key => stockApi.updateModel(model.model_id, { ...changes, expected_version: version }, key), async () => { setVersion((await reload()).find(item => item.model_id === model.model_id)?.version ?? version); return undefined })) onSaved()
  }
  const adjust = async () => { if (quantity && reason.trim() && await run(key => stockApi.adjustPart(model.model_id, { delta: (sign === '-' ? '-' : '') + quantity, reason: reason.trim() }, key).catch(error => {
    if (reasonOf(error) === 'STOCK_PART_SHORT') reload().then(items => setLeft(items.find(item => item.model_id === model.model_id)?.in_stock ?? left), () => { /* 盘点的错误照样显示 */ })
    throw error
  }))) onSaved() }
  return <Drawer open size="sm" title={model.name} onClose={onClose} closeOnScrim={false} closeDisabled={locked} footer={<><Button disabled={locked} onClick={onClose}>取消</Button><Button variant="primary" loading={busy} disabled={!name.trim() || !!count} onClick={() => { void save() }}>保存</Button></>}>
    <fieldset className="stock-fields" disabled={locked}>
      <TextField label="名称" required maxLength={128} value={name} onChange={event => setName(event.target.value)} />
      <TextField label="厂家" maxLength={128} value={maker} onChange={event => setMaker(event.target.value)} />
      <Checkbox label="还在用" checked={active} onChange={event => setActive(event.target.checked)} />
    </fieldset>
    {error && <p role="alert" className="stock-error">{error}</p>}
    {part && <section className="stock-adjust" aria-label="盘点"><h3 className="stock-section">盘点　在库 {quantityText(left)} {model.unit}</h3>
      <Segmented label="多了还是少了" options={[{ value: '-', label: '少了' }, { value: '+', label: '多了' }]} value={sign} onChange={value => { if (!locked) setSign(value) }} />
      <fieldset className="stock-fields" disabled={locked}>
        <NumberField label="数量" unit={model.unit} error={count.trim() && !quantity && '数量写得不对'} value={count} onChange={event => setCount(event.target.value)} />
        <TextField label="原因" maxLength={LIMITS.reason} value={reason} onChange={event => setReason(event.target.value)} />
      </fieldset>
      <div><Button variant="primary" loading={busy} disabled={!quantity || !reason.trim()} onClick={() => { void adjust() }}>改库存</Button></div>
    </section>}
  </Drawer>
}
