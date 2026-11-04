import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import AlertBaselines from './AlertBaselines'
import { FarmClient, FarmRequestError } from './api/farm'

const metrics = [{ code: 41206, label: '溶氧', unit: 'mg/L' }]
const baseline = { baseline_id: 'baseline-a', version: 2, unit_id: 'pond-a', metric_code: 41206, value: '6', unit: 'mg/L', status: 'CONFIRMED', provenance: '已核对的合成依据', valid_from: '2026-10-22T00:00:00Z', valid_until: '2026-11-22T00:00:00Z' }
it('跨基地同号塘的基线列表与选择项显示基地、塘名，指标取同一目录', async () => {
  const client = new FarmClient(), units = [{ unit_id: 'pond-a', base_name: '甲基地', name: '34号塘' }, { unit_id: 'pond-b', base_name: '乙基地', name: '34号塘' }]
  vi.spyOn(client, 'request').mockResolvedValue({ items: [baseline, { ...baseline, baseline_id: 'baseline-b', unit_id: 'pond-b' }], metric_options: metrics, unit_options: units, permissions: {} })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm={false} />)
  expect(await screen.findByRole('heading', { name: '甲基地 · 34号塘 · 溶氧' })).toBeVisible(); expect(screen.getByRole('heading', { name: '乙基地 · 34号塘 · 溶氧' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '新增基线候选' })); expect(screen.getByRole('option', { name: '甲基地 · 34号塘' })).toBeInTheDocument(); expect(screen.getByRole('option', { name: '乙基地 · 34号塘' })).toBeInTheDocument(); fireEvent.change(screen.getByLabelText('基线塘口'), { target: { value: 'pond-b' } }); expect(screen.getByLabelText('基线塘口')).toHaveValue('pond-b')
})
it('缺少位置或指标元信息时明确待核对，不把内部编号当作名称', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockResolvedValue({ items: [{ ...baseline, unit_id: 'private-unit-id', metric_code: 999999 }], metric_options: [], unit_options: [], permissions: {} })
  const { container } = render(<AlertBaselines client={client} company="company-a" units={[]} canEdit={false} canConfirm={false} />)
  expect(await screen.findByRole('heading', { name: '基地待核对 · 塘口待核对 · 指标待核对' })).toBeVisible(); expect(container.textContent).not.toContain('private-unit-id'); expect(container.textContent).not.toContain('999999'); expect(container.textContent).not.toContain('baseline-a')
})

