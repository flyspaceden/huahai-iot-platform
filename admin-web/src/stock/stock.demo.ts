// “进出库”的演示数据：内存里的型号、设备、单据和单子，规则照后端约定走一遍。演示模式、本机样张和测试用。
import type { Alias, Customer, DeviceDetail, DeviceState, DocDetail, Kind, Model, Money, Receipt, ReceiptInput, Recognized, Shipment, ShipmentInput, SlipPatch, StockTransport } from './stock.api'
import { quantityText, subtract, sumLines, sumMoney, toHundredths } from './money'

const fail = (reasonCode: string, status: number) => Object.assign(new Error(reasonCode), { reasonCode, status })
const LETTER: Record<Kind, string> = { BOX: 'B', PROBE: 'T', CAMERA: 'C', PART: '' }
type Slip = { status: 'ACTIVE' | 'VOID'; lines: Array<{ quantity: string; unit_price: Money; model_name: string }> }
type StoredDoc = DocDetail & { ready?: Recognized; due?: number }

/** 一份识别好的进货单据：第 2 行没对上型号，第 3 行单价看不清，运费不是设备。 */
const RECEIPT_READ: Recognized = {
  party_name: '供应商甲', contact_name: null, phone: '13800000000', contract_no: 'HT-2026-018', document_date: '2026-12-10', total_amount: '18060.00',
  lines: [
    { page_no: 1, name: 'ED2 盒子', kind: 'BOX', manufacturer: '示例电子', quantity: '20', unit: '台', unit_price: '300.00', amount: '6000.00', serials: [] },
    { page_no: 1, name: '五合一土壤传感器', kind: 'PROBE', manufacturer: '示例传感', quantity: '30', unit: '只', unit_price: '380.00', amount: '11400.00', serials: [] },
    { page_no: 1, name: '485 线', kind: 'PART', manufacturer: null, quantity: '200', unit: '米', unit_price: null, amount: '460.00', serials: [] },
    { page_no: 2, name: '运费', kind: 'OTHER', manufacturer: null, quantity: '1', unit: '项', unit_price: '200.00', amount: '200.00', serials: [] },
  ],
  unclear: ['lines.2.unit_price'], pages: [{ file_no: 1, page_no: 1, ok: true }, { file_no: 2, page_no: 2, ok: true }],
}
const SHIPMENT_READ: Recognized = {
  party_name: '示例水产养殖公司', contact_name: '联系人甲', phone: '13800000000', contract_no: 'XS-2026-007', document_date: '2026-12-18', total_amount: '9800.00',
  lines: [
    { page_no: 1, name: '水质监测设备', kind: null, manufacturer: null, quantity: '2', unit: '套', unit_price: '3900.00', amount: '7800.00', serials: [] },
    { page_no: 1, name: '球机', kind: 'CAMERA', manufacturer: null, quantity: '4', unit: '台', unit_price: '500.00', amount: '2000.00', serials: [] },
  ],
  unclear: [], pages: [{ file_no: 1, page_no: 1, ok: true }],
}
/** 样张里的“照片”：画一页字，看得出是第几页。 */
function drawPage(title: string): Promise<Blob> {
  const canvas = document.createElement('canvas')
  canvas.width = 900; canvas.height = 1200
  const pen = canvas.getContext('2d')!
  pen.fillStyle = '#fffdf6'; pen.fillRect(0, 0, 900, 1200)
  pen.fillStyle = '#222'; pen.font = '44px sans-serif'; pen.fillText(title, 80, 120)
  pen.font = '28px sans-serif'
  RECEIPT_READ.lines.forEach((line, index) => pen.fillText(`${line.name}    ${line.quantity} ${line.unit}    ${line.unit_price ?? '▒▒▒'}    ${line.amount}`, 80, 240 + index * 80))
  return new Promise(resolve => canvas.toBlob(blob => resolve(blob!), 'image/png'))
}

