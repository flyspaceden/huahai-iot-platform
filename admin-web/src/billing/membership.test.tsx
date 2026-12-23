import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import BillingPage from './BillingPage'
import { setBillingTransport } from './billing.api'
import { fenText, unitsOf, yuanToFen, type Category, type CompanyUnit, type Promotion } from './membership.api'

const CATEGORIES: Category[] = [
  { category_code: 'KOI', name: '养锦鲤', unit_size: '100', unit_measure: 'SQM', monthly_price_fen: 49000, multiplier: '10', weekly_points_per_unit: '2261.5385', enabled: true, version: 1 },
  { category_code: 'VEGETABLE', name: '种菜', unit_size: '1', unit_measure: 'MU', monthly_price_fen: 600, multiplier: '1', weekly_points_per_unit: '27.6923', enabled: true, version: 3 },
]
const PROMOTIONS: Promotion[] = [
  { promotion_code: 'FIRST_ORDER', name: '首单优惠', discount_ratio: '0.9', threshold_units: null, starts_at: null, ends_at: null, enabled: false, version: 1 },
]
const SETTINGS = [
  ['ENFORCEMENT_MODE', 'OBSERVE'], ['COST_CAP_RATIO', 0.2], ['ANNUAL_PAID_MONTHS', 10], ['WARN_RATIO', 0.8], ['ORDER_HOLD_DAYS', 7],
  ['TRIAL', { enabled: false, days: 30, quota_ratio: 1 }], ['ADDON', { tiers: [0.5, 1], markup: 1.5 }], ['FIRST_EXHAUST_BONUS', { enabled: true, ratio: 0.5 }],
].map(([key, value]) => ({ key, value }))
const UNITS: CompanyUnit[] = [
  { unit_id: 'u1', name: '1 号池', unit_type: 'POND', area_value: null, area_unit: null, status: 'ACTIVE', business_type: 'KOI', suggested_category: 'KOI',
    billing: { object_id: 'u1', display_name: '1 号池', category_code: 'KOI', area_value: '150', area_unit: 'SQM', units: 2, status: 'VERIFIED', version: 2, verified_at: '2026-12-10T10:00:00+08:00' } },
  { unit_id: 'u3', name: '3 号池', unit_type: 'POND', area_value: null, area_unit: null, status: 'ACTIVE', business_type: 'KOI', suggested_category: 'KOI', billing: null },
]
const ORG = '6b0d1f0e-0000-4000-8000-000000000001'
const ORG2 = '6b0d1f0e-0000-4000-8000-000000000002'
const ORDER_ID = '0c1d2e3f-0000-4000-8000-0000000000aa'
const PENDING = {
  order_id: ORDER_ID, order_no: 'AI202612080001', tenant_id: ORG, kind: 'OPEN', cycle: 'YEAR', status: 'PENDING', list_fen: 305000, discount_fen: 30500,
  promotion_name: '首单优惠', payable_fen: 274500, paid_fen: null, refunded_fen: 0, covers_from: null, covers_until: null, hold_until: '2026-12-15T00:00:00+08:00', addon_ratio: null,
  created_by_kind: 'COMPANY', created_at: '2026-12-08T10:00:00+08:00', confirmed_at: null,
  items: [{ object_id: 'u1', display_name: '1 号池', category_code: 'KOI', area_value: '150', area_unit: 'SQM', units: 2, unit_price_fen: 49000, subtotal_fen: 98000 }],
}
const PARTIAL = { ...PENDING, order_id: '0c1d2e3f-0000-4000-8000-0000000000bb', order_no: 'AI202611010002', status: 'PARTIALLY_REFUNDED', paid_fen: 274500, refunded_fen: 200000 }
const TENANTS = [
  { tenant_id: ORG, status: 'NONE', expires_at: null, days_left: null, entitled_objects: 0, verified_objects: 1, percent: null, pending_orders: [PENDING], unverified_hint: false, organization_name: '示例锦鲤公司', business_type: 'KOI', unverified_count: 1 },
  { tenant_id: ORG2, status: 'EXPIRING', expires_at: '2026-12-13T00:00:00+08:00', days_left: 5, entitled_objects: 2, verified_objects: 2, percent: 86, pending_orders: [], unverified_hint: false, organization_name: '示例水产二场', business_type: 'AQUACULTURE', unverified_count: 0 },
]

