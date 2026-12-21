import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import StockPage from './StockPage'
import { createDemoStockTransport, setStockTransport, stockApi, type StockTransport } from './stock.api'

let writes: Array<{ path: string; body: Record<string, unknown>; key: string }>, fail: ((path: string) => unknown) | null
beforeEach(() => {
  const demo = createDemoStockTransport()
  writes = []; fail = null
  const transport: StockTransport = {
    ...demo,
    write: async (path, method, body, key) => { writes.push({ path, body, key }); const reason = fail?.(path); if (reason) throw reason; return demo.write(path, method, body, key) },
    file: async () => new Blob(['x']),
  }
  setStockTransport(transport)
  vi.stubGlobal('scrollTo', vi.fn())
  URL.createObjectURL = vi.fn(() => 'blob:page'); URL.revokeObjectURL = vi.fn()
})
afterEach(() => { setStockTransport(null); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
const openTab = async (name: string) => { render(<StockPage />); fireEvent.click(await screen.findByRole('tab', { name })) }
const post = (path: string) => writes.filter(item => item.path === path)

it('进货核对：打开就填好，光标在第一处要看的地方；选新建后一次确认，结果不明时用原编号重试', async () => {
  await openTab('进货')
  fireEvent.click(await screen.findByRole('button', { name: '去核对' }))
  expect(await screen.findByLabelText('供应商')).toHaveValue('供应商甲')
  expect(screen.getByLabelText('合同编号')).toHaveValue('HT-2026-018')
  const soil = within(screen.getByRole('article', { name: '五合一土壤传感器' }))
  expect(soil.getByLabelText('型号')).toHaveFocus()
  expect(within(screen.getByRole('region', { name: '没有计入库存' })).getByText(/运费/)).toBeInTheDocument()
  // 型号没选不能确认
  fireEvent.click(screen.getByRole('button', { name: /^确认进货/ }))
  expect(writes).toEqual([])
  fireEvent.change(soil.getByLabelText('型号'), { target: { value: 'NEW' } })
  expect(soil.getByLabelText('名称')).toHaveValue('五合一土壤传感器')
  fail = path => path === '/stock/receipts' && post(path).length === 1 && Object.assign(new Error('ADMIN_NETWORK_UNAVAILABLE'), { reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  fireEvent.click(screen.getByRole('button', { name: '确认进货，生成 50 个编号' }))
  expect(await screen.findByText('还不确定有没有保存成功，请再点一次。')).toBeInTheDocument()
  expect(screen.getByLabelText('供应商')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '确认进货，生成 50 个编号' }))
  expect(await screen.findByRole('dialog', { name: /^JH-/ })).toBeInTheDocument()

  expect(post('/stock/models')).toHaveLength(1)
  const [first, second] = post('/stock/receipts')
  expect(second).toEqual(first)
  expect(first.body).toMatchObject({
    supplier: '供应商甲', contract_no: 'HT-2026-018', total_amount: '18060.00', document_id: expect.any(String),
    lines: [{ model_id: 'm-ed2', quantity: '20', unit_price: '300.00' }, { model_id: expect.any(String), quantity: '30', unit_price: '380.00' }, { model_id: 'm-wire', quantity: '200', unit_price: null }],
    aliases: [{ text: '五合一土壤传感器', model_id: expect.any(String) }],
  })
})

it('出库：选型号和台数，系统挑好设备；设备刚被别人出库时说明白，不离开页面', async () => {
  await openTab('出库')
  fireEvent.click(await screen.findByRole('button', { name: '手工填' }))
  fireEvent.change(await screen.findByLabelText('收货方'), { target: { value: 'COMPANY:demo-b' } })
  fireEvent.click(screen.getByRole('button', { name: '加一行' }))
  fireEvent.change(screen.getByLabelText('型号'), { target: { value: 'm-ed2' } })
  fireEvent.change(screen.getByLabelText('数量'), { target: { value: '2' } })
  const codes = await screen.findByRole('list', { name: 'ED2 盒子的设备编号' })
  expect(within(codes).getAllByRole('button').map(button => button.getAttribute('aria-label'))).toEqual(['换掉 B2611-0003', '换掉 B2611-0004'])
  fireEvent.click(within(codes).getByRole('button', { name: '换掉 B2611-0003' }))
  fail = () => Object.assign(new Error('STOCK_DEVICE_TAKEN'), { reasonCode: 'STOCK_DEVICE_TAKEN', status: 409 })
  fireEvent.click(screen.getByRole('button', { name: '确认出库 2 台' }))
  expect(await screen.findByText(/有设备刚被出库或状态变了/)).toBeInTheDocument()
  fail = null
  fireEvent.click(screen.getByRole('button', { name: '确认出库 2 台' }))
  expect(await screen.findByRole('dialog', { name: /^CK-/ })).toBeInTheDocument()
  await waitFor(() => expect(post('/stock/shipments')).toHaveLength(2))
  const [first, second] = post('/stock/shipments')
  expect(second.key).not.toBe(first.key)
  expect(second.body).toMatchObject({ recipient: { organization_id: 'demo-b' }, method: 'RETAIL', lines: [{ device_code: 'B2611-0004', unit_price: null }, { device_code: 'B2611-0005', unit_price: null }] })
})

it('作废后重录：带出原来那张单的收货方、合同、价钱和设备', async () => {
  await openTab('出库')
  fireEvent.click(await screen.findByRole('button', { name: 'CK-20261205-01' }))
  fireEvent.click(await screen.findByRole('button', { name: '作废' }))
  fireEvent.change(screen.getByLabelText(/原因/), { target: { value: '数量录错了' } })
  fireEvent.click(within(screen.getByRole('alertdialog', { name: /^作废/ })).getByRole('button', { name: '作废' }))
  fireEvent.click(await screen.findByRole('button', { name: '重录' }))
  // 收货方、方式、合同编号、总金额都带过来，设备还是原来那几台
  expect(await screen.findByLabelText('收货方')).toHaveValue('COMPANY:demo-a')
  expect(screen.getByLabelText('方式')).toHaveValue('CONTRACT')
  expect(screen.getByLabelText('合同总金额')).toHaveValue('8000.00')
  const send = await screen.findByRole('button', { name: '确认出库 4 台' })
  fireEvent.click(send)
  expect(await screen.findByRole('dialog', { name: /^CK-/ })).toBeInTheDocument()
  expect(post('/stock/shipments')[0].body).toMatchObject({
    recipient: { organization_id: 'demo-a' }, contract_no: 'XS-2026-001', total_amount: '8000.00', shipped_on: '2026-12-05',
    lines: [...['B2611-0001', 'B2611-0002', 'T2611-0001', 'T2611-0002'].map(device_code => ({ device_code, unit_price: null })), { model_id: 'm-wire', quantity: '80', unit_price: '3.00' }],
  })
})

it('重录时原来那台已经不在库：写明是哪台，再点一次才出库', async () => {
  await openTab('出库')
  fireEvent.click(await screen.findByRole('button', { name: 'CK-20261205-01' }))
  fireEvent.click(await screen.findByRole('button', { name: '作废' }))
  fireEvent.change(screen.getByLabelText(/原因/), { target: { value: '价钱录错了' } })
  fireEvent.click(within(screen.getByRole('alertdialog', { name: /^作废/ })).getByRole('button', { name: '作废' }))
  const redo = await screen.findByRole('button', { name: '重录' })
  await stockApi.deviceState('B2611-0002', { action: 'DAMAGE', reason: '外壳裂了', expected_version: (await stockApi.device('B2611-0002')).version }, 'damage-1')
  fireEvent.click(redo)
  const send = await screen.findByRole('button', { name: '确认出库 4 台' })
  expect(await screen.findByText('B2611-0002 已经不在库，请核对')).toBeInTheDocument()
  fireEvent.click(send)
  expect(await screen.findByText('B2611-0002 已经不在库，换成了别的，核对好再点一次')).toBeInTheDocument()
  expect(post('/stock/shipments')).toEqual([])
  fireEvent.click(send)
  await waitFor(() => expect(post('/stock/shipments')).toHaveLength(1))
  expect(JSON.stringify(post('/stock/shipments')[0].body)).not.toContain('B2611-0002')
})

it('手工填的合同编号开过单：先说开过哪张，再点一次才提交', async () => {
  await openTab('进货')
  fireEvent.click(await screen.findByRole('button', { name: '手工填' }))
  fireEvent.change(await screen.findByLabelText('合同编号'), { target: { value: 'HT-2026-011' } })
  fireEvent.change(screen.getByLabelText('型号'), { target: { value: 'm-ed2' } })
  const send = screen.getByRole('button', { name: '确认进货，生成 1 个编号' })
  fireEvent.click(send)
  expect(await screen.findByText(/合同编号 HT-2026-011 已经开过 JH-20261202-01/)).toBeInTheDocument()
  expect(writes).toEqual([])
  fireEvent.click(send)
  await waitFor(() => expect(post('/stock/receipts')).toHaveLength(1))
})

it('不能作废时说清是哪几台', async () => {
  await openTab('进货')
  fireEvent.click(await screen.findByRole('button', { name: 'JH-20261120-01' }))
  fireEvent.click(await screen.findByRole('button', { name: '作废' }))
  expect(await screen.findByText(/已经出库或报损：B2611-0001、B2611-0002/)).toBeInTheDocument()
  expect(writes).toEqual([])
})

it('进货的一套里有没建过的型号：当场新建', async () => {
  await openTab('进货')
  fireEvent.click(await screen.findByRole('button', { name: '去核对' }))
  const soil = within(await screen.findByRole('article', { name: '五合一土壤传感器' }))
  fireEvent.change(soil.getByLabelText('型号'), { target: { value: 'BUNDLE' } })
  fireEvent.change(soil.getByLabelText('一套里有'), { target: { value: 'NEW' } })
  const made = within(await screen.findByRole('dialog', { name: '新建型号' }))
  fireEvent.change(made.getByLabelText('类别'), { target: { value: 'PROBE' } })
  fireEvent.change(made.getByLabelText('名称'), { target: { value: '浊度探头' } })
  fireEvent.click(made.getByRole('button', { name: '建好' }))
  await waitFor(() => expect(soil.getByLabelText('一套里有')).toHaveDisplayValue('浊度探头'))
  expect(screen.getByRole('button', { name: '确认进货，生成 50 个编号' })).toBeInTheDocument()
})
