import { addDevice, codeCount, dropDevice, findIssues, learned, linesFrom, matchRecipient, pickDevices, receiptLines, remaining, shipmentLines, type Header } from './match'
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
  expect(receiptLines([lines[1]], MODELS, new Map())).toEqual([{ model_id: 'box', quantity: '2', unit_price: null }, { model_id: 'probe', quantity: '6', unit_price: null }])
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
  const scanned = addDevice([line], { device_code: 'B2612-0003', model_id: 'box' })
  expect(shipmentLines(scanned, pickDevices(scanned, MODELS, stock(codes)), false)).toEqual([{ device_code: 'B2612-0001', unit_price: '500.00' }, { device_code: 'B2612-0003', unit_price: '500.00' }])
  const [wire] = linesFrom(read([row({ name: '485 线', kind: 'PART', quantity: '100' })]), MODELS, [], 'RECEIPT')
  expect(pickDevices([wire], MODELS, new Map()).get(wire.key)).toEqual([{ model_id: 'wire', device: false, codes: [], quantity: '80', short: '20' }])
})

it('收货方名称完全一致才自动选，相近的只列出来', () => {
  const companies = [{ organization_id: 'a', name: '示例水产养殖有限公司' }, { organization_id: 'b', name: '东湖果园' }]
  expect(matchRecipient('示例水产养殖有限公司', companies, []).chosen).toMatchObject({ type: 'COMPANY', id: 'a' })
  expect(matchRecipient('示例水产养殖公司', companies, [])).toEqual({ chosen: null, similar: [{ type: 'COMPANY', id: 'a', name: '示例水产养殖有限公司' }] })
  expect(matchRecipient('客户乙', companies, [])).toEqual({ chosen: null, similar: [] })
})

it('再进一批：只剩没进的数量，套装拆开算', () => {
  const lines = linesFrom(read([row({ quantity: '5' }), row({ name: '土壤探头', quantity: '4' }), row({ name: '监测设备', quantity: '2' })]), MODELS, [{ text: '监测设备', bundle: [{ model_id: 'box', quantity: '1' }, { model_id: 'wire', quantity: '10' }] }], 'RECEIPT')
  const rest = remaining(lines, [{ model_id: 'box', quantity: '6' }, { model_id: 'probe', quantity: '4' }], MODELS)
  expect(receiptLines(rest, MODELS, new Map()).map(({ model_id, quantity }) => [model_id, quantity])).toEqual([['box', '1'], ['wire', '20']])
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