const units = [{ unit_id: 'pond-a', base_name: '甲基地', name: '34号塘' }]
async function fillCandidate() {
  fireEvent.click(await screen.findByRole('button', { name: '新增基线候选' }))
  fireEvent.change(screen.getByLabelText('基线塘口'), { target: { value: 'pond-a' } })
  fireEvent.change(screen.getByLabelText('基线指标'), { target: { value: '41206' } })
  fireEvent.change(screen.getByLabelText('人工基线值'), { target: { value: '6' } })
  fireEvent.change(screen.getByLabelText('确认依据'), { target: { value: '人工核对的现场记录' } })
  fireEvent.change(screen.getByLabelText('有效开始'), { target: { value: '2026-10-22T08:00' } })
  fireEvent.change(screen.getByLabelText('有效结束'), { target: { value: '2026-11-22T08:00' } })
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '建立固定基线' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '保存候选' })) })
}
it('候选保存后直接核对独立确认页，仍须明确确认且允许暂不确认', async () => {
  const client = new FarmClient(), candidate = { ...baseline, version: 1, status: 'CANDIDATE', provenance: '人工核对的现场记录' }
  let stored: typeof candidate[] = []
  const request = vi.spyOn(client, 'request').mockImplementation(async (_path, method, body) => {
    if (method === 'POST') { stored = [{ ...candidate, ...(body as Record<string, unknown>) }]; return stored[0] }
    return { items: stored, unit_options: units, metric_options: metrics, permissions: {} }
  })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm />)
  await fillCandidate()
  const dialog = await screen.findByRole('dialog', { name: '确认人工基线' })
  expect(within(dialog).getByText('甲基地 · 34号塘')).toBeVisible(); expect(within(dialog).getByText('溶氧')).toBeVisible(); expect(within(dialog).getByText('6 mg/L')).toBeVisible(); expect(within(dialog).getByText('人工核对的现场记录')).toBeVisible()
  expect(request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(1)
  expect(request.mock.calls.some(call => String(call[0]).endsWith('/confirm'))).toBe(false)
  fireEvent.click(within(dialog).getByRole('button', { name: '返回' }))
  expect(await screen.findByText('待确认')).toBeVisible(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('只有候选编辑权时保存后返回列表，不出现确认动作', async () => {
  const client = new FarmClient(), candidate = { ...baseline, version: 1, status: 'CANDIDATE' }
  let stored: typeof candidate[] = []
  const request = vi.spyOn(client, 'request').mockImplementation(async (_path, method, body) => { if (method === 'POST') { stored = [{ ...candidate, ...(body as Record<string, unknown>) }]; return stored[0] }; return { items: stored, unit_options: units, metric_options: metrics, permissions: {} } })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm={false} />)
  await fillCandidate(); expect(await screen.findByText('待确认')).toBeVisible(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '确认此基线' })).not.toBeInTheDocument(); expect(request.mock.calls.some(call => String(call[0]).endsWith('/confirm'))).toBe(false)
})
it('候选后的独立确认仍用候选CAS，结果未知锁定并复用原命令', async () => {
  const client = new FarmClient(), candidate = { ...baseline, version: 1, status: 'CANDIDATE' }, confirmations: unknown[] = []
  let stored: typeof candidate[] = []
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (String(path).endsWith('/confirm')) { confirmations.push(body); if (confirmations.length === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '确认断线'); stored = [{ ...stored[0], version: 2, status: 'CONFIRMED' }]; return stored[0] }
    if (method === 'POST') { stored = [{ ...candidate, ...(body as Record<string, unknown>) }]; return stored[0] }
    return { items: stored, unit_options: units, metric_options: metrics, permissions: {} }
  })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm />)
  await fillCandidate(); const dialog = await screen.findByRole('dialog', { name: '确认人工基线' })
  fireEvent.change(within(dialog).getByLabelText('变更原因'), { target: { value: '现场已核对基线' } }); fireEvent.click(within(dialog).getByRole('button', { name: '确认此基线' }))
  expect(await screen.findByText('结果未知，请用原操作重试。')).toBeVisible(); expect(within(dialog).getByLabelText('变更原因')).toBeDisabled(); expect(within(dialog).getByRole('button', { name: '返回' })).toBeDisabled()
  fireEvent.click(within(dialog).getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(confirmations).toHaveLength(2); expect(confirmations[0]).toEqual(confirmations[1]); expect(confirmations[0]).toMatchObject({ expected_version: 1, reason: '现场已核对基线' })
})
it.each([
  ['塘口', { unit_id: 'pond-other' }], ['指标', { metric_code: 41207 }], ['测点', { point_id: 'point-other' }],
  ['数值', { value: '6.000000000001' }], ['单位', { unit: '℃' }], ['依据', { provenance: '其他依据' }],
  ['有效开始', { valid_from: '2026-10-22T00:00:00.000001Z' }], ['有效结束', { valid_until: '2026-11-22T00:00:00.000001Z' }], ['状态', { status: 'CONFIRMED' }],
])('保存候选回执%s不匹配时不进入确认页，重试沿用原命令', async (_field, patch) => {
  const client = new FarmClient(), bodies: unknown[] = []
  let stored: typeof baseline[] = []
  vi.spyOn(client, 'request').mockImplementation(async (_path, method, body) => {
    if (method === 'POST') { bodies.push(body); const actual = { ...baseline, ...(body as Record<string, unknown>), version: 1, status: 'CANDIDATE' }; if (bodies.length === 1) return { ...actual, ...patch }; stored = [actual]; return actual }
    return { items: stored, unit_options: units, metric_options: metrics, permissions: {} }
  })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm />)
  await fillCandidate(); expect(await screen.findByText('基线保存回执未确认，请用原操作重试。')).toBeVisible(); expect(screen.getByRole('dialog', { name: '基线候选' })).toBeVisible(); expect(screen.queryByRole('dialog', { name: '确认人工基线' })).not.toBeInTheDocument(); expect(screen.getByLabelText('人工基线值')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); expect(await screen.findByRole('dialog', { name: '确认人工基线' })).toBeVisible(); expect(bodies).toHaveLength(2); expect(bodies[0]).toEqual(bodies[1])
})
it('已有基线新候选回执不能更换身份，确认回执也必须保持原塘与固定内容', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (method === 'PUT') return { ...baseline, ...(body as Record<string, unknown>), baseline_id: 'wrong-baseline', version: 3, status: 'CANDIDATE' }
    if (String(path).endsWith('/confirm')) return { ...baseline, unit_id: 'pond-other', version: 3, status: 'CONFIRMED' }
    return { items: [baseline], unit_options: units, metric_options: metrics, permissions: {} }
  })
  const view = render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm />)
  fireEvent.click(await screen.findByRole('button', { name: '建立新候选版本' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '更正基线依据' } }); fireEvent.click(screen.getByRole('button', { name: '保存候选' })); expect(await screen.findByText('基线保存回执未确认，请用原操作重试。')).toBeVisible(); expect(screen.getByRole('dialog', { name: '基线候选' })).toBeVisible(); view.unmount()
  vi.spyOn(client, 'request').mockResolvedValue({ items: [{ ...baseline, status: 'CANDIDATE' }], unit_options: units, metric_options: metrics, permissions: {} })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit={false} canConfirm />)
  fireEvent.click(await screen.findByRole('button', { name: '确认此基线' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '人工核对原候选' } })
  vi.mocked(client.request).mockResolvedValueOnce({ ...baseline, unit_id: 'pond-other', version: 3, status: 'CONFIRMED' })
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认此基线' })); expect(await screen.findByText('基线保存回执未确认，请用原操作重试。')).toBeVisible(); expect(screen.getByRole('dialog', { name: '确认人工基线' })).toBeVisible(); expect(within(screen.getByRole('dialog')).getByRole('button', { name: '返回' })).toBeDisabled()
})
