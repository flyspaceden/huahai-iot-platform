import { addDevice, carryReplaces, codeCount, dropDevice, dropReplaced, editLine, findIssues, learned, linesFrom, matchRecipient, pickDevices, receiptLines, remaining, reviewTotal, settleModel, shipmentLines, type Header, type Line } from './match'
import { moneyText, readMoney, sumLines } from './money'
import type { Alias, Model, Recognized, RecognizedLine } from './stock.api'

const model = (model_id: string, kind: Model['kind'], name: string, over: Partial<Model> = {}): Model => ({ model_id, kind, name, manufacturer: '厂家甲', unit: '台', status: 'ACTIVE', version: 1, in_stock: '0', shipped: '0', damaged: 0, ...over })
const MODELS = [model('box', 'BOX', 'ED2 盒子'), model('probe', 'PROBE', '土壤探头'), model('wire', 'PART', '485 线', { in_stock: '80', unit: '米' }), model('old', 'BOX', 'ED1 盒子', { status: 'DISABLED' })]
const row = (over: Partial<RecognizedLine>): RecognizedLine => ({ page_no: 1, name: 'ED2 盒子', kind: 'BOX', manufacturer: null, quantity: '2', unit: '台', unit_price: null, amount: null, serials: [], ...over })
const read = (lines: RecognizedLine[], over: Partial<Recognized> = {}): Recognized => ({ party_name: '供应商甲', contact_name: null, phone: null, contract_no: 'HT-1', document_date: null, total_amount: null, lines, unclear: [], pages: [{ file_no: 1, page_no: 1, ok: true }], ...over })
const header = (over: Partial<Header> = {}): Header => ({ party: '供应商甲', contract_no: 'HT-1', total_amount: '', touched: [], ...over })
const stock = (codes: string[]) => new Map([['box', { codes, complete: true }]])

it('金额用整数算，没填和 0 分开', () => {
  expect(sumLines([{ quantity: '3', unit_price: '0.10' }, { quantity: '1', unit_price: '0.20' }])).toEqual({ total: '0.50', complete: true })
  expect(sumLines([{ quantity: '2', unit_price: '300' }, { quantity: '1', unit_price: '' }])).toEqual({ total: '600.00', complete: false })
  expect(sumLines([{ quantity: '2', unit_price: null }]).total).toBeNull()
  expect([moneyText(null), moneyText('0.00'), moneyText('12300.00')]).toEqual(['–', '¥0.00', '¥12,300.00'])
  expect([readMoney(''), readMoney('0'), readMoney('￥1,200.5'), readMoney('1.234')]).toEqual([null, '0.00', '1200.50', undefined])
})

it('先按记住的写法、再按名称加厂家对型号；停用的、同名不同厂家的不算；运费不计入库存', () => {
  const aliases: Alias[] = [{ text: '监测主机', model_id: 'box' }, { text: '监测设备', bundle: [{ model_id: 'box', quantity: '1' }, { model_id: 'probe', quantity: '3' }] }]
  const lines = linesFrom(read([row({ name: '监测 主机' }), row({ name: '监测设备' }), row({ name: 'ｅｄ2盒子', manufacturer: '厂家甲' }), row({ manufacturer: '厂家乙' }), row({ name: 'ED1 盒子' }), row({ name: '运费', kind: 'OTHER' })]), MODELS, aliases, 'RECEIPT')
  expect(lines.map(line => line.target.type)).toEqual(['MODEL', 'BUNDLE', 'MODEL', 'UNSET', 'UNSET', 'SKIP'])
  // 套装按套数展开，单台不编价格
  expect(receiptLines([lines[1]], MODELS)).toEqual([{ model_id: 'box', quantity: '2', unit_price: null }, { model_id: 'probe', quantity: '6', unit_price: null }])
  expect(codeCount(lines, MODELS)).toBe(12)
})

