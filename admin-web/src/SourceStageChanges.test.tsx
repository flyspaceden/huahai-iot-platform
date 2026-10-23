import type { MockInstance } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { SourceStageChanges } from './SpeciesAlertStandards'
import { FarmClient, FarmRequestError } from './api/farm'
import type { SpeciesAlertStandard } from './speciesAlertTypes'

const standards: SpeciesAlertStandard[] = [{ standard_id: 'adult', species_id: 'fish', species_name: '合成鱼种', stage_name: '成鱼', version: 1, limits: [] }]
const source = { entry_id: 'source', species_id: 'fish', species_name: '合成鱼种', source_label: '来源甲', stage_name: null, actual_stage: { resolution: 'ACTUAL_TIME_REQUIRED' }, changes: [] }
const data = { unit_id: 'pond', version: 4, business_timezone: 'Asia/Shanghai', timezone_version: 2, sources: [source], permissions: { can_manage_species: true } }
let client: FarmClient, request: MockInstance<FarmClient['request']>
beforeEach(() => { client = new FarmClient(); request = vi.spyOn(client, 'request').mockResolvedValue(data) })
function mount(manage = true) { return render(<SourceStageChanges client={client} company="company" unitId="pond" standards={standards} canManage={manage} />) }
async function begin() { fireEvent.click(await screen.findByRole('button', { name: '记录阶段变化' })); fireEvent.change(screen.getByLabelText('变化后阶段'), { target: { value: 'adult' } }); fireEvent.change(screen.getByLabelText('时间精度'), { target: { value: 'DATE_ONLY' } }); fireEvent.change(screen.getByLabelText('实际日期'), { target: { value: '2026-10-09' } }); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '补记实际阶段' } }) }
it('仅日期提交明确时区版本，不暗填零点，不改变旧保存命令', async () => {
  request.mockImplementation(async (_path, method, input) => {
    const body = input as Record<string, unknown>
    if (method !== 'POST') return data
    const change = (body.changes as Array<Record<string, unknown>>)[0]
    return { ...data, version: 5, sources: [{ ...source, changes: [{ ...change, change_id: 'change', version: 1 }] }] }
  })
  mount(); await begin(); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' }))
  expect(await screen.findByText('实际阶段变化已保存。')).toBeVisible()
  const body = request.mock.calls.find(call => call[1] === 'POST')?.[2] as Record<string, unknown>
  expect(body).toMatchObject({ expected_version: 4, changes: [{ operation: 'CREATE', actual_date: '2026-10-09', expected_timezone_version: 2, precision: 'DATE_ONLY' }] })
  expect((body.changes as object[])[0]).not.toHaveProperty('effective_at')
})
it('未知结果锁住弹窗并复用同一命令，撤权立即清空', async () => {
  request.mockImplementation(async (_path, method) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); return data })
  mount(); await begin(); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试阶段变化' })
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.getByRole('dialog')).toBeVisible()
  expect(screen.getByLabelText('实际日期')).toBeDisabled()
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: '返回阶段列表' })).toBeDisabled()
  fireEvent.click(retry); await waitFor(() => expect(request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(2))
  expect(request.mock.calls.filter(call => call[1] === 'POST')[1][2]).toEqual(request.mock.calls.filter(call => call[1] === 'POST')[0][2])
  act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.queryByText('来源甲')).not.toBeInTheDocument()
})
it('查看用户没有阶段新增、更正或撤销入口', async () => {
  mount(false); expect(await screen.findByText('实际阶段时间待补记')).toBeVisible()
  expect(screen.queryByRole('button', { name: '记录阶段变化' })).not.toBeInTheDocument()
})

it('更正未编辑的准确时间保留原秒和毫秒', async () => {
  const original = '2026-10-09T09:30:45.123Z'
  const change = { change_id: 'previous', version: 1, entry_id: 'source', standard_id: 'adult', active: true, operation: 'CREATE', precision: 'INSTANT', effective_at: original, actual_date: null, reason: '初次记录', recorded_at: original }
  request.mockResolvedValue({ ...data, sources: [{ ...source, changes: [change] }] })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '更正阶段变化' }))
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '更正原因，时间未动' } })
  fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' }))
  await waitFor(() => expect(request.mock.calls.some(call => call[1] === 'POST')).toBe(true))
  expect(request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ changes: [{ operation: 'CORRECT', effective_at: original }] })
})