function serve() {
  const read = vi.fn(async (path: string): Promise<unknown> => {
    if (path === '/billing/models' || path === '/billing/features') return { items: [], unregistered: [] }
    if (path.startsWith('/billing/usage/summary')) return { rows: [], unreported: [], truncated: false }
    if (path === '/billing/settings') return { items: SETTINGS }
    if (path === '/billing/categories') return { items: CATEGORIES }
    if (path === '/billing/promotions') return { items: PROMOTIONS }
    if (path === '/billing/watchlist?days=7') return { would_deny: [{ tenant_id: ORG, feature_code: 'KB_RECOGNITION', reason: 'NOT_ENTITLED', count: 4 }, { tenant_id: ORG, feature_code: 'KOI_SCORING', reason: 'NOT_ENTITLED', count: 2 }], projection: [{ tenant_id: ORG2, percent: 132 }] }
    if (path === '/billing/tenants') return { items: TENANTS }
    if (path === `/billing/tenants/${ORG}`) return { ...TENANTS[0], entitlements: [], orders: [PENDING, PARTIAL], grants: [] }
    if (path === `/billing/tenants/${ORG}/objects`) return { items: UNITS, unmatched: [] }
    throw new Error('unexpected ' + path)
  })
  const write = vi.fn(async (path: string, _method: string, payload: Record<string, unknown>, _key: string): Promise<unknown> => {
    if (path.endsWith('/quote')) return { list_fen: 98000, discount_fen: 0, promotion: null, payable_fen: 98000, covers_from: '2026-12-08T10:00:00+08:00', covers_until: '2027-12-09T00:00:00+08:00', items: PENDING.items }
    if (path.endsWith('/orders')) return { ...PENDING, status: 'ACTIVE', paid_fen: 98000 }
    if (path === '/billing/grants') return { affected: 1, batch_id: 'b1' }
    return { ...payload }
  })
  setBillingTransport({ read: read as never, write: write as never })
  return { read, write }
}
afterEach(() => { setBillingTransport(null); vi.restoreAllMocks() })

async function openTab(name: string) {
  render(<BillingPage companyNames={new Map([[ORG, '示例锦鲤公司']])} />)
  fireEvent.click(screen.getByRole('tab', { name }))
}

it('money helpers: 元 ↔ 分 and units', () => {
  expect(fenText(123450)).toBe('1,234.50 元')
  expect(yuanToFen('12.5')).toBe(1250)
  expect(yuanToFen('12.345')).toBeNull()
  expect(unitsOf(5.2, 'MU', 1, 'MU')).toBe(6)
  expect(unitsOf(150, 'SQM', 100, 'SQM')).toBe(2)
  expect(unitsOf(0.1, 'HA', 1, 'MU')).toBe(2)
})

it('changing a category monthly price to 12.5 元 sends 1250 分 with the version', async () => {
  const { write } = serve()
  await openTab('价格与参数')
  const row = (await screen.findByRole('cell', { name: '种菜' })).closest('tr') as HTMLElement
  expect(within(row).getByText('6.00 元')).toBeInTheDocument()
  fireEvent.click(within(row).getByRole('button', { name: '改种菜' }))
  const dialog = await screen.findByRole('dialog', { name: '改计费类别 · 种菜' })
  fireEvent.change(within(dialog).getByLabelText(/月价/), { target: { value: '12.5' } })
  // 每周额度预填现值；清空 → 收费服务自动算，额度会变，所以要选生效方式（默认只对新购和续费）
  expect(within(dialog).getByLabelText(/每周额度/)).toHaveValue('27.6923')
  fireEvent.change(within(dialog).getByLabelText(/每周额度/), { target: { value: '' } })
  expect(within(dialog).getByRole('radio', { name: '只对新购和续费生效' })).toHaveAttribute('aria-checked', 'true')
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  const [path, method, payload] = write.mock.calls[0]
  expect(path).toBe('/billing/categories/VEGETABLE')
  expect(method).toBe('PUT')
  expect(payload).toMatchObject({ monthly_price_fen: 1250, expected_version: 3, apply_now: false, unit_measure: 'MU', enabled: true })
  expect(payload).not.toHaveProperty('weekly_points_per_unit')
  expect(payload).not.toHaveProperty('actor')
})

