// 点开一张进货单或出库单：明细、价格能改，数量和设备不能改；录错就作废重录。
import { useCallback, useEffect, useState } from 'react'
import { confirmLeave, useUnsavedGuard } from '../companySelection'
import { Button, Dialog, Drawer, ErrorState, Loading, NumberField, Pill, TextField } from '../design'
import { uiError } from '../uiError'
import { useCommand } from '../useCommand'
import { CodeList } from './CodeList'
import { DocumentDialog } from './DocumentViewer'
import type { LabelItem } from './Labels'
import { LIMITS } from './match'
import { moneyText, quantityText, readMoney, sumLines, sumMoney } from './money'
import { ReasonDialog } from './ReasonDialog'
import { METHODS, slipTotal, stockApi, type Money, type Purpose, type Receipt, type Shipment, type SlipPatch } from './stock.api'
import { UploadDocument } from './UploadDocument'

type Slip = Receipt | Shipment
type Code = { code: string; replaces: string | null }
/** 出库单一台一行，同型号同价钱的并成一组显示，改价一起改。 */
type Group = { key: string; model_name: string; quantity: string; price: Money; lineIds: string[]; codes: Code[] }
function groupsOf(slip: Slip): Group[] {
  if ('receipt_id' in slip) return slip.lines.map(line => ({ key: line.line_id, model_name: line.model_name, quantity: line.quantity, price: line.unit_price, lineIds: [line.line_id], codes: line.device_codes.map(code => ({ code, replaces: null })) }))
  const groups = new Map<string, Group>()
  for (const line of slip.lines) {
    const id = `${line.model_id}|${line.unit_price}`, group = groups.get(id) ?? { key: id, model_name: line.model_name, quantity: '0', price: line.unit_price, lineIds: [], codes: [] }
    group.quantity = sumMoney([group.quantity, line.quantity])
    group.lineIds.push(line.line_id)
    if (line.device_code) group.codes.push({ code: line.device_code, replaces: line.replaces_code })
    groups.set(id, group)
  }
  return [...groups.values()]
}
const SHOWN = 20
type Edits = { supplier?: string; contract_no?: string; total_amount?: string; note?: string; prices: Record<string, string> }