it('标黄：看不清、没读到、型号没对上、乘不出金额、加不出总数；没读全的页和行也算', () => {
  const recognized = read([
    row({ unit_price: '300.00', amount: '600.00' }), row({ name: '', unit_price: '10.00', amount: '20.00' }), row({ name: '土壤探头', quantity: '3', unit_price: '100.00', amount: '350.00' }), row({ name: '485 线', kind: 'PART' }),
  ], { contract_no: null, total_amount: '900.00', unclear: ['contract_no', 'lines.1.name', 'lines.3.quantity', 'lines'], pages: [{ file_no: 1, page_no: 1, ok: true }, { file_no: 2, page_no: 2, ok: false }] })
  const lines = linesFrom(recognized, MODELS, [], 'RECEIPT'), issues = findIssues(header({ contract_no: '', total_amount: '900.00' }), lines, MODELS, recognized, 'RECEIPT')
  expect(Object.fromEntries(issues.map(issue => [issue.path, issue.text]))).toEqual({
    contract_no: '看不清', pages: '第 2 页没读出来，请对照原图补上', lines: '这张单行数太多，没有读全，请对照原图补齐',
    'r1.target': '品名看不清，选一个型号', 'r2.unit_price': '乘出来 300.00，单据写 350.00', 'r3.quantity': '看不清', 'r3.unit_price': '没读到',
  })
  const priced = read([row({ unit_price: '300.00', amount: '600.00' })], { total_amount: '700.00' })
  expect(findIssues(header({ total_amount: '700.00' }), linesFrom(priced, MODELS, [], 'RECEIPT'), MODELS, priced, 'RECEIPT')).toEqual([{ path: 'total_amount', text: '各行加起来 600.00', stop: false }])
})

it('只记住人选的、和系统自己对的不一样的写法', () => {
  const [same, picked] = linesFrom(read([row({}), row({ name: '五合一' })]), MODELS, [], 'RECEIPT')
  expect(learned([same, { ...picked, target: { type: 'MODEL', model_id: 'probe' } }])).toEqual([{ text: '五合一', model_id: 'probe' }])
})

it('出库按编号从小到大挑，不够写明差几台；换掉一台补下一台，扫进来的优先', () => {
  const [line] = linesFrom(read([row({ quantity: '2', unit_price: '500.00' })]), MODELS, [], 'RECEIPT'), codes = ['B2612-0001', 'B2612-0002', 'B2612-0003']
  const pick = (lines: typeof line[], from = codes) => pickDevices(lines, MODELS, stock(from)).get(line.key)![0]
  expect(pick([line])).toMatchObject({ codes: ['B2612-0001', 'B2612-0002'], short: '0' })
  expect(pick([line], ['B2612-0001'])).toMatchObject({ codes: ['B2612-0001'], short: '1' })
  expect(pick(dropDevice([line], line.key, 'B2612-0001')).codes).toEqual(['B2612-0002', 'B2612-0003'])
  const scanned = addDevice([line], { device_code: 'B2612-0003', model_id: 'box' }, MODELS, stock(codes))
  expect(shipmentLines(scanned, pickDevices(scanned, MODELS, stock(codes)), false)).toEqual([{ device_code: 'B2612-0001', unit_price: '500.00' }, { device_code: 'B2612-0003', unit_price: '500.00' }])
  const [wire] = linesFrom(read([row({ name: '485 线', kind: 'PART', quantity: '100' })]), MODELS, [], 'RECEIPT')
  expect(pickDevices([wire], MODELS, new Map()).get(wire.key)).toEqual([{ model_id: 'wire', device: false, codes: [], quantity: '80', short: '20' }])
})

it('收货方名称完全一致才自动选，相近的只列出来', () => {
  const companies = [{ organization_id: 'a', name: '示例水产养殖有限公司' }, { organization_id: 'b', name: '东湖果园' }]
  expect(matchRecipient('示例水产养殖有限公司', null, companies, []).chosen).toMatchObject({ type: 'COMPANY', id: 'a' })
  expect(matchRecipient('示例水产养殖公司', null, companies, [])).toEqual({ chosen: null, similar: [{ type: 'COMPANY', id: 'a', name: '示例水产养殖有限公司' }] })
  expect(matchRecipient('客户乙', null, companies, [])).toEqual({ chosen: null, similar: [] })
})

