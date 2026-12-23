import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import BillingPage from './BillingPage'
import { groupUsage, setBillingTransport, usageCsv, type ModelsData, type FeaturesData, type UsageRecord, type UsageRow, type UsageSummary } from './billing.api'

const usage = (over: Partial<UsageRow>): UsageRow => ({
  day: '2026-12-07', tenant_id: 'org-1', feature_code: 'KB_RECOGNITION', model_code: 'qwen3.8-flash', outcome: 'SUCCEEDED', payer: 'TENANT',
  calls: 1, input_tokens: 100, image_tokens: 0, output_tokens: 10, seconds: null, cost_yuan: '0.000000', unpriced_calls: 0, ...over,
})
const ROWS: UsageRow[] = [
  usage({ cost_yuan: '0.010000', calls: 7 }),
  usage({ day: '2026-12-06', cost_yuan: '0.009916', calls: 5 }),
  usage({ tenant_id: null, feature_code: 'AI_REPORT_INSURER', model_code: 'qwen4-max', payer: 'PLATFORM', cost_yuan: '0.500000' }),
]
const MODELS: ModelsData = {
  items: [
    { model_code: 'qwen3.8-flash', provider: 'bailian', meter_kind: 'TOKEN', display_name: 'qwen3.8-flash', price: { price_id: 'p1', effective_from: '2026-01-01T00:00:00+08:00', tiers: [{ up_to_input_tokens: null, input: '0.8', output: '2.7' }], unit_price: null } },
    { model_code: 'qwen4-max', provider: 'bailian', meter_kind: 'TOKEN', display_name: 'qwen4-max', price: null },
  ],
  unregistered: [{ model_code: 'koi-rank-20261205', calls: 2, last_seen: '2026-12-07T10:20:00+08:00' }],
}
const FEATURES: FeaturesData = {
  items: [
    { system: 'IOT', feature_code: 'KB_RECOGNITION', name: '知识库拍照 AI 识别', payer: 'TENANT', multiplier: '1' },
    { system: 'IOT', feature_code: 'AI_REPORT_INSURER', name: 'AI 分析报告（承保基地）', payer: 'PLATFORM', multiplier: '1' },
  ],
  unregistered: [],
}
const NAMES = new Map([['org-1', '某某水产']])

function serve(summary: Partial<UsageSummary> = {}, records: UsageRecord[] = []) {
  const read = vi.fn(async (path: string) => {
    if (path === '/billing/models') return MODELS
    if (path === '/billing/features') return FEATURES
    if (path.startsWith('/billing/usage/summary')) return { rows: ROWS, unreported: [], truncated: false, ...summary }
    if (path.startsWith('/billing/usage/records')) return { items: records, next_before: null }
    throw new Error('unexpected ' + path)
  })
  const write = vi.fn(async (_path: string, _method: string, payload: Record<string, unknown>, _key: string) => ({ ...payload }))
  setBillingTransport({ read: read as never, write: write as never })
  return { read, write }
}
afterEach(() => { setBillingTransport(null); vi.restoreAllMocks() })
const rowOf = (name: string) => screen.getByRole('cell', { name }).closest('tr') as HTMLElement

it('renders usage grouped by company with totals', async () => {
  serve()
  render(<BillingPage companyNames={NAMES} />)
  const row = within(await screen.findByRole('cell', { name: '某某水产' }).then(cell => cell.closest('tr') as HTMLElement))
  expect(row.getByText('0.0199')).toBeInTheDocument()
  expect(row.getAllByText('12')).toHaveLength(2)
  expect(screen.getByRole('cell', { name: '平台' })).toBeInTheDocument()
  expect(screen.getByRole('group', { name: '合计成本' })).toHaveTextContent('¥0.5199')
  expect(screen.getByRole('group', { name: '平台承担' })).toHaveTextContent('¥0.5000')
  expect(screen.getByRole('group', { name: '调用次数' })).toHaveTextContent('13')
})