export function SlipDrawer({ purpose, id, onClose, onChanged, onAgain, onDevice, onPrint }: { purpose: Purpose; id: string; onClose: () => void; onChanged: () => void; /** 再开一批，或作废后重录。 */ onAgain: (slip: Slip) => void; onDevice: (code: string) => void; onPrint: (items: LabelItem[]) => void }) {
  const [slip, setSlip] = useState<Slip | null>(null), [error, setError] = useState(''), [attempt, setAttempt] = useState(0)
  const [edits, setEdits] = useState<Edits>({ prices: {} }), [open, setOpen] = useState<'' | 'VOID' | 'DOCUMENT' | 'UPLOAD'>('')
  // 原件传上去了、还没关联到这张单：留着编号，失败了能再试
  const [attaching, setAttaching] = useState('')
  const receiving = purpose === 'RECEIPT'
  const load = useCallback((): Promise<Slip> => receiving ? stockApi.receipt(id) : stockApi.shipment(id), [receiving, id])
  useEffect(() => {
    let live = true
    setError('')
    load().then(next => { if (live) setSlip(next) }, reason => { if (live) setError(uiError(reason)) })
    return () => { live = false }
  }, [load, attempt])
  const save = useCommand()
  const update = (body: SlipPatch, key: string): Promise<Slip> => receiving ? stockApi.updateReceipt(id, { ...body, expected_version: slip!.version }, key) : stockApi.updateShipment(id, { ...body, expected_version: slip!.version }, key)
  // 别人改过：换成最新的，自己填的留着再核对一次
  const reread = async () => { setSlip(await load()); return undefined }

  const groups = slip ? groupsOf(slip) : [], active = slip?.status === 'ACTIVE', locked = save.busy || save.uncertain
  const text = (field: 'supplier' | 'contract_no' | 'total_amount' | 'note') => edits[field] ?? (slip as Receipt | null)?.[field] ?? ''
  const priceOf = (group: Group) => edits.prices[group.key] ?? group.price ?? ''
  const bad = (value: string) => readMoney(value) === undefined && '金额写得不对'
  const changes: SlipPatch = {}
  if (slip) {
    if (receiving && (text('supplier').trim() || null) !== (slip as Receipt).supplier) changes.supplier = text('supplier').trim() || null
    for (const field of ['contract_no', 'note'] as const) if ((text(field).trim() || null) !== slip[field]) changes[field] = text(field).trim() || null
    if ((readMoney(text('total_amount')) ?? null) !== slip.total_amount) changes.total_amount = readMoney(text('total_amount')) ?? null
    const lines = groups.filter(group => (readMoney(priceOf(group)) ?? null) !== group.price).flatMap(group => group.lineIds.map(line_id => ({ line_id, unit_price: readMoney(priceOf(group)) ?? null })))
    if (lines.length) changes.lines = lines
  }
  const wrong = !!bad(text('total_amount')) || groups.some(group => bad(priceOf(group))), dirty = active === true && (wrong || Object.keys(changes).length > 0)
  useUnsavedGuard(dirty || attaching !== '')
  const settled = (next: Slip) => { setSlip(next); setEdits({ prices: {} }); onChanged() }
  const submit = async () => { const saved = await save.run(key => update(changes, key), reread); if (saved) settled(saved) }
  const attach = async (document_id: string) => {
    setAttaching(document_id)
    const saved = await save.run(key => update({ document_id }, key), reread)
    if (saved) { setAttaching(''); setSlip(saved); onChanged() }
  }
  const close = () => { if (!dirty && !attaching || confirmLeave('关闭')) onClose() }
  const sum = sumLines(groups.map(group => ({ quantity: group.quantity, unit_price: priceOf(group) })))
  const money = slipTotal(readMoney(text('total_amount')) ?? null, sum.total, sum.complete)
  const labels = groups.flatMap(group => group.codes.map(({ code }) => ({ code, model: group.model_name })))
  const change = (next: Partial<Edits>) => setEdits(old => ({ ...old, ...next }))

  return <Drawer open size="lg" title={slip ? 'receipt_no' in slip ? slip.receipt_no : slip.shipment_no : receiving ? '进货单' : '出库单'} onClose={close} closeDisabled={locked}
    description={slip && ('receipt_no' in slip ? slip.received_on : `${slip.shipped_on}　${slip.holder.name}　${METHODS[slip.method]}`)}
    footer={slip && <>
      {active && <Button disabled={locked} onClick={() => setOpen('VOID')}>作废</Button>}
      {!active && <Button variant="primary" onClick={() => onAgain(slip)}>重录</Button>}
      {active && slip.document_id && <Button disabled={locked} onClick={() => { if (!dirty && !attaching || confirmLeave()) onAgain(slip) }}>{receiving ? '再进一批' : '再出一批'}</Button>}
      {active && receiving && labels.length > 0 && <Button disabled={locked} onClick={() => onPrint(labels)}>打印标签</Button>}
      {dirty && <Button variant="primary" loading={save.busy && !attaching} disabled={wrong || attaching !== ''} onClick={() => { void submit() }}>保存修改</Button>}
    </>}>
    {error ? <ErrorState compact message={error} onRetry={() => setAttempt(attempt + 1)} /> : !slip ? <Loading compact /> : <div className="stock-slip">
      {!active && <p className="stock-notice" data-tone="warn"><Pill tone="neutral">作废</Pill> {slip.void_reason}</p>}
      <fieldset className="stock-fields" disabled={!active || locked}>
        <div className="stock-head">
          {receiving && <TextField label="供应商" maxLength={128} value={text('supplier')} onChange={event => change({ supplier: event.target.value })} />}
          <TextField label="合同编号" maxLength={LIMITS.contract_no} value={text('contract_no')} onChange={event => change({ contract_no: event.target.value })} />
          <NumberField label="合同总金额" unit="元" placeholder="–" error={bad(text('total_amount'))} value={text('total_amount')} onChange={event => change({ total_amount: event.target.value })} />
          <TextField label="备注" maxLength={500} value={text('note')} onChange={event => change({ note: event.target.value })} />
        </div>
        {groups.map(group => <div key={group.key} className="stock-group">
          <strong>{group.model_name} × {quantityText(group.quantity)}</strong>
          <NumberField label="单价" unit="元" placeholder="–" aria-label={`${group.model_name}单价`} error={bad(priceOf(group))} value={priceOf(group)} onChange={event => change({ prices: { ...edits.prices, [group.key]: event.target.value } })} />
        </div>)}
      </fieldset>
      <p className="stock-sum">{money.label || '合计'} <strong>{moneyText(money.amount)}</strong></p>
      {save.error && <p role="alert" className="stock-error">{save.error}</p>}
      {(slip.document_id || !receiving && active) && <div className="stock-row__actions">
        {slip.document_id ? <Button onClick={() => setOpen('DOCUMENT')}>看原件</Button> : attaching ? <Button loading={save.busy} onClick={() => { void attach(attaching) }}>再试一次</Button> : <Button disabled={dirty || locked} onClick={() => setOpen('UPLOAD')}>补传原件</Button>}
      </div>}
      {labels.length > 0 && <CodeList items={groups.flatMap(group => group.codes.map(item => ({ ...item, group })))} text={item => [item.code, item.replaces]}>
        {rows => groups.filter(group => rows.some(row => row.group.key === group.key)).map(group => <section key={group.key} aria-label={`${group.model_name}的设备编号`}>
          <h3 className="stock-section">{group.model_name}</h3>
          <ul className="stock-codes">{rows.filter(row => row.group.key === group.key).map(({ code, replaces }) => <li key={code}><button type="button" className="stock-code" onClick={() => onDevice(code)}>{code}</button>{replaces && <small>换下 {replaces}</small>}</li>)}</ul>
        </section>)}
      </CodeList>}
      {open === 'VOID' && !slip.can_void && <Dialog open size="sm" title="不能作废" onClose={() => setOpen('')} footer={<Button onClick={() => setOpen('')}>知道了</Button>}>
        <p>{receiving ? '已经出库或报损' : '已经报废'}：{slip.void_blockers.slice(0, SHOWN).join('、')}{slip.void_blockers.length > SHOWN && ` 等 ${slip.void_blockers.length} 个`}</p>
      </Dialog>}
      {open === 'VOID' && slip.can_void && <ReasonDialog<Slip> title={`作废 ${'receipt_no' in slip ? slip.receipt_no : slip.shipment_no}？`} submitLabel="作废" danger onClose={() => setOpen('')} onConflict={reread}
        send={(reason, key) => receiving ? stockApi.voidReceipt(id, { reason, expected_version: slip.version }, key) : stockApi.voidShipment(id, { reason, expected_version: slip.version }, key)} onDone={next => { setOpen(''); settled(next) }} />}
      {open === 'DOCUMENT' && slip.document_id && <DocumentDialog documentId={slip.document_id} onClose={() => setOpen('')} />}
      {open === 'UPLOAD' && <UploadDocument purpose="SHIPMENT" fileOnly onClose={() => setOpen('')} onDone={doc => { setOpen(''); void attach(doc.document_id) }} />}
    </div>}
  </Drawer>
}