it('再进一批：只剩没进的数量，套装拆开算', () => {
  const lines = linesFrom(read([row({ quantity: '5' }), row({ name: '土壤探头', quantity: '4' }), row({ name: '监测设备', quantity: '2' })]), MODELS, [{ text: '监测设备', bundle: [{ model_id: 'box', quantity: '1' }, { model_id: 'wire', quantity: '10' }] }], 'RECEIPT')
  const rest = remaining(lines, [{ model_id: 'box', quantity: '6' }, { model_id: 'probe', quantity: '4' }], MODELS)
  expect(receiptLines(rest, MODELS).map(({ model_id, quantity }) => [model_id, quantity])).toEqual([['box', '1'], ['wire', '20']])
})

it('停用的型号：有存货的能出库，不能进货', () => {
  const models = MODELS.map(item => item.model_id === 'old' ? { ...item, in_stock: '3' } : item), recognized = read([row({ name: 'ED1 盒子' })])
  expect(linesFrom(recognized, models, [], 'SHIPMENT')[0].target).toEqual({ type: 'MODEL', model_id: 'old' })
  expect(linesFrom(recognized, models, [], 'RECEIPT')[0].target).toEqual({ type: 'UNSET' })
  expect(linesFrom(recognized, MODELS, [], 'SHIPMENT')[0].target).toEqual({ type: 'UNSET' })
})

it('读出来的内容超长：不截掉，标出来，改短才能确认', () => {
  const contract_no = 'H'.repeat(65), recognized = read([row({ serials: ['S'.repeat(65)] })], { contract_no }), lines = linesFrom(recognized, MODELS, [], 'RECEIPT')
  expect(findIssues(header({ contract_no }), lines, MODELS, recognized, 'RECEIPT')).toEqual([
    { path: 'contract_no', text: '太长了，最多 64 个字', stop: true }, { path: 'r0.serials', text: '一个序列号最多 64 个字', stop: true },
  ])
})

const SET: Alias[] = [{ text: '监测设备', bundle: [{ model_id: 'box', quantity: '1' }, { model_id: 'probe', quantity: '1' }] }]
const paths = (lines: Line[], recognized: Recognized, purpose: 'RECEIPT' | 'SHIPMENT' = 'RECEIPT') => Object.fromEntries(findIssues(header({ touched: ['total_amount'] }), lines, MODELS, recognized, purpose).map(issue => [issue.path, issue.text]))

it('套装写法里的数量规范后再交', () => {
  const [line] = linesFrom(read([row({ name: '一套' })]), MODELS, [], 'RECEIPT'), items = ['２', '1,000', '02'].map(quantity => ({ model_id: 'wire', quantity }))
  expect(learned([{ ...line, target: { type: 'BUNDLE', items } }])).toEqual([{ text: '一套', bundle: ['2', '1000', '2'].map(quantity => ({ model_id: 'wire', quantity })) }])
})

it('扫编号先填有空位的行，套装里的也算，都满了才多出一台', () => {
  const codes = ['B2612-0001', 'B2612-0002', 'B2612-0003', 'B2612-0004'], have = stock(codes)
  let lines = linesFrom(read([row({ name: '监测设备', quantity: '1' }), row({ quantity: '1' })]), MODELS, SET, 'SHIPMENT')
  const scan = (code: string) => { lines = addDevice(lines, { device_code: code, model_id: 'box' }, MODELS, have) }
  const picked = () => { const picks = pickDevices(lines, MODELS, have); return lines.map(line => picks.get(line.key)!.find(pick => pick.model_id === 'box')!.codes) }
  scan('B2612-0004'); expect(picked()).toEqual([['B2612-0004'], ['B2612-0001']])
  scan('B2612-0003'); scan('B2612-0003'); expect(picked()).toEqual([['B2612-0004'], ['B2612-0003']])
  scan('B2612-0002'); expect(picked()).toEqual([['B2612-0004'], ['B2612-0002', 'B2612-0003']])
})