it('switching the mode needs a reason; to 真拦截 it lists last 7 days first', async () => {
  const { write, read } = serve()
  await openTab('价格与参数')
  fireEvent.click(await screen.findByRole('radio', { name: '真拦截' }))
  const dialog = await screen.findByRole('dialog', { name: /真拦截/ })
  expect(read).toHaveBeenCalledWith('/billing/watchlist?days=7')
  expect(await within(dialog).findByText('示例锦鲤公司')).toBeInTheDocument()
  expect(within(dialog).getByText('6 次')).toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '确认切换' }))
  expect(await within(dialog).findByText('请填写原因')).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '观察两周无误' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认切换' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  expect(write.mock.calls[0].slice(0, 3)).toEqual(['/billing/settings/ENFORCEMENT_MODE', 'PUT', { value: 'ENFORCE', reason: '观察两周无误' }])
})

it('verifying an object sends category, area, unit and reason; 409 shows the refresh message', async () => {
  const { write } = serve()
  await openTab('面积核定')
  fireEvent.change(await screen.findByLabelText('公司'), { target: { value: ORG } })
  const row = (await screen.findByRole('cell', { name: '3 号池' })).closest('tr') as HTMLElement
  expect(within(row).getByText('未核定')).toBeInTheDocument()
  fireEvent.change(within(row).getByLabelText('3 号池的核定面积'), { target: { value: '80' } })
  expect(within(row).getByText('1')).toBeInTheDocument()
  fireEvent.click(within(row).getByRole('button', { name: '保存3 号池' }))
  const dialog = await screen.findByRole('dialog', { name: '保存核定 · 3 号池' })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await within(dialog).findByText('请填写原因')).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '现场量过' } })
  write.mockRejectedValueOnce(Object.assign(new Error('当前状态不允许这样操作，请刷新后再试'), { reasonCode: 'BILLING_CONFLICT', status: 409 }))
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await within(dialog).findByText(/内容已被别人改过，请刷新/)).toBeInTheDocument()
  const [path, method, payload] = write.mock.calls[0]
  expect(path).toBe(`/billing/tenants/${ORG}/objects/u3`)
  expect(method).toBe('PUT')
  expect(payload).toEqual({ category_code: 'KOI', area_value: '80', area_unit: 'SQM', reason: '现场量过', expected_version: 0 })
})

it('an enabled category cannot be saved with 0 weekly points (entered, or auto from a 0 元 price)', async () => {
  const { write } = serve()
  await openTab('价格与参数')
  const row = (await screen.findByRole('cell', { name: '种菜' })).closest('tr') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: '改种菜' }))
  const dialog = await screen.findByRole('dialog', { name: '改计费类别 · 种菜' })
  fireEvent.change(within(dialog).getByLabelText(/每周额度/), { target: { value: '0' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await within(dialog).findByText('每周额度不能为 0')).toBeInTheDocument()
  fireEvent.change(within(dialog).getByLabelText(/每周额度/), { target: { value: '' } })
  fireEvent.change(within(dialog).getByLabelText(/月价/), { target: { value: '0' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await within(dialog).findByText('每周额度不能为 0')).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
})

it('editing only the name of a category with a manual weekly value keeps that value and touches no member', async () => {
  const { read, write } = serve()
  const fallback = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => path === '/billing/categories'
    ? { items: [{ ...CATEGORIES[1], weekly_points_per_unit: '50.0000' }] } : fallback(path))
  await openTab('价格与参数')
  const row = (await screen.findByRole('cell', { name: '种菜' })).closest('tr') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: '改种菜' }))
  const dialog = await screen.findByRole('dialog', { name: '改计费类别 · 种菜' })
  fireEvent.change(within(dialog).getByLabelText(/类别名称/), { target: { value: '蔬菜' } })
  expect(within(dialog).queryByRole('radio', { name: '立即对所有会员生效' })).not.toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  const payload = write.mock.calls[0][2]
  expect(payload).toMatchObject({ name: '蔬菜', weekly_points_per_unit: '50', monthly_price_fen: 600 })
  expect(payload).not.toHaveProperty('apply_now')
})

