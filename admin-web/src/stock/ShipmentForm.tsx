// 出库核对：对好收货方，系统按编号从小到大挑设备，人能换、能扫编号。
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { Button, NumberField, Select, TextField } from '../design'
import { shanghaiToday } from '../labDocumentCategory'
import { reasonOf, useCommand } from '../useCommand'
import { uiError } from '../uiError'
import { useFreshDocument } from './freshDocument'
import { Check, LineEditor, useLinePages } from './LineEditor'
import { addDevice, carryReplaces, dropDevice, dropReplaced, editLine, findIssues, goneCodes, learned, LIMITS, linesFrom, linesOf, matchRecipient, MAX_DEVICES, needs, pickDevices, remaining, reviewTotal, shipmentLines, tooLong, type Header, type Issue, type Line, type Picked, type Stock } from './match'
import { readMoney } from './money'
import { PickedDevices } from './PickedDevices'
import { choiceOf, readRecipient, RecipientPicker, type RecipientDraft } from './RecipientPicker'
import { ReviewFrame } from './ReviewFrame'
import { isDevice, METHODS, STATES, stockApi, type Company, type Customer, type Device, type DocDetail, type Method, type Models, type Shipment } from './stock.api'

export function ShipmentForm({ doc: opened, from, stock, companies, customers, viewer, onFocusPage, onDone }: { doc: DocDetail | null; /** 再出一批、作废重录：原来那张单 */ from?: Shipment; stock: Models; companies: Company[]; customers: Customer[]; viewer: ReactNode; onFocusPage: (pageNo: number) => void; onDone: (shipment: Shipment) => void }) {
  const { doc, checking, check } = useFreshDocument(opened, 'SHIPMENT')
  // 重录：照作废的那张填，不再拿识别结果来对
  const redo = from?.status === 'VOID', holder = from?.holder, read = redo ? null : opened?.recognized ?? null, [models, setModels] = useState(stock.items)
  // 没写单位名称的，联系人就是零售客户
  const name = read?.party_name ?? read?.contact_name ?? holder?.name ?? '', match = useMemo(() => matchRecipient(name, read?.phone ?? null, companies, customers), [name, read, companies, customers])
  const same = holder && (holder.customer_id ? customers.some(item => item.customer_id === holder.customer_id) && `CUSTOMER:${holder.customer_id}` : companies.some(item => item.organization_id === holder.organization_id) && `COMPANY:${holder.organization_id}`)
  // 收货方是人选的、或照原来那张单带出来的，就不再标“看不清”
  const [settled, setSettled] = useState(!!same)
  const [party, setParty] = useState<RecipientDraft>(() => ({ choice: same ? same : from ? '' : match.chosen ? choiceOf(match.chosen) : name && !match.similar.length ? 'NEW' : '', name, phone: read?.phone ?? '' }))
  const [method, setMethod] = useState<Method>(from ? from.method : read && (read.contract_no || read.unclear.includes('contract_no')) ? 'CONTRACT' : 'RETAIL')
  const [header, setHeader] = useState<Header>(() => from
    ? { party: name, contract_no: from.contract_no ?? '', total_amount: redo ? from.total_amount ?? '' : '', touched: ['contract_no', 'total_amount'] }
    : { party: name, contract_no: read?.contract_no ?? '', total_amount: read?.total_amount ?? '', touched: [] })
  const [lines, setLines] = useState<Line[]>(() => {
    if (redo) return linesOf(from)
    const all = linesFrom(read, models, stock.aliases, 'SHIPMENT')
    return from && doc ? remaining(all, doc.used_by.filter(slip => slip.status === 'ACTIVE').flatMap(slip => slip.lines), models) : all
  })
  const pages = useLinePages(lines), latest = useRef(lines)
  latest.current = lines
  const [day, setDay] = useState(() => redo ? from.shipped_on : shanghaiToday()), [note, setNote] = useState(redo ? from.note ?? '' : ''), [touched, setTouched] = useState(false), [problem, setProblem] = useState('')
  const command = useCommand()
  useUnsavedGuard(!!doc || redo || touched)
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
  // 收货方或方式变了，原来配好的就不算数；刚打开时留着重录带来的
  const pairing = `${method}|${holderType}:${holderId}`, paired = useRef(pairing)
  useEffect(() => {
    setOld([])
    if (paired.current !== pairing) setLines(all => all.map(line => ({ ...line, replaces: {}, unpaired: [] })))
    paired.current = pairing
    if (method !== 'REPLACE' || !holderId) return
    let live = true
    const customer = customers.find(item => item.customer_id === holderId)
    stockApi.devices({ state: 'SHIPPED', limit: MAX_DEVICES, ...(holderType === 'COMPANY' ? { organization_id: holderId } : customer?.organization_id ? { organization_id: customer.organization_id } : { q: Array.from(customer?.name ?? '').slice(0, LIMITS.search).join('') }) })
      .then(page => {
        if (!live) return
        const held = holderType === 'COMPANY' || customer?.organization_id ? page.items : page.items.filter(item => item.holder?.customer_id === holderId)
        setOld(held)
        if (page.next === null) setLines(all => dropReplaced(all, new Set(held.map(item => item.device_code))))
      })
      .catch(reason => { if (live) setStockError(uiError(reason)) })
    return () => { live = false }
  }, [method, holderType, holderId, pairing, customers])

  // 设备换了，“换下哪台”跟着走
  const before = useRef<ReadonlyMap<string, Picked[]>>(new Map())
  useEffect(() => {
    const next = carryReplaces(lines, before.current, picks)
    before.current = new Map([...before.current, ...[...picks].filter(([, picked]) => picked.length > 0)])
    if (next !== lines) setLines(next)
  }, [lines, picks])
  const inUse = new Set(lines.flatMap(line => (picks.get(line.key) ?? []).flatMap(pick => pick.codes.map(item => line.replaces[item]))).filter(Boolean))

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
      else {
        // 刚进的货可能不在先前读的里面
        const have = inStock.get(device.model_id), known: Stock = have && !have.codes.includes(device.device_code) ? new Map(inStock).set(device.model_id, { ...have, codes: [...have.codes, device.device_code].sort() }) : inStock
        setInStock(known)
        // 加到了哪一行，就翻到那一行
        const added = addDevice(latest.current, device, models, known), row = added.find(line => line.pinned.some(pin => pin.code === device.device_code))
        change(() => added)
        if (row) pages.reveal(row.key)
        setCode('')
      }
    } catch (reason) { if (alive.current) setScan(/NOT_FOUND|VALIDATION/.test(reasonOf(reason)) ? `没有 ${typed} 这个编号` : uiError(reason)) }
    finally { scanning.current = false }
  }

  const sending = useMemo(() => shipmentLines(lines, picks, method === 'REPLACE'), [lines, picks, method])
  const issues = useMemo(() => {
    const long = sending.length > MAX_DEVICES ? [{ path: 'count', text: `一张单最多 ${MAX_DEVICES} 台，现在 ${sending.length} 台，请分成两张`, stop: true }] : []
    const repick = lines.flatMap(line => {
      const gone = goneCodes(line, models, inStock), text = [gone.length ? `${gone.join('、')} 已经不在库，请核对` : '', line.unpaired.length ? `换下的 ${line.unpaired.join('、')} 要重选` : ''].filter(Boolean).join('；')
      return text ? [{ path: `${line.key}.replaces`, text, stop: false }] : []
    })
    const found = [...long, ...findIssues(header, lines, models, read, 'SHIPMENT'), ...repick].filter(issue => issue.path !== 'party'), unclear = new Set(read?.unclear), first: Issue[] = []
    if (!party.choice) first.push({ path: 'party', text: match.similar.length ? `单据写的是“${name}”` : '选收货方', stop: true })
    else if (party.choice !== 'NEW' && !settled && unclear.has('party_name')) first.push({ path: 'party', text: '看不清', stop: false })
    if (party.choice === 'NEW' && !party.name.trim()) first.push({ path: 'name', text: '填客户名称', stop: true })
    else if (party.choice === 'NEW' && tooLong(party.name, LIMITS.name)) first.push({ path: 'name', text: tooLong(party.name, LIMITS.name), stop: true })
    else if (party.choice === 'NEW' && unclear.has('party_name') && party.name === name) first.push({ path: 'name', text: '看不清', stop: false })
    if (party.choice === 'NEW' && tooLong(party.phone, LIMITS.phone)) first.push({ path: 'phone', text: tooLong(party.phone, LIMITS.phone), stop: true })
    else if (party.choice === 'NEW' && unclear.has('phone') && party.phone === (read?.phone ?? '')) first.push({ path: 'phone', text: '看不清', stop: false })
    if (method === 'CONTRACT' && !header.contract_no.trim()) return [...first, { path: 'contract_no', text: unclear.has('contract_no') ? '看不清，照原图填' : '合同出库要填', stop: true }, ...found.filter(issue => issue.path !== 'contract_no')]
    // 不是合同出库，没有合同编号很正常
    return [...first, ...found.filter(issue => issue.path !== 'contract_no' || method === 'CONTRACT' || issue.text !== '没读到')]
  }, [header, lines, models, inStock, read, party, settled, method, match, name, sending])

  const devices = sending.filter(line => 'device_code' in line).length
  // 指定的那台没了、系统换了别的：先说清楚，再点一次才出库
  const told = useRef(new Set<string>())
  function changed(): string {
    const gone = lines.flatMap(line => goneCodes(line, models, inStock)).filter(item => !told.current.has(item))
    for (const item of gone) told.current.add(item)
    return gone.length ? `${gone.join('、')} 已经不在库，换成了别的，核对好再点一次` : ''
  }
  const sum = reviewTotal(lines, models, picks)
  async function submit() {
    const recipient = readRecipient(party)
    if (!recipient) return
    const wrong = !sending.length ? '还没有能出库的东西' : !day ? '请填出库日期' : reading ? '正在挑设备，请稍等' : command.uncertain ? '' : changed() || await check(header.contract_no)
    if (wrong !== null) setProblem(wrong)
    if (wrong !== '') return
    const aliases = learned(lines)
    const saved = await command.run(key => stockApi.createShipment({
      recipient, method, contract_no: header.contract_no.trim() || null, shipped_on: day, total_amount: readMoney(header.total_amount) ?? null, note: note.trim() || null,
      document_id: doc?.document_id ?? null, lines: sending, ...(aliases.length ? { aliases } : {}),
    }, key).catch(reason => {
      // 有设备刚被别人出了：重读在库的，系统自动换别的
      if (reasonOf(reason) === 'STOCK_DEVICE_TAKEN') for (const id of asked.current) readStock(id)
      // 配件被别人出掉了：重读型号，行里显示现在剩多少
      if (reasonOf(reason) === 'STOCK_PART_SHORT') stockApi.models().then(latest => { if (alive.current) setModels(latest.items) }, () => { /* 提交的错误照样显示 */ })
      throw reason
    }))
    if (saved) onDone(saved)
  }

  return <ReviewFrame document={doc} viewer={viewer} issues={issues} pages={pages} total={sum.total} complete={sum.complete} submitLabel={devices ? `确认出库 ${devices} 台` : '确认出库'}
    busy={command.busy || checking} uncertain={command.uncertain} error={command.error || problem} onSubmit={() => { void submit() }}>
    <div className="stock-head">
      <RecipientPicker draft={party} similar={match.similar} companies={companies} customers={customers} issues={issues} onChange={next => { setTouched(true); if (next.choice !== party.choice) setSettled(true); setParty(next) }} />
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
    <LineEditor purpose="SHIPMENT" lines={lines} pages={pages} models={models} issues={issues} onFocusPage={onFocusPage} onChange={change}
      extra={line => <Check path={`${line.key}.replaces`} issues={issues}>{hint => <PickedDevices hint={hint} picks={picks.get(line.key) ?? []} models={models} loading={reading} old={method === 'REPLACE' && holderId ? old : undefined} replaces={line.replaces} inUse={inUse}
        onDrop={item => change(all => dropDevice(all, line.key, item))} onReplace={(item, oldCode) => change(all => editLine(all, line.key, { replaces: { ...line.replaces, [item]: oldCode }, unpaired: [] }))} />}</Check>} />
    <TextField label="备注" maxLength={500} value={note} onChange={event => { setTouched(true); setNote(event.target.value) }} />
  </ReviewFrame>
}