it('换新：设备换了，换下哪台跟着移；没有新设备接的清掉并标黄', () => {
  const [line] = linesFrom(read([row({ quantity: '2' })]), MODELS, [], 'SHIPMENT'), codes = ['B2612-0001', 'B2612-0002', 'B2612-0003']
  const pick = (lines: Line[], from = codes) => pickDevices(lines, MODELS, stock(from))
  const lines = [{ ...line, replaces: { 'B2612-0001': 'B2611-0001', 'B2612-0002': 'B2611-0002' } }], before = pick(lines)
  expect(carryReplaces(lines, before, before)).toBe(lines)
  const dropped = dropDevice(lines, line.key, 'B2612-0001')
  expect(carryReplaces(dropped, before, pick(dropped))[0]).toMatchObject({ replaces: { 'B2612-0002': 'B2611-0002', 'B2612-0003': 'B2611-0001' }, unpaired: [] })
  expect(carryReplaces(lines, before, pick(lines, codes.slice(1)))[0].replaces).toEqual({ 'B2612-0002': 'B2611-0002', 'B2612-0003': 'B2611-0001' })
  const fewer = editLine(lines, line.key, { quantity: '1' })
  expect(carryReplaces(fewer, before, pick(fewer))[0]).toMatchObject({ replaces: { 'B2612-0001': 'B2611-0001' }, unpaired: ['B2611-0002'] })
  const typing = editLine(lines, line.key, { quantity: '' })
  expect(carryReplaces(typing, before, pick(typing))).toBe(typing)
})

it('套装也核对金额；合计把套装按单据金额算进去，单台价格仍留空', () => {
  const recognized = read([row({ name: '监测设备', quantity: '2', unit_price: '3500.00', amount: '7000.00' }), row({ name: '485 线', kind: 'PART', quantity: '60', unit_price: '5.00', amount: '300.00' })])
  const lines = linesFrom(recognized, MODELS, SET, 'RECEIPT')
  expect(paths(lines, recognized)).toEqual({})
  expect(reviewTotal(lines, MODELS)).toEqual({ total: '7300.00', complete: true })
  expect(receiptLines(lines, MODELS).map(item => item.unit_price)).toEqual([null, null, '5.00'])
  const three = editLine(lines, 'r0', { quantity: '3' })
  expect(paths(three, recognized)).toEqual({ 'r0.quantity': '乘出来 10500.00，单据写 7000.00' })
  expect(reviewTotal(three, MODELS).total).toBe('10800.00')
  // 出库时一套没配齐，算不出钱
  expect(reviewTotal(lines, MODELS, pickDevices(lines, MODELS, stock(['B2612-0001'])))).toEqual({ total: '300.00', complete: false })
})

it('自动对上的型号，厂家对不上或看不清要标黄；人选过的不标', () => {
  const aliases: Alias[] = [{ text: '主机', model_id: 'box' }], check = (manufacturer: string | null, unclear: string[] = []) => { const recognized = read([row({ name: '主机', manufacturer })], { unclear }); return paths(linesFrom(recognized, MODELS, aliases, 'RECEIPT'), recognized) }
  expect(check('厂家乙')).toEqual({ 'r0.target': '单据上的厂家是“厂家乙”' })
  expect([check('厂家甲有限公司'), check(null)]).toEqual([{}, {}])
  expect(check(null, ['lines.0.manufacturer'])).toEqual({ 'r0.target': '厂家看不清' })
  const recognized = read([row({ name: '主机', manufacturer: '厂家乙' })])
  expect(paths(editLine(linesFrom(recognized, MODELS, aliases, 'RECEIPT'), 'r0', { target: { type: 'MODEL', model_id: 'box' } }, 'target'), recognized)).toEqual({})
})