it('switching group mode regroups rows', async () => {
  serve()
  render(<BillingPage companyNames={NAMES} />)
  await screen.findByRole('cell', { name: '某某水产' })
  fireEvent.click(screen.getByRole('radio', { name: '功能' }))
  expect(await screen.findByRole('cell', { name: '知识库拍照 AI 识别' })).toBeInTheDocument()
  expect(within(rowOf('知识库拍照 AI 识别')).getByText('0.0199')).toBeInTheDocument()
  expect(screen.getByRole('cell', { name: 'AI 分析报告（承保基地）' })).toBeInTheDocument()
  expect(screen.queryByRole('cell', { name: '某某水产' })).not.toBeInTheDocument()
})

it('shows unpriced and unreported warnings', async () => {
  serve({
    rows: [usage({ model_code: 'qwen4-max', cost_yuan: null, calls: 3, unpriced_calls: 3 })],
    unreported: [{ day: '2026-12-07', tenant_id: 'org-1', feature_code: 'KB_RECOGNITION', model_code: 'qwen3.8-flash', calls: 1 }],
  })
  render(<BillingPage companyNames={NAMES} />)
  expect(await screen.findByText('有 3 次调用的模型没有登记成本，没算进合计')).toBeInTheDocument()
  expect(screen.getByText('有 1 次调用已放行但没有回报用量')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '去“模型成本”' }))
  expect(screen.getByRole('tab', { name: '模型成本' })).toHaveAttribute('aria-selected', 'true')
})

const record = (over: Partial<UsageRecord>): UsageRecord => ({
  usage_id: 'u1', feature_code: 'KB_RECOGNITION', tenant_id: 'org-1', object_ids: ['unit-1'], model_code: 'qwen3.8-flash', outcome: 'SUCCEEDED',
  input_tokens: 100, image_tokens: null, output_tokens: 10, payer: 'TENANT', cost_yuan: '0.000107', price_id: 'p1', imported: false,
  occurred_at: '2026-12-07T09:00:00+08:00', created_at: '2026-12-07T09:00:01+08:00', ...over,
})

