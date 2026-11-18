import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = 'catalog-company-a', otherCompany = 'catalog-company-b'
const lot = { lot_id: 'new-lot', lot_number: '饲料001', product_id: 'product' }
const bootstrap = {
  organization: { organization_id: company, name: '甲公司' },
  member: { user_id: 'owner', role_code: 'COMPANY_ADMIN', is_company_permission_owner: true, scope_mode: 'ALL_COMPANY', permissions: ['inventory.read', 'inventory.purchase', 'inventory.transfer', 'inventory.issue', 'inventory.return'] },
  stations: [{ station_id: 'base', name: '基地' }], groups: [], units: [], species: [], feed_lots: [],
  warehouses: [{ warehouse_id: 'company-store', name: '公司总仓', warehouse_type: 'COMPANY', station_id: null }, { warehouse_id: 'base-store', name: '基地仓', warehouse_type: 'BASE', station_id: 'base' }],
  feed_products: [{ product_id: 'product', name: '配合饲料', brand: '品牌甲' }], business_timezones: {}, capabilities: {},
}
const updated = { ...bootstrap, feed_lots: [lot], warehouses: [...bootstrap.warehouses, { warehouse_id: 'new-store', name: '新仓库', warehouse_type: 'BASE', station_id: 'base' }], groups: [{ group_id: 'group', station_id: 'base', name: '新组' }], units: [{ unit_id: 'pond', station_id: 'base', group_id: 'group', name: '新塘' }] }
const response = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => response({ items, has_more: false, next_cursor: null })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear() })

async function createLotAndImmediatelyOpenDocument(failFirstSave = false) {
  sessionStorage.clear()
  let created = false, refreshCount = 0, finishRefresh: ((value: Response) => void) | undefined
  const documents: Record<string, unknown>[] = [], paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'test' })
    if (path.split('?')[0].endsWith('/me/companies')) return page([{ organization_id: company, name: '甲公司' }, { organization_id: otherCompany, name: '乙公司' }])
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'test' })
    if (path.endsWith('/bootstrap')) {
      if (path.includes(otherCompany)) return response({ ...bootstrap, organization: { organization_id: otherCompany, name: '乙公司' }, feed_lots: [{ lot_id: 'other-lot', lot_number: '乙公司批号' }] })
      if (created && ++refreshCount === 1) return new Promise<Response>(resolve => { finishRefresh = resolve })
      return response(created ? updated : bootstrap)
    }
    if (path.includes('/inventory/operation-options?')) {
      const query = new URL(path, 'http://localhost').searchParams
      return response({ operation: query.get('operation'), kind: query.get('kind'), items: bootstrap.feed_products, has_more: false, next_cursor: null })
    }
    if (path.endsWith('/feed-lots') && init.method === 'POST') { created = true; return response(lot, 201) }
    if (path.endsWith('/inventory/documents') && init.method === 'POST') {
      documents.push(JSON.parse(String(init.body)))
      if (failFirstSave && documents.length === 1) return response({ reason_code: 'HTTP_503', message: '结果未知' }, 503)
      return response({ record_id: 'record', revision: 1, effect_status: 'POSTED', review_status: 'EXEMPT' })
    }
    if (path.includes('/sync/receipts/')) return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    return page([])
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '甲公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '新增批号' }))
  const createForm = within(screen.getByRole('dialog', { name: '新增批号' }))
  await createForm.findByRole('option', { name: '品牌甲 / 配合饲料' })
  fireEvent.change(createForm.getByLabelText('产品'), { target: { value: 'product' } })
  fireEvent.change(createForm.getByLabelText('批号'), { target: { value: '饲料001' } })
  fireEvent.click(createForm.getByRole('button', { name: '新增批号' }))
  await waitFor(() => expect(finishRefresh).toBeTypeOf('function'))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '新增批号' })).not.toBeInTheDocument())
  fireEvent.click(screen.getByRole('button', { name: '记录仓库单据' }))
  const dialog = screen.getByRole('dialog', { name: '记录仓库单据' })
  return { dialog, form: within(dialog), documents, paths, release: async () => { await act(async () => { finishRefresh!(response(updated)) }) } }
}

