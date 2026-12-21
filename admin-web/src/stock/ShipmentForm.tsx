// 出库核对：对好收货方，系统按编号从小到大挑设备，人能换、能扫编号。
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { Button, NumberField, Select, TextField } from '../design'
import { reasonOf, useCommand } from '../useCommand'
import { uiError } from '../uiError'
import { Check, LineEditor } from './LineEditor'
import { addDevice, dropDevice, editLine, findIssues, learned, LIMITS, linesFrom, matchRecipient, MAX_DEVICES, needs, pickDevices, remaining, shipmentLines, tooLong, type Header, type Issue, type Line, type Stock } from './match'
import { readMoney, sumLines } from './money'
import { PickedDevices } from './PickedDevices'
import { choiceOf, readRecipient, RecipientPicker, type RecipientDraft } from './RecipientPicker'
import { ReviewFrame } from './ReviewFrame'
import { isDevice, METHODS, STATES, stockApi, today, type Company, type Customer, type Device, type DocDetail, type Method, type Models, type Shipment } from './stock.api'

export function ShipmentForm({ doc, again, stock, companies, customers, viewer, onFocusPage, onDone }: { doc: DocDetail | null; again: boolean; stock: Models; companies: Company[]; customers: Customer[]; viewer: ReactNode; onFocusPage: (pageNo: number) => void; onDone: (shipment: Shipment) => void }) {
  const read = doc?.recognized ?? null, models = stock.items
  // 没写单位名称的，联系人就是零售客户
  const name = read?.party_name ?? read?.contact_name ?? '', match = useMemo(() => matchRecipient(name, companies, customers), [name, companies, customers])
  const [party, setParty] = useState<RecipientDraft>(() => ({ choice: match.chosen ? choiceOf(match.chosen) : name && !match.similar.length ? 'NEW' : '', name, phone: read?.phone ?? '' }))
  const [method, setMethod] = useState<Method>(read && (read.contract_no || read.unclear.includes('contract_no')) ? 'CONTRACT' : 'RETAIL')
  const [header, setHeader] = useState<Header>(() => ({ party: name, contract_no: read?.contract_no ?? '', total_amount: again ? '' : read?.total_amount ?? '', touched: again ? ['total_amount'] : [] }))
  const [lines, setLines] = useState<Line[]>(() => {
    const all = linesFrom(read, models, stock.aliases, 'SHIPMENT')
    return again && doc ? remaining(all, doc.used_by.filter(slip => slip.status === 'ACTIVE').flatMap(slip => slip.lines), models) : all
  })
  const [day, setDay] = useState(today), [note, setNote] = useState(''), [touched, setTouched] = useState(false), [problem, setProblem] = useState('')
  const command = useCommand()
  useUnsavedGuard(!!doc || touched)
  const change = (next: (lines: Line[]) => Line[]) => { setTouched(true); setLines(next) }
  const put = (next: Partial<Header>, field: string) => { setTouched(true); setHeader(old => ({ ...old, ...next, touched: [...old.touched, field] })) }

  // —— 在库的编号：用到哪种型号读哪种 ——
  const [inStock, setInStock] = useState<Stock>(new Map()), [stockError, setStockError] = useState('')
  const asked = useRef(new Set<string>()), alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const wanted = [...new Set(lines.flatMap(line => needs(line, models)).map(need => need.model_id))].filter(id => isDevice(models.find(model => model.model_id === id)!.kind)).sort().join(' ')
  const readStock = useCallback((id: string) => {
    asked.current.add(id)
    stockApi.devices({ model_id: id, state: 'IN_STOCK', limit: MAX_DEVICES }).then(page => {
      if (!alive.current) return
      setInStock(old => new Map(old).set(id, { codes: page.items.map(item => item.device_code), complete: page.next === null }))
      setStockError('')
    }).catch(reason => { asked.current.delete(id); if (alive.current) setStockError(uiError(reason)) })
  }, [])
  const loadStock = useCallback(() => { for (const id of wanted.split(' ')) if (id && !asked.current.has(id)) readStock(id) }, [wanted, readStock])
  useEffect(loadStock, [loadStock])
  const picks = useMemo(() => pickDevices(lines, models, inStock), [lines, models, inStock])
  const reading = wanted.split(' ').some(id => id && !inStock.has(id))

  // —— 换新：这位客户手里的设备；关联了公司的，和那家公司算同一个 ——
  const [old, setOld] = useState<Device[]>([])
  const [holderType, holderId] = [party.choice.split(':')[0], party.choice.split(':').slice(1).join(':')]
  useEffect(() => {
    setOld([])
    setLines(all => all.map(line => ({ ...line, replaces: {} })))
    if (method !== 'REPLACE' || !holderId) return
    let live = true
    const customer = customers.find(item => item.customer_id === holderId)
    stockApi.devices({ state: 'SHIPPED', limit: MAX_DEVICES, ...(holderType === 'COMPANY' ? { organization_id: holderId } : customer?.organization_id ? { organization_id: customer.organization_id } : { q: customer?.name }) })
      .then(page => { if (live) setOld(holderType === 'COMPANY' || customer?.organization_id ? page.items : page.items.filter(item => item.holder?.customer_id === holderId)) })
      .catch(reason => { if (live) setStockError(uiError(reason)) })
    return () => { live = false }
  }, [method, holderType, holderId, customers])

  // —— 扫编号 ——
  const [code, setCode] = useState(''), [scan, setScan] = useState(''), scanning = useRef(false)
  async function add() {
    const typed = code.trim().toUpperCase()
    if (!typed || scanning.current) return
    scanning.current = true
    setScan('')
    try {
      const device = await stockApi.device(typed)
      if (!alive.current) return
      if (device.state !== 'IN_STOCK') setScan(`${device.device_code} ${STATES[device.state]}，不能出库`)
      else { change(all => addDevice(all, device)); setCode('') }
    } catch (reason) { if (alive.current) setScan(/NOT_FOUND|VALIDATION/.test(reasonOf(reason)) ? `没有 ${typed} 这个编号` : uiError(reason)) }
    finally { scanning.current = false }
  }

  const issues = useMemo(() => {
    const found = findIssues(header, lines, models, read, 'SHIPMENT').filter(issue => issue.path !== 'party'), unclear = new Set(read?.unclear), first: Issue[] = []
    if (!party.choice) first.push({ path: 'party', text: match.similar.length ? `单据写的是“${name}”` : '选收货方', stop: true })
    if (party.choice === 'NEW' && !party.name.trim()) first.push({ path: 'name', text: '填客户名称', stop: true })
    else if (party.choice === 'NEW' && tooLong(party.name, LIMITS.name)) first.push({ path: 'name', text: tooLong(party.name, LIMITS.name), stop: true })
    else if (party.choice === 'NEW' && unclear.has('party_name') && party.name === name) first.push({ path: 'name', text: '看不清', stop: false })
    if (party.choice === 'NEW' && tooLong(party.phone, LIMITS.phone)) first.push({ path: 'phone', text: tooLong(party.phone, LIMITS.phone), stop: true })
    else if (party.choice === 'NEW' && unclear.has('phone') && party.phone === (read?.phone ?? '')) first.push({ path: 'phone', text: '看不清', stop: false })
    if (method === 'CONTRACT' && !header.contract_no.trim()) return [...first, { path: 'contract_no', text: unclear.has('contract_no') ? '看不清，照原图填' : '合同出库要填', stop: true }, ...found.filter(issue => issue.path !== 'contract_no')]
    // 不是合同出库，没有合同编号很正常
    return [...first, ...found.filter(issue => issue.path !== 'contract_no' || method === 'CONTRACT' || issue.text !== '没读到')]
  }, [header, lines, models, read, party, method, match, name])

  const sending = shipmentLines(lines, picks, method === 'REPLACE'), devices = sending.filter(line => 'device_code' in line).length
  const sum = sumLines(sending.map(line => ({ quantity: 'quantity' in line ? line.quantity : '1', unit_price: line.unit_price })))
  async function submit() {
    const recipient = readRecipient(party)
    setProblem(!sending.length ? '还没有能出库的东西' : sending.length > MAX_DEVICES ? `一张单最多 ${MAX_DEVICES} 台，请分成两张` : !day ? '请填出库日期' : reading ? '正在挑设备，请稍等' : '')
    if (!recipient || !sending.length || sending.length > MAX_DEVICES || !day || reading) return
    const aliases = learned(lines)
    const saved = await command.run(key => stockApi.createShipment({
      recipient, method, contract_no: header.contract_no.trim() || null, shipped_on: day, total_amount: readMoney(header.total_amount) ?? null, note: note.trim() || null,
      document_id: doc?.document_id ?? null, lines: sending, ...(aliases.length ? { aliases } : {}),
    }, key).catch(reason => {
      // 有设备刚被别人出了：重读在库的，系统自动换别的
      if (reasonOf(reason) === 'STOCK_DEVICE_TAKEN') for (const id of asked.current) readStock(id)
      throw reason
    }))
    if (saved) onDone(saved)
  }

  return <ReviewFrame document={doc} viewer={viewer} issues={issues} total={sum.total} complete={sum.complete && lines.every(line => line.target.type === 'SKIP' || needs(line, models).length > 0)} submitLabel={devices ? `确认出库 ${devices} 台` : '确认出库'}
    busy={command.busy} uncertain={command.uncertain} error={command.error || problem} onSubmit={() => { void submit() }}>
    <div className="stock-head">
      <RecipientPicker draft={party} similar={match.similar} companies={companies} customers={customers} issues={issues} onChange={next => { setTouched(true); setParty(next) }} />
      <Select label="方式" options={Object.entries(METHODS).map(([value, label]) => ({ value, label }))} value={method} onChange={event => { setTouched(true); setMethod(event.target.value as Method) }} />
      <Check path="contract_no" issues={issues}>{hint => <TextField label="合同编号" maxLength={LIMITS.contract_no} hint={hint} value={header.contract_no} onChange={event => put({ contract_no: event.target.value }, 'contract_no')} />}</Check>
      <TextField label="出库日期" type="date" required value={day} onChange={event => { setTouched(true); setDay(event.target.value) }} />
      <Check path="total_amount" issues={issues}>{hint => <NumberField label="合同总金额" unit="元" hint={hint} value={header.total_amount} onChange={event => put({ total_amount: event.target.value }, 'total_amount')} />}</Check>
    </div>
    <div className="stock-scan">
      <TextField label="扫编号或输入编号" autoComplete="off" autoCapitalize="characters" error={scan} value={code} onChange={event => setCode(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); void add() } }} />
      <Button disabled={!code.trim()} onClick={() => { void add() }}>加上</Button>
    </div>
    {stockError && <p role="alert" className="stock-error">{stockError}<Button size="sm" variant="text" onClick={loadStock}>重新读取</Button></p>}
    <LineEditor purpose="SHIPMENT" lines={lines} models={models} issues={issues} onFocusPage={onFocusPage} onChange={change}
      extra={line => <PickedDevices picks={picks.get(line.key) ?? []} models={models} loading={reading} old={method === 'REPLACE' && holderId ? old : undefined} replaces={Object.assign({}, ...lines.map(item => item.replaces))}
        onDrop={item => change(all => dropDevice(all, line.key, item))} onReplace={(item, oldCode) => change(all => editLine(all, line.key, { replaces: { ...line.replaces, [item]: oldCode } }))} />} />
    <TextField label="备注" maxLength={500} value={note} onChange={event => { setTouched(true); setNote(event.target.value) }} />
  </ReviewFrame>
}
