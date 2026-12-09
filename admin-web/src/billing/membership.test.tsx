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

function serve() {
  const read = vi.fn(async (path: string): Promise<unknown> => {
    if (path === '/billing/models' || path === '/billing/features') return { items: [], unregistered: [] }
    if (path.startsWith('/billing/usage/summary')) return { rows: [], unreported: [], truncated: false }
    if (path === '/billing/settings') return { items: SETTINGS }
    if (path === '/billing/categories') return { items: CATEGORIES }
    if (path === '/billing/promotions') return { items: PROMOTIONS }
    if (path === '/billing/watchlist?days=7') return { would_deny: [{ tenant_id: ORG, feature_code: 'KB_RECOGNITION', reason: 'NOT_ENTITLED', count: 4 }, { tenant_id: ORG, feature_code: 'KOI_SCORING', reason: 'NOT_ENTITLED', count: 2 }], projection: [] }
    if (path === '/billing/tenants') return { items: [{ tenant_id: ORG, status: 'NONE', organization_name: '示例锦鲤公司', unverified_count: 1, pending_orders: [] }] }
    if (path === `/billing/tenants/${ORG}/objects`) return { items: UNITS, unmatched: [] }
    throw new Error('unexpected ' + path)
  })
  const write = vi.fn(async (_path: string, _method: string, payload: Record<string, unknown>, _key: string): Promise<unknown> => ({ ...payload }))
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
  // 每周额度留空 → 自动算，额度会变，所以要选生效方式（默认只对新购和续费）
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
  expect(payload).toEqual({ display_name: '3 号池', category_code: 'KOI', area_value: '80', area_unit: 'SQM', reason: '现场量过', expected_version: 0 })
})