it('records tab marks only calls without a price as unpriced', async () => {
  serve({}, [
    record({ usage_id: 'u-failed', outcome: 'FAILED', input_tokens: null, output_tokens: null, cost_yuan: null }),
    record({ usage_id: 'u-imported', model_code: 'qwen4-max', cost_yuan: null, price_id: null, imported: true, created_at: '2026-12-07T08:00:01+08:00' }),
    record({ usage_id: 'u-unpriced', model_code: 'qwen4-max', cost_yuan: null, price_id: null, created_at: '2026-12-07T07:00:01+08:00' }),
  ])
  render(<BillingPage companyNames={NAMES} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看明细' }))
  const table = await screen.findByRole('table', { name: '调用明细' })
  const rows = within(table).getAllByRole('row').slice(1)
  expect(rows).toHaveLength(3)
  expect(within(rows[0]).queryByText('未登记成本')).not.toBeInTheDocument()
  expect(within(rows[0]).getByText('—')).toBeInTheDocument()
  expect(within(rows[1]).queryByText('未登记成本')).not.toBeInTheDocument()
  expect(within(rows[2]).getByText('未登记成本')).toBeInTheDocument()
})

it('saving a model price sends tiers and shows the effective-from notice', async () => {
  const { write } = serve()
  render(<BillingPage companyNames={NAMES} />)
  fireEvent.click(screen.getByRole('tab', { name: '模型成本' }))
  const row = within((await screen.findByRole('cell', { name: 'qwen4-max' })).closest('tr') as HTMLElement)
  expect(row.getByText('未登记成本')).toBeInTheDocument()
  fireEvent.click(row.getByRole('button', { name: '改qwen4-max的价格' }))
  const dialog = await screen.findByRole('dialog', { name: '改价格 · qwen4-max' })
  fireEvent.change(within(dialog).getByLabelText(/第 1 档输入价/), { target: { value: '2' } })
  fireEvent.change(within(dialog).getByLabelText(/第 1 档输出价/), { target: { value: '8' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await screen.findByText('新单价从现在起生效，之前的用量不变')).toBeInTheDocument()
  expect(write).toHaveBeenCalledTimes(1)
  const [path, method, payload, key] = write.mock.calls[0]
  expect(path).toBe('/billing/models/qwen4-max')
  expect(method).toBe('PUT')
  expect(payload.tiers).toEqual([{ up_to_input_tokens: null, input: '2', output: '8' }])
  expect(payload).toMatchObject({ provider: 'bailian', meter_kind: 'TOKEN', display_name: 'qwen4-max' })
  expect(payload).not.toHaveProperty('actor')
  expect(key).toEqual(expect.any(String))
})

it('lists unregistered models with a register action', async () => {
  const { write } = serve()
  render(<BillingPage companyNames={NAMES} />)
  fireEvent.click(screen.getByRole('tab', { name: '模型成本' }))
  const item = await screen.findByText(/koi-rank-20261205/)
  expect(item).toHaveTextContent('2 次')
  fireEvent.click(screen.getByRole('button', { name: '登记koi-rank-20261205' }))
  const dialog = await screen.findByRole('dialog', { name: '登记模型 · koi-rank-20261205' })
  fireEvent.change(within(dialog).getByLabelText(/服务商/), { target: { value: 'local' } })
  fireEvent.change(within(dialog).getByLabelText(/计量方式/), { target: { value: 'CALL' } })
  fireEvent.change(within(dialog).getByLabelText(/单价/), { target: { value: '0.05' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1))
  expect(write.mock.calls[0][0]).toBe('/billing/models/koi-rank-20261205')
  expect(write.mock.calls[0][2]).toMatchObject({ provider: 'local', meter_kind: 'CALL', unit_price: '0.05', display_name: 'koi-rank-20261205' })
  expect(write.mock.calls[0][2]).not.toHaveProperty('tiers')
})

it('export builds a csv with header and one line per row', async () => {
  const labels = { company: (id: string | null) => id == null ? '平台' : NAMES.get(id) ?? id, feature: (code: string) => code, model: (code: string) => code }
  const rows = groupUsage([...ROWS, usage({ tenant_id: 'org-2', cost_yuan: '0.000001' }), usage({ tenant_id: 'org-3', cost_yuan: null, calls: 4, unpriced_calls: 4 })], 'company', labels)
  const lines = usageCsv(rows, '公司').split('\r\n')
  expect(lines[0]).toBe('公司,调用次数,成功,未成功,输入 token,输出 token,成本（元）,未登记成本次数')
  expect(lines).toHaveLength(rows.length + 1)
  expect(lines).toContain('某某水产,12,12,0,200,20,0.019916,0')
  expect(lines).toContain('org-3,4,4,0,100,10,0.000000,4')

  serve()
  const created: Blob[] = []
  const createObjectURL = vi.fn((blob: Blob) => { created.push(blob); return 'blob:demo' })
  Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() })
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  render(<BillingPage companyNames={NAMES} />)
  await screen.findByRole('cell', { name: '某某水产' })
  fireEvent.click(screen.getByRole('button', { name: '导出' }))
  expect(created).toHaveLength(1)
  expect(click).toHaveBeenCalledTimes(1)
  const bytes = new Uint8Array(await new Promise<ArrayBuffer>(resolve => { const reader = new FileReader(); reader.onload = () => resolve(reader.result as ArrayBuffer); reader.readAsArrayBuffer(created[0]) }))
  expect([...bytes.slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf])
  expect(new TextDecoder().decode(bytes).split('\r\n')).toHaveLength(3)
})

it('shows the service message when billing is unavailable, and the truncated hint', async () => {
  const { read } = serve({ truncated: true })
  render(<BillingPage companyNames={NAMES} />)
  expect(await screen.findByText('数据太多，请缩小日期范围')).toBeInTheDocument()
  cleanup()
  read.mockImplementation(async () => { throw Object.assign(new Error('收费服务未配置 · trace_id=t1'), { reasonCode: 'BILLING_UNAVAILABLE', status: 503 }) })
  render(<BillingPage companyNames={NAMES} />)
  const alert = (await screen.findByText('用量读取失败')).closest('[role="alert"]')
  expect(alert).toHaveTextContent(/^用量读取失败收费服务未配置重新读取$/)
})

it('a seeded model without a price that also shows up in unregistered is listed once and 登记 opens the existing record', async () => {
  const { read, write } = serve()
  const realShape: ModelsData = { items: MODELS.items, unregistered: [{ model_code: 'qwen4-max', calls: 3, last_seen: '2026-12-07T10:20:00+08:00' }, ...MODELS.unregistered] }
  const fallback = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => path === '/billing/models' ? realShape : fallback(path))
  render(<BillingPage companyNames={NAMES} />)
  fireEvent.click(screen.getByRole('tab', { name: '模型成本' }))
  await screen.findByRole('cell', { name: 'qwen4-max' })
  const section = screen.getByRole('region', { name: '出现过但没登记的模型' })
  expect(within(section).queryByText(/qwen4-max/)).not.toBeInTheDocument()
  expect(within(section).queryByRole('button', { name: '登记qwen4-max' })).not.toBeInTheDocument()
  expect(within(section).getByText(/koi-rank-20261205/)).toBeInTheDocument()
  fireEvent.click(within(rowOf('qwen4-max')).getByRole('button', { name: '改qwen4-max的价格' }))
  const dialog = await screen.findByRole('dialog', { name: '改价格 · qwen4-max' })
  expect(within(dialog).getByLabelText(/服务商/)).toHaveValue('bailian')
  expect(write).not.toHaveBeenCalled()
})

it('公司多时分页：合计和导出算全部；搜索后只算筛出的，并写明算了几行', async () => {
  // org-01 … org-25，成本依次 0.01 … 0.25 元
  const many = Array.from({ length: 25 }, (_, n) => usage({ tenant_id: `org-${String(n + 1).padStart(2, '0')}`, cost_yuan: ((n + 1) / 100).toFixed(6) }))
  serve({ rows: many })
  const created: Blob[] = []
  Object.assign(URL, { createObjectURL: (blob: Blob) => { created.push(blob); return 'blob:demo' }, revokeObjectURL: vi.fn() })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const lines = async (blob: Blob) => (await new Promise<string>(resolve => { const reader = new FileReader(); reader.onload = () => resolve(reader.result as string); reader.readAsText(blob) })).split('\r\n')
  render(<BillingPage companyNames={NAMES} />)
  const table = await screen.findByRole('table', { name: '按公司汇总' })
  const rows = () => within(table).getAllByRole('row').slice(1)
  expect(rows()).toHaveLength(20)
  expect(within(rows()[0]).getByText('org-25')).toBeInTheDocument()
  expect(screen.getByRole('group', { name: '合计成本' })).toHaveTextContent('¥3.2500')
  expect(screen.getByText(/按公司汇总的全部 25 行/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一页' }))
  expect(rows()).toHaveLength(5)
  expect(screen.getByRole('group', { name: '合计成本' })).toHaveTextContent('¥3.2500')
  fireEvent.click(screen.getByRole('button', { name: '导出' }))
  expect(await lines(created[0])).toHaveLength(26)

  fireEvent.change(screen.getByRole('searchbox', { name: '搜索公司' }), { target: { value: 'org-2' } })
  expect(rows()).toHaveLength(6)
  expect(screen.getByRole('group', { name: '合计成本' })).toHaveTextContent('¥1.3500')
  expect(screen.getByText(/只算筛出的 6 \/ 25 行/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '导出' }))
  expect(await lines(created[1])).toHaveLength(7)
})

it('调用明细一页一页翻：下一页从这一页最后一条接着取，最后一页不能再翻', async () => {
  const all = Array.from({ length: 21 }, (_, n) => record({ usage_id: `u${n}`, created_at: `2026-12-07T09:00:${String(59 - n).padStart(2, '0')}+08:00` }))
  const { read } = serve()
  const fallback = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => {
    if (!path.startsWith('/billing/usage/records')) return fallback(path)
    const params = new URLSearchParams(path.split('?')[1]), before = params.get('before')
    return { items: all.filter(item => !before || item.created_at < before).slice(0, Number(params.get('limit'))), next_before: null }
  })
  render(<BillingPage companyNames={NAMES} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看明细' }))
  const table = await screen.findByRole('table', { name: '调用明细' })
  expect(within(table).getAllByRole('row')).toHaveLength(21)
  const pager = screen.getByRole('navigation', { name: '调用明细翻页' })
  fireEvent.click(within(pager).getByRole('button', { name: '下一页' }))
  await waitFor(() => expect(within(screen.getByRole('table', { name: '调用明细' })).getAllByRole('row')).toHaveLength(2))
  expect(within(screen.getByRole('navigation', { name: '调用明细翻页' })).getByRole('button', { name: '下一页' })).toBeDisabled()
})