it('saving one object keeps unsaved edits in other rows', async () => {
  const { read, write } = serve()
  await openTab('面积核定')
  fireEvent.change(await screen.findByLabelText('公司'), { target: { value: ORG } })
  await screen.findByRole('cell', { name: '3 号池' })
  fireEvent.change(screen.getByLabelText('1 号池的核定面积'), { target: { value: '200' } })
  fireEvent.change(screen.getByLabelText('3 号池的核定面积'), { target: { value: '80' } })
  fireEvent.click(screen.getByRole('button', { name: '保存3 号池' }))
  const dialog = await screen.findByRole('dialog', { name: '保存核定 · 3 号池' })
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '现场量过' } })
  const reads = read.mock.calls.filter(([path]) => path === `/billing/tenants/${ORG}/objects`).length
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(read.mock.calls.filter(([path]) => path === `/billing/tenants/${ORG}/objects`).length).toBe(reads + 1))
  expect(write).toHaveBeenCalledTimes(1)
  await waitFor(() => expect(screen.getByLabelText('3 号池的核定面积')).toHaveValue(''))
  expect(screen.getByLabelText('1 号池的核定面积')).toHaveValue('200')
})

it('公司会员: tip bar, no 点 column; confirming with a changed amount needs a reason', async () => {
  const { write } = serve()
  await openTab('公司会员')
  expect(await screen.findByText(/1 张申请待确认到账/)).toBeInTheDocument()
  expect(screen.getByText(/1 家公司 7 天内到期/)).toBeInTheDocument()
  expect(screen.getByText(/1 家有还没核定的塘或地块/)).toBeInTheDocument()
  for (const header of screen.getAllByRole('columnheader')) expect(header.textContent).not.toMatch(/点/)
  expect(screen.getByText('86%')).toBeInTheDocument()
  expect(screen.getByText('还有 5 天到期')).toBeInTheDocument()
  const row = screen.getByRole('cell', { name: '示例锦鲤公司' }).closest('tr') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: '确认到账' }))
  const dialog = await screen.findByRole('dialog', { name: /确认到账/ })
  const paid = within(dialog).getByLabelText(/实收/) as HTMLInputElement
  expect(paid.value).toBe('2745')
  fireEvent.change(paid, { target: { value: '2700' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认到账' }))
  expect(await within(dialog).findByText(/实收和应付不同，请填写原因/)).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '对方少转 45 元，已同意' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认到账' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  expect(write.mock.calls[0].slice(0, 3)).toEqual([`/billing/orders/${ORDER_ID}/confirm`, 'POST', { paid_fen: 270000, reason: '对方少转 45 元，已同意' }])
})

it('批量重置本周用量 shows how many companies and sends ALL_ACTIVE RESET with the campaign', async () => {
  const { write } = serve()
  await openTab('公司会员')
  fireEvent.click(await screen.findByRole('button', { name: '批量重置本周用量' }))
  const dialog = await screen.findByRole('dialog', { name: /批量重置本周用量/ })
  expect(within(dialog).getByText(/会影响 1 家公司/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '确认' }))
  expect(await within(dialog).findByText(/请填写活动名称/)).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/活动名称/), { target: { value: '元旦回馈' } })
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '系统故障补偿' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  const [path, method, payload] = write.mock.calls[0]
  expect([path, method]).toEqual(['/billing/grants', 'POST'])
  expect(payload).toEqual({ scope: 'ALL_ACTIVE', kind: 'RESET', campaign: '元旦回馈', reason: '系统故障补偿' })
})

