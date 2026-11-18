import type { MockInstance } from 'vitest'
import { Profiler } from 'react'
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
it('未来实际时间的校验错误在当前弹窗内可读，不藏到遮罩背后', async () => {
  mount(); await begin()
  fireEvent.change(screen.getByLabelText('时间精度'), { target: { value: 'INSTANT' } })
  fireEvent.change(screen.getByLabelText('实际时间'), { target: { value: '2099-01-01T12:00' } })
  fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' }))
  expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('请填写已经发生的实际时间。')
  expect(screen.getAllByRole('alert')).toHaveLength(1)
  expect(request.mock.calls.some(call => call[1] === 'POST')).toBe(false)
})
it('阶段保存的服务端拒绝也显示在弹窗内，并保留当前输入', async () => {
  request.mockImplementation(async (_path, method) => {
    if (method === 'POST') throw new FarmRequestError('VALIDATION_FAILED', '阶段日期与来源不符', 422)
    return data
  })
  mount(); await begin(); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' }))
  expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('阶段日期与来源不符')
  expect(screen.getAllByRole('alert')).toHaveLength(1)
  expect(screen.getByLabelText('变更原因')).toHaveValue('补记实际阶段')
  expect(screen.getByLabelText('实际日期')).toBeEnabled()
})
it('数据首次提交后立即打开的阶段表单不被迟到重置关闭', async () => {
  let opened = false
  render(<Profiler id="source-stage-first-commit" onRender={() => {
    if (opened) return
    const button = screen.queryByRole('button', { name: '记录阶段变化' })
    if (button) { opened = true; button.click() }
  }}><SourceStageChanges client={client} company="company" unitId="pond" standards={standards} canManage /></Profiler>)
  await waitFor(() => expect(opened).toBe(true))
  await act(async () => {})
  expect(screen.getByLabelText('变化后阶段')).toBeEnabled()
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '首次打开的输入' } })
  await act(async () => {})
  expect(screen.getByLabelText('变更原因')).toHaveValue('首次打开的输入')
})
it.each([
  { active: false, intent: { active_intent: null }, expected: '未调整来源状态' },
  { active: true, intent: { active_intent: 'ACTIVATE' }, expected: '本塘仍有此来源' },
  { active: false, intent: { active_intent: 'DEACTIVATE' }, expected: '本塘已无此来源' },
  { active: false, intent: {}, expected: '本塘已无此来源' },
  { active: true, intent: {}, expected: '本塘仍有此来源' },
])('阶段历史按实际意图显示来源状态，legacy保原语义：$expected/$active', async ({ active, intent, expected }) => {
  const change = { change_id: 'history', version: 1, entry_id: 'source', standard_id: 'adult', active, ...intent, operation: 'CREATE', precision: 'DATE_ONLY', actual_date: '2026-10-09', effective_at: null, reason: '原阶段记录', recorded_at: '2026-10-10T00:00:00Z' }, original = JSON.stringify(change)
  request.mockResolvedValue({ ...data, sources: [{ ...source, active: true, changes: [change] }] }); mount(); fireEvent.click(await screen.findByText('阶段记录（1）'))
  const history = screen.getByText('阶段记录（1）').closest('details')!; expect(within(history).getByText(expected, { exact: false })).toBeVisible(); if (intent.active_intent === null) expect(within(history).queryByText('本塘已无此来源', { exact: false })).not.toBeInTheDocument(); expect(JSON.stringify(change)).toBe(original); expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})