it.each(['PURCHASE', 'TRANSFER', 'ISSUE'])('新批号后立即打开 %s，延迟目录返回即更新选项且保留原输入', async operation => {
  const { form, dialog, documents, paths, release } = await createLotAndImmediatelyOpenDocument()
  fireEvent.change(form.getByLabelText('单据类型'), { target: { value: operation } })
  expect(within(form.getByLabelText('批号')).getAllByRole('option')).toHaveLength(1)
  fireEvent.change(form.getByLabelText('公斤'), { target: { value: '12.125' } })
  fireEvent.change(form.getByLabelText('备注'), { target: { value: '目录回来前已填写' } })
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2020-10-25T10:30' } })
  const warehouseLabel = operation === 'PURCHASE' ? '接收仓库' : '发出仓库'
  fireEvent.change(form.getByLabelText(warehouseLabel), { target: { value: 'base-store' } })
  await release()
  expect(screen.getByRole('dialog', { name: '记录仓库单据' })).toBe(dialog)
  expect(form.getByRole('option', { name: '饲料001' })).toBeVisible()
  expect(within(form.getByLabelText(warehouseLabel)).getByRole('option', { name: '新仓库' })).toBeVisible()
  expect(form.getByLabelText(warehouseLabel)).toHaveValue('base-store')
  expect(form.getByLabelText('公斤')).toHaveValue('12.125')
  expect(form.getByLabelText('备注')).toHaveValue('目录回来前已填写')
  expect(form.getByLabelText('发生时间')).toHaveValue('2020-10-25T10:30')
  expect(form.getByLabelText('单据类型')).toHaveValue(operation)
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'new-lot' } })
  if (operation === 'TRANSFER') fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'company-store' } })
  if (operation === 'ISSUE') {
    expect(within(form.getByLabelText('领用组（与塘二选一）')).getByRole('option', { name: '基地 / 新组' })).toBeVisible()
    expect(within(form.getByLabelText('领用塘')).getByRole('option', { name: '基地 / 新组 / 新塘' })).toBeVisible()
    fireEvent.change(form.getByLabelText('领用塘'), { target: { value: 'pond' } })
  }
  fireEvent.click(form.getByRole('button', { name: '记录仓库单据' }))
  await waitFor(() => expect(documents).toHaveLength(1))
  expect(documents[0]).toMatchObject({ document_type: operation, note: '目录回来前已填写', lines: [{ lot_id: 'new-lot', quantity_kg: '12.125' }] })
  expect(paths.filter(path => path.includes('/inventory/operation-options?')).every(path => path.includes('kind=products'))).toBe(true)
})

it('新批号采购保存结果未知后，原输入和命令完整保留以原操作重试', async () => {
  const { form, documents, release } = await createLotAndImmediatelyOpenDocument(true)
  fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'PURCHASE' } })
  await release()
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'new-lot' } })
  fireEvent.change(form.getByLabelText('接收仓库'), { target: { value: 'base-store' } })
  fireEvent.change(form.getByLabelText('公斤'), { target: { value: '7.125' } })
  fireEvent.change(form.getByLabelText('发生时间'), { target: { value: '2020-10-25T10:30' } })
  fireEvent.click(form.getByRole('button', { name: '记录仓库单据' }))
  const retry = await form.findByRole('button', { name: '用原操作重试' })
  expect(form.getByLabelText('批号')).toHaveValue('new-lot')
  expect(form.getByLabelText('公斤')).toHaveValue('7.125')
  expect(form.getByLabelText('公斤')).toBeDisabled()
  fireEvent.click(retry)
  await waitFor(() => expect(documents).toHaveLength(2))
  expect(documents[0].client_command_id).toEqual(expect.any(String))
  expect(documents[1]).toEqual(documents[0])
})

it('切换公司期间，旧公司迟到目录不会填入新公司的仓库单据', async () => {
  const { release } = await createLotAndImmediatelyOpenDocument()
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: otherCompany } })
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '记录仓库单据' })).not.toBeInTheDocument())
  await release()
  fireEvent.click(await screen.findByRole('button', { name: '记录仓库单据' }))
  const form = within(screen.getByRole('dialog', { name: '记录仓库单据' }))
  fireEvent.change(form.getByLabelText('单据类型'), { target: { value: 'PURCHASE' } })
  fireEvent.change(form.getByLabelText('批号'), { target: { value: 'other-lot' } })
  expect(form.getByLabelText('批号')).toHaveValue('other-lot')
  expect(form.queryByRole('option', { name: '饲料001' })).not.toBeInTheDocument()
  expect(screen.getByLabelText('当前公司')).toHaveValue(otherCompany)
})