it('代办开通: quote first, then create the order with confirm=true', async () => {
  const { write, read } = serve()
  await openTab('公司会员')
  const row = (await screen.findByRole('cell', { name: '示例锦鲤公司' })).closest('tr') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: '详情' }))
  const drawer = await screen.findByRole('dialog', { name: /示例锦鲤公司/ })
  await waitFor(() => expect(read).toHaveBeenCalledWith(`/billing/tenants/${ORG}/objects`))
  fireEvent.click(await within(drawer).findByRole('button', { name: '代办开通' }))
  const dialog = await screen.findByRole('dialog', { name: /代办开通/ })
  fireEvent.click(within(dialog).getByRole('radio', { name: '年付' }))
  fireEvent.click(within(dialog).getByRole('button', { name: '报价' }))
  expect((await within(dialog).findAllByText('980.00 元')).length).toBeGreaterThan(0)
  expect(write.mock.calls[0].slice(0, 3)).toEqual([`/billing/tenants/${ORG}/quote`, 'POST', { kind: 'OPEN', cycle: 'YEAR', object_ids: ['u1'] }])
  fireEvent.click(within(dialog).getByRole('button', { name: '建单并确认到账' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(2))
  expect(write.mock.calls[1].slice(0, 3)).toEqual([`/billing/tenants/${ORG}/orders`, 'POST', { kind: 'OPEN', cycle: 'YEAR', object_ids: ['u1'], confirm: true }])
})

it('观察清单 lists would-be-denied calls and the projection', async () => {
  serve()
  await openTab('观察清单')
  const deny = await screen.findByRole('table', { name: /会被拦/ })
  const first = within(deny).getAllByRole('row')[1]
  expect(within(first).getByText('示例锦鲤公司')).toBeInTheDocument()
  expect(within(first).getByText('知识库拍照 AI 识别')).toBeInTheDocument()
  expect(within(first).getByText('没开通')).toBeInTheDocument()
  expect(within(first).getByText('4')).toBeInTheDocument()
  const projection = screen.getByRole('table', { name: /上周会用掉/ })
  expect(within(projection).getByText('132%')).toBeInTheDocument()
})