/** bulk：再多造几十张单、几百台设备，看长列表用；测试里核对具体编号的不带。 */
export function createDemoStockTransport({ readingMs = 6000, bulk = true }: { readingMs?: number; bulk?: boolean } = {}): StockTransport {
  let serial = 0
  const id = (kind: string) => `demo-${kind}-${++serial}`
  const now = () => new Date().toISOString()
  const model = (model_id: string, kind: Kind, name: string, manufacturer: string, unit: string, status: Model['status'] = 'ACTIVE'): Model => ({ model_id, kind, name, manufacturer, unit, status, version: 1, in_stock: '0', shipped: '0', damaged: 0 })
  const models: Model[] = [
    model('m-ed2', 'BOX', 'ED2 盒子', '示例电子', '台'), model('m-ed1', 'BOX', 'ED1 盒子', '示例电子', '台', 'DISABLED'),
    model('m-do', 'PROBE', '溶解氧探头', '示例传感', '只'), model('m-soil', 'PROBE', '土壤探头', '示例传感', '只'),
    model('m-ptz', 'CAMERA', '球机', '示例影像', '台'), model('m-wire', 'PART', '485 线', '示例线材', '米'),
  ]
  const companies = [{ organization_id: 'demo-a', name: '示例水产养殖有限公司', status: 'ACTIVE' }, { organization_id: 'demo-b', name: '示例果园', status: 'ACTIVE' }, { organization_id: 'demo-c', name: '东湖养殖合作社', status: 'ACTIVE' }]
  const customers: Customer[] = [{ customer_id: 'demo-r1', name: '零售客户甲', phone: '13800000000', organization_id: null, organization_name: null, device_count: 0, version: 1 }]
  const aliases: Alias[] = [], devices: DeviceDetail[] = [], receipts: Receipt[] = [], shipments: Shipment[] = [], documents: StoredDoc[] = []
  const adjusted = new Map<string, string[]>(), counters = new Map<string, number>()
  const next = (key: string) => { const value = (counters.get(key) ?? 0) + 1; counters.set(key, value); return value }
  const find = <T,>(rows: T[], test: (row: T) => boolean): T => { const row = rows.find(test); if (!row) throw fail('RESOURCE_NOT_FOUND', 404); return row }
  const modelOf = (key: string) => find(models, row => row.model_id === key)
  const versioned = <T extends { version: number }>(row: T, expected: unknown) => { if (row.version !== expected) throw fail('VERSION_CONFLICT', 409); return row }
  const summary = (slip: Slip) => { const totals = new Map<string, string>(); for (const line of slip.lines) totals.set(line.model_name, quantityText(sumMoney([totals.get(line.model_name) ?? '0', line.quantity]))); return [...totals].map(([model_name, quantity]) => ({ model_name, quantity })) }
  const refresh = <T extends Receipt | Shipment>(slip: T): T => { const sum = sumLines(slip.lines); return Object.assign(slip, { summary: summary(slip), lines_total: sum.total, total_complete: sum.complete }) }
  const log = (device: DeviceDetail, action: string, reason: string | null = null, before: object | null = null, after: object | null = null) => { device.history.unshift({ at: now(), actor_name: '平台管理员', action, reason, before, after }) }
  const move = (device: DeviceDetail, state: DeviceState, action: string, reason: string | null = null, more: object = {}) => { log(device, action, reason, { state: device.state }, { state, ...more }); device.state = state; device.state_reason = reason; device.version += 1 }
  const partLeft = (key: string) => {
    const total = (rows: Array<{ status: string; lines: Array<{ model_id: string; quantity: string }> }>) => sumMoney(rows.filter(row => row.status === 'ACTIVE').flatMap(row => row.lines).filter(line => line.model_id === key).map(line => line.quantity))
    const deltas = adjusted.get(key) ?? []
    return subtract(sumMoney([total(receipts), ...deltas.filter(delta => !delta.startsWith('-'))]), sumMoney([total(shipments), ...deltas.filter(delta => delta.startsWith('-')).map(delta => delta.slice(1))]))
  }
  const counted = (row: Model): Model => {
    const mine = devices.filter(device => device.model_id === row.model_id), count = (state: DeviceState) => mine.filter(device => device.state === state).length
    if (row.kind === 'PART') return { ...row, in_stock: partLeft(row.model_id), shipped: quantityText(sumMoney(shipments.filter(slip => slip.status === 'ACTIVE').flatMap(slip => slip.lines).filter(line => line.model_id === row.model_id).map(line => line.quantity))) }
    return { ...row, in_stock: String(count('IN_STOCK')), shipped: String(count('SHIPPED')), damaged: count('DAMAGED') }
  }
  const learn = (added: Alias[] = []) => { for (const alias of added) { const at = aliases.findIndex(item => item.text === alias.text); if (at >= 0) aliases.splice(at, 1); aliases.push(alias) } }
  const useDocument = (key: string | null) => { if (key) { const doc = find(documents, row => row.document_id === key); if (doc.state === 'DISCARDED' || !doc.files.length) throw fail('STOCK_DOCUMENT_STATE', 409); doc.state = 'USED'; doc.version += 1 } }

  function receive(input: ReceiptInput): Receipt {
    const day = input.received_on.replaceAll('-', ''), receipt_id = id('receipt'), receipt_no = `JH-${day}-${String(next('JH' + day)).padStart(2, '0')}`
    for (const line of input.lines) if (modelOf(line.model_id).status !== 'ACTIVE') throw fail('STOCK_MODEL_DISABLED', 409)
    useDocument(input.document_id)
    learn(input.aliases)
    const lines = input.lines.map(line => {
      const row = modelOf(line.model_id), device_codes: string[] = []
      if (row.kind !== 'PART') for (let i = 0; i < Number(line.quantity); i += 1) {
        const month = LETTER[row.kind] + day.slice(2, 6), device_code = `${month}-${String(next(month)).padStart(4, '0')}`
        const device: DeviceDetail = { device_code, model_id: row.model_id, model_name: row.name, kind: row.kind, factory_serial: line.serials?.[i] ?? null, state: 'IN_STOCK', state_reason: null, holder: null, version: 1, receipt: { receipt_id, receipt_no, received_on: input.received_on, supplier: input.supplier, unit_price: line.unit_price }, shipment: null, history: [] }
        log(device, 'RECEIVE')
        devices.push(device); device_codes.push(device_code)
      }
      return { line_id: id('line'), model_id: row.model_id, model_name: row.name, kind: row.kind, quantity: line.quantity, unit_price: line.unit_price, device_codes, serials: line.serials ?? [] }
    })
    const { received_on, supplier, contract_no, total_amount, note, document_id } = input
    const slip = refresh<Receipt>({ receipt_id, receipt_no, received_on, supplier, contract_no, total_amount, note, document_id, status: 'ACTIVE', version: 1, summary: [], lines_total: null, total_complete: false, void_reason: null, can_void: true, void_blockers: [], lines })
    receipts.unshift(slip)
    return slip
  }
  function ship(input: ShipmentInput): Shipment {
    if (input.method === 'CONTRACT' && !input.contract_no) throw fail('STOCK_CONTRACT_REQUIRED', 422)
    const parts = new Map<string, string>()
    for (const line of input.lines) {
      if ('device_code' in line) {
        if (find(devices, row => row.device_code === line.device_code).state !== 'IN_STOCK') throw fail('STOCK_DEVICE_TAKEN', 409)
        if (line.replaces_code && devices.find(row => row.device_code === line.replaces_code)?.state !== 'SHIPPED') throw fail('STOCK_REPLACED_INVALID', 409)
      } else parts.set(line.model_id, sumMoney([parts.get(line.model_id) ?? '0', line.quantity]))
    }
    for (const [key, quantity] of parts) if (toHundredths(quantity)! > toHundredths(partLeft(key))!) throw fail('STOCK_PART_SHORT', 409)
    useDocument(input.document_id)
    learn(input.aliases)
    const { recipient } = input
    let holder: Shipment['holder']
    if ('organization_id' in recipient) holder = { organization_id: recipient.organization_id, customer_id: null, name: find(companies, row => row.organization_id === recipient.organization_id).name }
    else {
      let customer = 'customer_id' in recipient ? find(customers, row => row.customer_id === recipient.customer_id) : undefined
      if (!customer && 'customer' in recipient) { customer = { customer_id: id('customer'), ...recipient.customer, organization_id: null, organization_name: null, device_count: 0, version: 1 }; customers.push(customer) }
      holder = { organization_id: customer!.organization_id, customer_id: customer!.customer_id, name: customer!.organization_name ?? customer!.name }
    }
    const day = input.shipped_on.replaceAll('-', ''), shipment_id = id('shipment'), shipment_no = `CK-${day}-${String(next('CK' + day)).padStart(2, '0')}`
    const lines: Shipment['lines'] = input.lines.map(line => {
      if (!('device_code' in line)) { const row = modelOf(line.model_id); return { line_id: id('line'), model_id: row.model_id, model_name: row.name, kind: row.kind, device_code: null, quantity: line.quantity, unit_price: line.unit_price, replaces_code: null } }
      const device = find(devices, row => row.device_code === line.device_code)
      move(device, 'SHIPPED', 'SHIP', null, { holder: holder.name })
      device.holder = holder
      device.shipment = { shipment_id, shipment_no, shipped_on: input.shipped_on, method: input.method, unit_price: line.unit_price }
      if (line.replaces_code) move(find(devices, row => row.device_code === line.replaces_code), 'SCRAPPED', 'REPLACED', '换新')
      return { line_id: id('line'), model_id: device.model_id, model_name: device.model_name, kind: device.kind, device_code: device.device_code, quantity: '1', unit_price: line.unit_price, replaces_code: line.replaces_code ?? null }
    })
    const { shipped_on, method, contract_no, total_amount, note, document_id } = input
    const slip = refresh<Shipment>({ shipment_id, shipment_no, shipped_on, holder, method, contract_no, total_amount, note, document_id, status: 'ACTIVE', version: 1, summary: [], lines_total: null, total_complete: false, void_reason: null, can_void: true, void_blockers: [], lines })
    shipments.unshift(slip)
    return slip
  }
  const codesOf = (slip: Receipt | Shipment) => slip.lines.flatMap(line => 'device_codes' in line ? line.device_codes : line.device_code ? [line.device_code] : [])
  const stateOf = (code: string) => devices.find(device => device.device_code === code)!
  const viewOf = <T extends Receipt | Shipment>(slip: T, blocked: (state: DeviceState) => boolean, parts: string[] = []): T => {
    const void_blockers = slip.status === 'ACTIVE' ? [...codesOf(slip).filter(code => blocked(stateOf(code).state)), ...parts] : []
    return { ...slip, void_blockers, can_void: slip.status === 'ACTIVE' && !void_blockers.length }
  }
  const receiptView = (slip: Receipt) => viewOf(slip, state => state !== 'IN_STOCK', slip.lines.filter(line => line.kind === 'PART' && toHundredths(partLeft(line.model_id))! < toHundredths(line.quantity)!).map(line => line.model_name))
  const shipmentView = (slip: Shipment) => viewOf(slip, state => state === 'SCRAPPED')
  function patchSlip(slip: Receipt | Shipment, body: SlipPatch & { expected_version: number }) {
    versioned(slip, body.expected_version)
    const { lines, expected_version: _version, ...rest } = body
    if (rest.document_id) useDocument(rest.document_id)
    Object.assign(slip, rest)
    for (const change of lines ?? []) {
      const line = find<{ line_id: string; unit_price: Money }>(slip.lines, row => row.line_id === change.line_id)
      line.unit_price = change.unit_price
    }
    slip.version += 1
    refresh(slip)
  }
  const settle = (doc: StoredDoc) => {
    if (doc.due && Date.now() >= doc.due && ['QUEUED', 'RUNNING'].includes(doc.state)) { doc.state = 'READY'; doc.recognized = doc.ready ?? null; doc.due = undefined; doc.version += 1 }
    else if (doc.due && doc.state === 'QUEUED') doc.state = 'RUNNING'
    return doc
  }
  const docView = (doc: StoredDoc): DocDetail => {
    const { ready: _ready, due: _due, ...view } = settle(doc), contract = view.recognized?.contract_no
    const used = [...receipts.map(row => ({ no: row.receipt_no, id: row.receipt_id, on: row.received_on, slip: row })), ...shipments.map(row => ({ no: row.shipment_no, id: row.shipment_id, on: row.shipped_on, slip: row }))]
    return {
      ...view,
      used_by: used.filter(row => row.slip.document_id === doc.document_id).map(({ no, id: key, slip }) => ({ no, id: key, status: slip.status, lines: slip.lines.map(({ model_id, quantity }) => ({ model_id, quantity })) })),
      duplicates: used.filter(row => contract && row.slip.status === 'ACTIVE' && row.slip.document_id !== doc.document_id && row.slip.contract_no === contract).map(({ no, id: key, on }) => ({ reason: 'CONTRACT' as const, no, id: key, on })),
    }
  }
  const addDocument = (purpose: DocDetail['purpose'], over: Partial<StoredDoc>) => {
    const doc: StoredDoc = { document_id: id('document'), purpose, state: 'DRAFT', error_code: null, version: 1, created_at: now(), created_by_name: '平台管理员', files: [], recognized: null, used_by: [], duplicates: [], ...over }
    documents.unshift(doc)
    return doc
  }

  const blank = { contract_no: null, total_amount: null, note: null, document_id: null }
  const PHOTO = (file_no: number) => ({ file_no, content_type: 'image/png', byte_size: 900_000 })
  const pad = (value: number) => String(value).padStart(2, '0')
  if (bulk) {
    const BUILT: Array<[Kind, string]> = [['PROBE', '示例水质探头'], ['PROBE', '示例气象探头'], ['CAMERA', '示例枪机'], ['BOX', '示例盒子'], ['PART', '示例接头']]
    for (let i = 1; i <= 20; i += 1) { const [kind, name] = BUILT[i % BUILT.length]; models.push(model(`m-x${i}`, kind, `${name} ${i} 型`, `示例厂家 ${i % 4 + 1}`, kind === 'PART' ? '个' : '台')) }
    for (let i = 1; i <= 24; i += 1) companies.push({ organization_id: `demo-org-${i}`, name: `示例养殖公司 ${pad(i)}`, status: 'ACTIVE' })
    for (let i = 1; i <= 36; i += 1) customers.push({ customer_id: `demo-c${i}`, name: `示例客户 ${pad(i)}`, phone: i % 3 ? `000-0000-00${pad(i)}` : null, organization_id: null, organization_name: null, device_count: 0, version: 1 })
    // 早几个月的进货和出库，日期从早到晚；第一张进货单有 260 台，第一张出库单有 120 台
    const waiting: string[] = []
    for (let i = 0; i < 36; i += 1) {
      const slip = receive({ ...blank, received_on: `2026-${pad(1 + Math.floor(i / 4))}-${pad(3 + i % 4 * 7)}`, supplier: `示例供应商 ${i % 6 + 1}`, contract_no: i % 3 ? `HT-示例-${pad(i)}` : null, lines: [
        { model_id: `m-x${i % 20 + 1}`, quantity: String(i ? 6 + i % 9 : 260), unit_price: i % 5 ? `${120 + i * 7}.00` : null }, { model_id: `m-x${(i + 7) % 20 + 1}`, quantity: String(4 + i % 5), unit_price: `${80 + i * 3}.50` },
      ] })
      waiting.push(...slip.lines.flatMap(line => line.device_codes))
    }
    for (let i = 0; i < 48; i += 1) ship({ ...blank, recipient: i % 3 ? { customer_id: `demo-c${i % 36 + 1}` } : { organization_id: `demo-org-${i % 24 + 1}` }, method: i % 4 ? 'RETAIL' : 'CONTRACT', contract_no: i % 4 ? null : `XS-示例-${pad(i)}`, shipped_on: `2026-${pad(10 + Math.floor(i / 28))}-${pad(1 + i % 28)}`,
      lines: waiting.splice(0, i ? 2 + i % 6 : 120).map(device_code => ({ device_code, unit_price: i % 7 ? `${300 + i * 10}.00` : null })) })
  }
  // 开场：几批存货、几张出库单、两份待核对的单据
  receive({ ...blank, received_on: '2026-11-20', supplier: '供应商乙', lines: [{ model_id: 'm-ed2', quantity: '20', unit_price: null }, { model_id: 'm-do', quantity: '12', unit_price: '260.00' }, { model_id: 'm-wire', quantity: '200', unit_price: '2.30' }] })
  receive({ ...blank, received_on: '2026-12-02', supplier: '供应商甲', contract_no: 'HT-2026-011', total_amount: '14100.00', lines: [{ model_id: 'm-soil', quantity: '30', unit_price: '380.00' }, { model_id: 'm-ptz', quantity: '3', unit_price: '900.00' }] })
  ship({ ...blank, recipient: { organization_id: 'demo-a' }, method: 'CONTRACT', contract_no: 'XS-2026-001', shipped_on: '2026-12-05', total_amount: '8000.00', lines: [...['B2611-0001', 'B2611-0002', 'T2611-0001', 'T2611-0002'].map(device_code => ({ device_code, unit_price: null })), { model_id: 'm-wire', quantity: '80', unit_price: '3.00' }] })
  ship({ ...blank, recipient: { customer_id: 'demo-r1' }, method: 'RETAIL', shipped_on: '2026-12-08', lines: [{ device_code: 'C2612-0001', unit_price: '1200.00' }] })
  move(stateOf('T2612-0030'), 'DAMAGED', 'DAMAGE', '外壳摔裂')
  if (bulk) {
    for (let i = 1; i <= 14; i += 1) addDocument(i % 2 ? 'RECEIPT' : 'SHIPMENT', i % 3 ? { state: 'FAILED', error_code: 'STOCK_RECOGNITION_FAILED', files: [PHOTO(1)] } : { files: [PHOTO(1)] })
    for (let i = 1; i <= 8; i += 1) addDocument('RECEIPT', { state: 'READY', files: [PHOTO(1)], recognized: { ...RECEIPT_READ, party_name: `示例供应商 ${i}`, contract_no: `HT-示例待核对-${i}` } })
    // 一份 36 行的单据：对不上型号的散在各页
    const usual = models.filter(row => row.status === 'ACTIVE')
    addDocument('RECEIPT', { state: 'READY', files: [PHOTO(1)], recognized: {
      ...RECEIPT_READ, party_name: '示例长单供应商', contract_no: 'HT-示例-长单', total_amount: '7200.00', unclear: ['lines.33.unit_price'], pages: [{ file_no: 1, page_no: 1, ok: true }],
      lines: Array.from({ length: 36 }, (_, i) => { const known = usual[i % usual.length], miss = i === 13 || i === 27; return { page_no: 1, name: miss ? `没见过的设备 ${i + 1}` : known.name, kind: known.kind, manufacturer: miss ? null : known.manufacturer, quantity: '2', unit: known.unit, unit_price: '100.00', amount: '200.00', serials: [] } }),
    } })
  }
  addDocument('RECEIPT', { state: 'FAILED', error_code: 'STOCK_RECOGNITION_FAILED', files: [PHOTO(1)] })
  addDocument('RECEIPT', { state: 'READY', files: [PHOTO(1), PHOTO(2)], recognized: RECEIPT_READ })
  addDocument('SHIPMENT', { state: 'READY', files: [PHOTO(1)], recognized: SHIPMENT_READ })

  const page = <T,>(rows: T[], key: (row: T) => string, params: URLSearchParams) => {
    const limit = Number(params.get('limit') ?? 50), after = params.get('after'), from = after ? rows.findIndex(row => key(row) === after) + 1 : 0, items = rows.slice(from, from + limit)
    return { items, next: from + limit < rows.length ? key(items[items.length - 1]) : null }
  }
  const sameContract = <T extends Receipt | Shipment>(rows: T[], params: URLSearchParams) => rows.filter(row => !params.get('contract_no') || row.contract_no === params.get('contract_no'))
  function get(path: string): unknown {
    const [route, search = ''] = path.split('?'), params = new URLSearchParams(search), [, , area, key] = route.split('/').map(decodeURIComponent)
    if (area === 'models') return { items: models.map(counted), aliases, recognition_enabled: true }
    if (area === 'devices' && key) return find(devices, row => row.device_code === key)
    if (area === 'devices') {
      const wanted = (name: string) => params.get(name), text = (wanted('q') ?? '').toLowerCase()
      const rows = devices.filter(row => (!wanted('model_id') || row.model_id === wanted('model_id')) && (!wanted('state') || row.state === wanted('state')) && (!wanted('organization_id') || row.holder?.organization_id === wanted('organization_id')) && (!text || [row.device_code, row.factory_serial, row.holder?.name].some(value => value?.toLowerCase().includes(text))))
      return page(rows.sort((a, b) => a.device_code < b.device_code ? -1 : 1).map(({ receipt: _receipt, shipment: _shipment, history: _history, ...row }) => row), row => row.device_code, params)
    }
    if (area === 'receipts') return key ? receiptView(find(receipts, row => row.receipt_id === key)) : page(sameContract(receipts, params), row => row.receipt_id, params)
    if (area === 'shipments') return key ? shipmentView(find(shipments, row => row.shipment_id === key)) : page(sameContract(shipments, params), row => row.shipment_id, params)
    if (area === 'customers') return { items: customers.map(row => ({ ...row, device_count: devices.filter(device => device.holder?.customer_id === row.customer_id && device.state === 'SHIPPED').length })) }
    if (area === 'documents') return key ? docView(find(documents, row => row.document_id === key)) : { items: documents.map(settle).filter(row => row.purpose === params.get('purpose') && !['USED', 'DISCARDED'].includes(row.state)).map(row => ({ ...row, party_name: row.recognized?.party_name ?? null })) }
    throw fail('RESOURCE_NOT_FOUND', 404)
  }
  function write(path: string, method: string, body: Record<string, unknown>): unknown {
    const [, , area, key, step] = path.split('/').map(decodeURIComponent)
    if (area === 'models' && !key) {
      if (models.some(row => row.name === body.name && row.manufacturer === body.manufacturer)) throw fail('STOCK_MODEL_TAKEN', 409)
      const row = model(id('model'), body.kind as Kind, String(body.name), String(body.manufacturer), String(body.unit))
      models.push(row)
      return row
    }
    if (area === 'models' && step) {
      const delta = String(body.delta), left = partLeft(key)
      if (delta.startsWith('-') && toHundredths(delta.slice(1))! > toHundredths(left)!) throw fail('STOCK_PART_SHORT', 409)
      adjusted.set(key, [...adjusted.get(key) ?? [], delta])
      return counted(modelOf(key))
    }
    if (area === 'models') { const { expected_version, ...rest } = body, row = versioned(modelOf(key), expected_version); Object.assign(row, rest); row.version += 1; return counted(row) }
    if (area === 'devices') {
      const device = versioned(find(devices, row => row.device_code === key), body.expected_version)
      if (method === 'PATCH') { log(device, 'UPDATE', null, { factory_serial: device.factory_serial }, { factory_serial: body.factory_serial }); device.factory_serial = body.factory_serial as string | null; device.version += 1; return device }
      const to = ({ DAMAGE: 'DAMAGED', UNDO_DAMAGE: 'IN_STOCK', SCRAP: 'SCRAPPED', UNDO_SCRAP: 'SHIPPED' } as Record<string, DeviceState>)[String(body.action)]
      move(device, to, String(body.action), String(body.reason))
      return device
    }
    if (area === 'receipts') {
      if (!key) return receive(body as unknown as ReceiptInput)
      const slip = find(receipts, row => row.receipt_id === key)
      if (!step) patchSlip(slip, body as SlipPatch & { expected_version: number })
      else { versioned(slip, body.expected_version); if (!receiptView(slip).can_void) throw fail('STOCK_RECEIPT_IN_USE', 409); for (const code of codesOf(slip)) move(stateOf(code), 'VOID', 'VOID_RECEIPT'); Object.assign(slip, { status: 'VOID', void_reason: body.reason, version: slip.version + 1 }) }
      return receiptView(slip)
    }
    if (area === 'shipments') {
      if (!key) return ship(body as unknown as ShipmentInput)
      const slip = find(shipments, row => row.shipment_id === key)
      if (!step) patchSlip(slip, body as SlipPatch & { expected_version: number })
      else {
        versioned(slip, body.expected_version)
        if (!shipmentView(slip).can_void) throw fail('STOCK_SHIPMENT_IN_USE', 409)
        for (const code of codesOf(slip)) { const device = stateOf(code); move(device, 'IN_STOCK', 'VOID_SHIPMENT'); device.holder = null; device.shipment = null }
        for (const line of slip.lines) if (line.replaces_code) move(stateOf(line.replaces_code), 'SHIPPED', 'UNDO_REPLACED')
        Object.assign(slip, { status: 'VOID', void_reason: body.reason, version: slip.version + 1 })
      }
      return shipmentView(slip)
    }
    if (area === 'customers' && key) {
      const { expected_version, ...rest } = body, row = versioned(find(customers, item => item.customer_id === key), expected_version)
      Object.assign(row, rest)
      if (rest.organization_id) row.organization_name = find(companies, item => item.organization_id === rest.organization_id).name
      for (const device of devices) if (device.holder?.customer_id === key) device.holder = { organization_id: row.organization_id, customer_id: key, name: row.organization_name ?? row.name }
      row.version += 1
      return row
    }
    if (area === 'documents') {
      if (!key) return docView(addDocument(body.purpose as DocDetail['purpose'], {}))
      const doc = settle(find(documents, row => row.document_id === key))
      if (step === 'files') { if (doc.state !== 'DRAFT') throw fail('STOCK_DOCUMENT_STATE', 409); doc.files.push({ file_no: Number(body.file_no), content_type: String(body.content_type), byte_size: String(body.content_base64).length * 3 / 4 }) }
      else {
        versioned(doc, body.expected_version)
        if (step === 'discard') doc.state = 'DISCARDED'
        else { doc.state = 'QUEUED'; doc.due = Date.now() + readingMs; doc.ready = doc.purpose === 'RECEIPT' ? RECEIPT_READ : SHIPMENT_READ; doc.error_code = null }
      }
      doc.version += 1
      return docView(doc)
    }
    throw fail('RESOURCE_NOT_FOUND', 404)
  }
  const replays = new Map<string, unknown>()
  return {
    async readPage<T>(path: string) { return { data: structuredClone(path.startsWith('/organizations') ? companies : []) as T, nextCursor: null } },
    async read<T>(path: string) { return structuredClone(get(path)) as T },
    async write<T>(path: string, method: 'POST' | 'PATCH', payload: Record<string, unknown>, key: string) {
      const replay = `${method} ${path}|${key}`
      if (!replays.has(replay)) replays.set(replay, structuredClone(write(path, method, structuredClone(payload))))
      return structuredClone(replays.get(replay)) as T
    },
    async file(path: string) { return drawPage(`示例单据 第 ${path.split('/').pop()} 页`) },
  }
}