const stageReply = (body: Record<string, unknown>, active: boolean) => { const change = (body.changes as Array<Record<string, unknown>>)[0]; return { ...data, version: Number(body.expected_version) + 1, sources: [{ ...source, active, changes: [{ ...change, active: change.active_intent === null ? active : change.active, active_intent: undefined, change_id: change.change_id || 'change', version: Number(change.expected_change_version || 0) + 1 }] }] } }
it('新建阶段沿当前已停来源显示开关，未操作时明确KEEP', async () => {
  request.mockImplementation(async (_path, method, input) => method === 'POST' ? stageReply(input as Record<string, unknown>, false) : { ...data, sources: [{ ...source, active: false }] })
  mount(); await begin(); expect(screen.getByLabelText('仍在塘')).not.toBeChecked(); expect(screen.getByLabelText('仍在塘')).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); await screen.findByText('实际阶段变化已保存。')
  expect(request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ changes: [{ active: false, active_intent: null, precision: 'DATE_ONLY', actual_date: '2026-10-09' }] })
})
it.each([true, false])('实际阶段开关保留启停能力，其他编辑保本次意图，新编辑清空：%s', async active => {
  request.mockImplementation(async (_path, method, input) => method === 'POST' ? stageReply(input as Record<string, unknown>, !active) : { ...data, sources: [{ ...source, active }] })
  mount(); await begin(); fireEvent.click(screen.getByLabelText('仍在塘')); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '明确切换来源状态' } }); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); await screen.findByText('实际阶段变化已保存。')
  const first = request.mock.calls.find(call => call[1] === 'POST')?.[2] as Record<string, unknown>; expect(first).toMatchObject({ changes: [{ active: !active, active_intent: active ? 'DEACTIVATE' : 'ACTIVATE' }] })
  await begin(); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); await waitFor(() => expect(request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(2)); expect(request.mock.calls.filter(call => call[1] === 'POST')[1][2]).toMatchObject({ changes: [{ active_intent: null }] })
})
it('更正旧阶段仅KEEP不复制旧false，回执可沿当前true且保留原微秒时刻', async () => {
  const original = '2026-10-09T09:30:45.123456Z', change = { change_id: 'previous', version: 1, entry_id: 'source', standard_id: 'adult', active: false, active_intent: 'DEACTIVATE', operation: 'CREATE', precision: 'INSTANT', effective_at: original, actual_date: null, reason: '旧记录', recorded_at: original }
  request.mockImplementation(async (_path, method, input) => method === 'POST' ? stageReply(input as Record<string, unknown>, true) : { ...data, sources: [{ ...source, active: true, changes: [change] }] })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '更正阶段变化' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '仅更正阶段说明' } }); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); await screen.findByText('实际阶段变化已保存。')
  expect(request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ changes: [{ operation: 'CORRECT', active: false, active_intent: null, effective_at: original, expected_change_version: 1 }] })
})
it('实际阶段撤销不带启停字段，仍只提交原变化及版本', async () => {
  const change = { change_id: 'previous', version: 1, entry_id: 'source', standard_id: 'adult', active: false, operation: 'CREATE', precision: 'INSTANT', effective_at: '2026-10-09T09:30:45.123Z', actual_date: null, reason: '旧记录', recorded_at: '2026-10-09T09:30:45.123Z' }
  request.mockResolvedValue({ ...data, sources: [{ ...source, active: true, changes: [change] }] }); mount(); fireEvent.click(await screen.findByRole('button', { name: '撤销阶段变化' })); fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '撤销错误记录' } }); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); await waitFor(() => expect(request.mock.calls.some(call => call[1] === 'POST')).toBe(true))
  expect((request.mock.calls.find(call => call[1] === 'POST')?.[2] as { changes: unknown[] }).changes[0]).toEqual({ entry_id: 'source', operation: 'VOID', change_id: 'previous', expected_change_version: 1 })
})
it('启停实际阶段结果未知锁原意图和UUID，重试不因新默认值改变body', async () => {
  let attempts = 0; request.mockImplementation(async (_path, method, input) => { if (method !== 'POST') return { ...data, sources: [{ ...source, active: true }] }; if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断'); return stageReply(input as Record<string, unknown>, false) })
  mount(); await begin(); fireEvent.click(screen.getByLabelText('仍在塘')); fireEvent.click(screen.getByRole('button', { name: '保存实际阶段变化' })); const retry = await screen.findByRole('button', { name: '用原操作重试阶段变化' }), first = structuredClone(request.mock.calls.find(call => call[1] === 'POST')?.[2]); expect(screen.getByLabelText('仍在塘')).toBeDisabled(); expect(first).toMatchObject({ changes: [{ active_intent: 'DEACTIVATE' }] }); fireEvent.click(retry); await screen.findByText('实际阶段变化已保存。'); expect(request.mock.calls.filter(call => call[1] === 'POST')[1][2]).toEqual(first)
})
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