it('记退款 on a partly refunded order: capped at what is left, sends amount, reason and ends_at', async () => {
  const { write } = serve()
  await openTab('公司会员')
  const row = (await screen.findByRole('cell', { name: '示例锦鲤公司' })).closest('tr') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: '详情' }))
  const drawer = await screen.findByRole('dialog', { name: /示例锦鲤公司/ })
  fireEvent.click(await within(drawer).findByRole('button', { name: '记退款AI202611010002' }))
  const dialog = await screen.findByRole('dialog', { name: /记退款/ })
  expect(within(dialog).getByText('已付 2,745.00 元 · 已退 2,000.00 元 · 最多可退 745.00 元')).toBeInTheDocument()
  fireEvent.change(within(dialog).getByLabelText(/退款金额/), { target: { value: '800' } })
  fireEvent.change(within(dialog).getByLabelText(/原因/), { target: { value: '少养了一个月' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '记退款' }))
  expect(await within(dialog).findByText(/退款不能超过最多可退的 745.00 元/)).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByLabelText(/退款金额/), { target: { value: '500' } })
  fireEvent.change(within(dialog).getByLabelText(/提前结束日期/), { target: { value: '2026-12-20' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '记退款' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  expect(write.mock.calls[0].slice(0, 3)).toEqual([`/billing/orders/${PARTIAL.order_id}/refund`, 'POST',
    { amount_fen: 50000, reason: '少养了一个月', ends_at: '2026-12-21T00:00:00+08:00' }])
})

it('记退款：塘很多时在弹窗里跳到第几页，只是翻页，不会把退款交出去', async () => {
  const { read, write } = serve(), answer = read.getMockImplementation()!
  const items = Array.from({ length: 80 }, (_, index) => ({ ...PENDING.items[0], object_id: `m${index}`, display_name: `${index + 1} 号塘` }))
  read.mockImplementation(async path => path === `/billing/tenants/${ORG}` ? { ...TENANTS[0], entitlements: [], orders: [{ ...PARTIAL, items }], grants: [] } : answer(path))
  await openTab('公司会员')
  fireEvent.click(within((await screen.findByRole('cell', { name: '示例锦鲤公司' })).closest('tr') as HTMLElement).getByRole('button', { name: '详情' }))
  const drawer = await screen.findByRole('dialog', { name: /示例锦鲤公司/ })
  fireEvent.click(await within(drawer).findByRole('button', { name: '记退款AI202611010002' }))
  const dialog = await screen.findByRole('dialog', { name: /记退款/ })
  fireEvent.change(within(dialog).getByLabelText(/退款金额/), { target: { value: '100' } })
  fireEvent.change(within(dialog).getByLabelText(/^原因/), { target: { value: '客户要求' } })
  fireEvent.change(within(dialog).getByLabelText(/跳到第几页/), { target: { value: '8' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '跳转' }))
  expect(await within(dialog).findByText('80 号塘')).toBeInTheDocument()
  expect(write).not.toHaveBeenCalled()
})

it('面积核定：没核定的在前；草稿翻页、筛选都不丢，能翻回没保存的那一处；换公司先问', async () => {
  const { read } = serve()
  const fallback = read.getMockImplementation()!
  const units = Array.from({ length: 30 }, (_, n) => ({ ...UNITS[n === 0 ? 0 : 1], unit_id: `p${n + 1}`, name: `${n + 1} 号塘` }))
  read.mockImplementation(async (path: string) => path === `/billing/tenants/${ORG}/objects` ? { items: units, unmatched: [] } : fallback(path))
  await openTab('面积核定')
  fireEvent.change(await screen.findByLabelText('公司'), { target: { value: ORG } })
  const table = await screen.findByRole('table', { name: '示例锦鲤公司的塘和地块' })
  expect(within(table).getAllByRole('row')).toHaveLength(21)
  expect(screen.queryByLabelText('1 号塘的核定面积')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('2 号塘的核定面积'), { target: { value: '80' } })
  expect(screen.queryByText(/处没保存/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(screen.getByLabelText('1 号塘的核定面积')).toHaveValue('150')
  expect(screen.getByText('别的页还有 1 处没保存')).toBeInTheDocument()
  // 被筛掉时也翻得回去：先清空筛选，再翻到那一页
  fireEvent.click(screen.getByRole('radio', { name: /已核定/ }))
  expect(within(table).getAllByRole('row')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button', { name: '翻过去' }))
  await waitFor(() => expect(screen.getByLabelText('2 号塘的核定面积')).toHaveFocus())
  expect(screen.getByLabelText('2 号塘的核定面积')).toHaveValue('80')
  const ask = vi.spyOn(window, 'confirm').mockReturnValue(false)
  fireEvent.change(screen.getByLabelText('公司'), { target: { value: ORG2 } })
  expect(ask).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('2 号塘的核定面积')).toHaveValue('80')
})

it('公司会员：批量操作写明是全部有效会员公司、列出是哪几家；筛选时不能点', async () => {
  const { read } = serve()
  const fallback = read.getMockImplementation()!
  const more = Array.from({ length: 24 }, (_, n) => ({ ...TENANTS[1], tenant_id: `t${n + 1}`, organization_name: `会员 ${n + 1} 场`, status: n === 23 ? 'EXPIRED' : 'ACTIVE', days_left: 90, expires_at: '2027-03-13T00:00:00+08:00' }))
  read.mockImplementation(async (path: string) => path === '/billing/tenants' ? { items: [...more, ...TENANTS] } : fallback(path))
  await openTab('公司会员')
  await screen.findByRole('cell', { name: '示例锦鲤公司' })
  // 待确认到账 → 快到期 → 已到期 → 其余按名称
  expect(screen.getAllByRole('row').slice(1, 5).map(row => within(row).getAllByRole('cell')[0].textContent)).toEqual(['示例锦鲤公司', '示例水产二场', '会员 24 场', '会员 1 场'])
  expect(screen.getAllByRole('row')).toHaveLength(21)
  expect(screen.getByText(/对全部 24 家有效会员公司（含其他页）/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '批量顺延天数' }))
  const dialog = await screen.findByRole('dialog', { name: '批量顺延天数' })
  expect(within(dialog).getByText(/会影响 24 家公司/)).toBeInTheDocument()
  expect(within(dialog).getByRole('group', { name: '会影响的公司' })).toHaveTextContent('会员 23 场')
  expect(within(dialog).getByRole('group', { name: '会影响的公司' })).not.toHaveTextContent('会员 24 场')
  fireEvent.click(within(dialog).getByRole('button', { name: '取消' }))
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索公司' }), { target: { value: '二场' } })
  expect(screen.getAllByRole('row')).toHaveLength(2)
  expect(screen.getByRole('button', { name: '批量顺延天数' })).toBeDisabled()
})