it('零售客户同名但电话不同，不自动选', () => {
  const customers = [{ customer_id: 'c', name: '客户乙', phone: '138 0000 0000', organization_id: null, organization_name: null, device_count: 0, version: 1 }]
  expect(matchRecipient('客户乙', '+86 13800000000', [], customers).chosen).toMatchObject({ id: 'c' })
  expect(matchRecipient('客户乙', null, [], customers).chosen).toMatchObject({ id: 'c' })
  expect(matchRecipient('客户乙', '13900000000', [], customers)).toEqual({ chosen: null, similar: [{ type: 'CUSTOMER', id: 'c', name: '客户乙' }] })
})

it('再出一批时套装拆出来的行：不改掉记住的套装，不标没读到单价', () => {
  const recognized = read([row({ name: '监测设备', quantity: '2', unit_price: '3500.00', amount: '7000.00' })]), rest = remaining(linesFrom(recognized, MODELS, SET, 'SHIPMENT'), [{ model_id: 'box', quantity: '1' }], MODELS)
  expect(rest.map(line => line.quantity)).toEqual(['1', '2'])
  expect(paths(rest, recognized, 'SHIPMENT')).toEqual({})
  expect(learned(editLine(rest, rest[0].key, { target: { type: 'MODEL', model_id: 'probe' } }, 'target'))).toEqual([])
})

it('新型号：同名两行类别不同拦住；同一品名的内容一起填；建好后换成已有型号', () => {
  const recognized = read([row({ name: '新货' }), row({ name: '新货' })]), draft = { kind: 'BOX' as const, name: '新货', manufacturer: '', unit: '台' }
  let lines = editLine(linesFrom(recognized, MODELS, [], 'RECEIPT'), 'r0', { target: { type: 'NEW', model: draft } }, 'target')
  lines = editLine(lines, 'r0', { target: { type: 'NEW', model: { ...draft, kind: 'CAMERA' } } }, 'target')
  expect(lines[1].target).toEqual({ type: 'NEW', model: { ...draft, kind: 'CAMERA' } })
  expect(paths(lines, recognized)).toEqual({})
  const mixed = editLine(lines, 'r1', { target: { type: 'NEW', model: draft } }, 'target')
  expect(mixed[0]).toBe(lines[0])
  expect(paths(mixed, recognized)).toEqual({ 'r1.target': '和上面同名的新型号，类别、单位要一样' })
  expect(settleModel(lines, draft, 'made').map(line => line.target)).toEqual([{ type: 'MODEL', model_id: 'made' }, { type: 'MODEL', model_id: 'made' }])
})

it('展开后超过上限直接标出来', () => {
  const big = read([row({ name: '监测设备', quantity: '501' })]), many = read(Array.from({ length: 26 }, () => row({ name: '监测设备', quantity: '1' })))
  expect(paths(linesFrom(big, MODELS, SET, 'RECEIPT'), big)).toEqual({ 'r0.quantity': '展开后一种最多 500 台' })
  expect(paths(linesFrom(many, MODELS, SET, 'RECEIPT'), many)).toEqual({ count: '一张单最多 50 行，现在 52 行，请分成两张' })
})

it('换新重录：旧设备已经不在这位客户手里，不再配着，记下来让人重选', () => {
  const line = { ...linesFrom(null, [], [], 'SHIPMENT')[0], key: 'a', replaces: { 'B-1': 'OLD-1', 'B-2': 'OLD-2' }, unpaired: [] } as unknown as Line
  expect(dropReplaced([line], new Set(['OLD-1']))[0]).toMatchObject({ replaces: { 'B-1': 'OLD-1' }, unpaired: ['OLD-2'] })
  expect(dropReplaced([line], new Set(['OLD-1', 'OLD-2']))[0]).toBe(line)
})
