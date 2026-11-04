import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FarmClient, FarmRequestError } from './api/farm'
import {
  clearFarmOperation, FarmOperationRecovery, markFarmOperationRejected, readFarmOperation, rememberFarmOperation,
  validateFarmOperationReceipt, type FarmOperationScope, type FarmPendingOperation,
} from './FarmOperationRecovery'

const scope: FarmOperationScope = { company: 'company-a', actorId: 'farmer', local: false }
const original: FarmPendingOperation = {
  path: '/organizations/company-a/production/events',
  body: { client_command_id: 'f78dd942-d84a-45a0-88ec-0dffaff67898', event_type: 'OBSERVATION', unit_id: 'pond', note: '冻结现场说明' },
}
const correction: FarmPendingOperation = {
  path: '/organizations/company-a/records/record-a/corrections',
  body: { client_command_id: 'eb6dc5c3-f912-45b4-84cc-d41f5a88b9a2', expected_version: 2, reason: '原更正原因',
    production: { event_type: 'OBSERVATION', note: '冻结更正内容' } },
}
const receipt = { record_id: 'record-a', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' }
const correctionReceipt = { ...receipt, revision: 3, revision_id: 'revision-3' }
const exactMissing = () => new FarmRequestError('RESOURCE_NOT_FOUND', '未查到回执', 404)
const validDetail = { record: { record_id: 'record-a', organization_id: scope.company, current_version: 2 }, revision: 2, allowed_actions: ['CORRECT'] }

function fixture(overrides: { lookup?: () => unknown; boot?: () => unknown; detail?: () => unknown; post?: () => unknown } = {}) {
  const client = new FarmClient()
  const onSaved = vi.fn(), onBusyChange = vi.fn()
  const call = vi.spyOn(client, 'request').mockImplementation(async (path, method = 'GET') => {
    if (method === 'POST') return overrides.post ? overrides.post() : receipt
    if (path.includes('/sync/receipts/')) return overrides.lookup ? overrides.lookup() : (() => { throw exactMissing() })()
    if (path.endsWith('/bootstrap')) return overrides.boot ? overrides.boot() : {
      organization: { organization_id: scope.company },
      member: { user_id: scope.actorId, permissions: ['production.observation', 'records.correct'] },
    }
    if (path.endsWith('/records/record-a')) return overrides.detail ? overrides.detail() : validDetail
    throw new Error('unexpected request')
  })
  const panel = (s = scope) => <FarmOperationRecovery scope={s} client={client} onSaved={onSaved} onBusyChange={onBusyChange} />
  return { client, call, panel, onSaved, onBusyChange }
}

beforeEach(() => sessionStorage.clear())

it('刷新重开先保留同公司同人员的输入，查到原回执不发新提交', async () => {
  rememberFarmOperation(scope, original)
  const h = fixture({ lookup: () => receipt }), view = render(h.panel())
  view.unmount(); render(h.panel())
  expect(h.call).not.toHaveBeenCalled()
  expect(screen.getByText('生产作业 · 保存结果待核对')).toBeVisible()
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  await waitFor(() => expect(h.onSaved).toHaveBeenCalledWith(receipt))
  expect(h.call.mock.calls).toEqual([
    ['/organizations/company-a/sync/receipts/' + original.body.client_command_id, 'GET', undefined, undefined, scope.actorId],
    ['/organizations/company-a/bootstrap'],
  ])
  expect(readFarmOperation(scope)).toBeNull()
})

it('明确404后仍无自动提交；用户选择继续才用原地址、原UUID和原内容提交', async () => {
  rememberFarmOperation(scope, original)
  const h = fixture(); render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  const resume = await screen.findByRole('button', { name: '继续本次保存' })
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  fireEvent.click(resume)
  await waitFor(() => expect(h.onSaved).toHaveBeenCalledWith(receipt))
  expect(h.call.mock.calls.filter(([path]) => path.includes('/sync/receipts/'))).toHaveLength(2)
  expect(h.call).toHaveBeenLastCalledWith(original.path, 'POST', original.body, undefined, scope.actorId)
  expect(readFarmOperation(scope)).toBeNull()
})

it.each([[404, 'SCOPE_FORBIDDEN'], [403, 'SCOPE_FORBIDDEN'], [503, 'RETRYABLE']])('回执%s/%s不允许续发', async (status, code) => {
  rememberFarmOperation(scope, original)
  const h = fixture({ lookup: () => { throw new FarmRequestError(code, '原回执暂不可读取', status) } })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
  expect(h.call).toHaveBeenCalledTimes(1)
  expect(readFarmOperation(scope)).toEqual(original)
})

it('另一个公司、账号或服务环境都不能读取或清除原操作', () => {
  rememberFarmOperation(scope, original)
  const h = fixture(), view = render(h.panel({ ...scope, actorId: 'other' }))
  expect(screen.queryByRole('region', { name: '普通作业保存恢复' })).not.toBeInTheDocument()
  for (const other of [{ ...scope, company: 'company-b' }, { ...scope, local: true }]) {
    view.rerender(h.panel(other))
    expect(screen.queryByRole('region', { name: '普通作业保存恢复' })).not.toBeInTheDocument()
    clearFarmOperation(other, original)
  }
  expect(readFarmOperation(scope)).toEqual(original)
  expect(h.call).not.toHaveBeenCalled()
})

it('原操作占用槽时不能替换内容或清掉别的命令；不允许保存任意网址', () => {
  rememberFarmOperation(scope, original)
  const altered = { ...original, body: { ...original.body, note: '错误重建' } }
  expect(() => rememberFarmOperation(scope, altered)).toThrow('还有一笔')
  expect(() => clearFarmOperation(scope, altered)).toThrow('未清除')
  expect(() => rememberFarmOperation(scope, { ...original, path: '/organizations/company-a/members/any' })).toThrow('不完整')
  expect(readFarmOperation(scope)).toEqual(original)
})

it('更正续发须检查当前账号权限、记录归属与版本', async () => {
  rememberFarmOperation(scope, correction)
  let detail = { ...validDetail, revision: 9 }
  const h = fixture({ detail: () => detail, post: () => correctionReceipt })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('记录版本未完整读取')
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  expect(readFarmOperation(scope)).toEqual(correction)
  detail = validDetail
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await waitFor(() => expect(h.onSaved).toHaveBeenCalledWith(correctionReceipt))
  expect(h.call).toHaveBeenLastCalledWith(correction.path, 'POST', correction.body, undefined, scope.actorId)
})

it('换会话或权限不足时禁止续发，保留原内容', async () => {
  rememberFarmOperation(scope, original)
  let change = false
  const h = fixture({ boot: () => {
    if (change) h.client.reset()
    return { organization: { organization_id: scope.company }, member: { user_id: scope.actorId, permissions: [] } }
  } })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await screen.findByRole('alert')
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  const resume = await screen.findByRole('button', { name: '继续本次保存' })
  change = true; fireEvent.click(resume)
  expect(await screen.findByRole('alert')).toHaveTextContent('账号或公司已变化')
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  expect(readFarmOperation(scope)).toEqual(original)
})

it('只在明确拒绝续发后允许归档关闭，跨刷新仍保留完整原操作', async () => {
  rememberFarmOperation(scope, original)
  const h = fixture({ post: () => { throw new FarmRequestError('VALIDATION_FAILED', '原提交不再有效', 422) } })
  const view = render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await screen.findByRole('button', { name: '保留原操作并关闭' })
  view.unmount(); const resumed = render(h.panel())
  expect(readFarmOperation(scope)).toEqual(original)
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '保留原操作并关闭' }))
  expect(readFarmOperation(scope)).toBeNull()
  const archive = sessionStorage.getItem('farm:ordinary-pending:server:farmer:company-a:rejected:' + original.body.client_command_id)
  expect(JSON.parse(archive!)).toEqual({ scope, operation: original, rejected: 'VALIDATION_FAILED' })
  expect(h.onSaved).not.toHaveBeenCalled()
  const readCount = h.call.mock.calls.length
  resumed.unmount(); const archivedView = render(h.panel())
  expect(screen.getByText('上次未保存的原提交 · 生产作业')).toBeInTheDocument()
  expect(screen.getByText('冻结现场说明')).toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
  archivedView.rerender(h.panel({ ...scope, actorId: 'other' }))
  expect(screen.queryByText('冻结现场说明')).not.toBeInTheDocument()
  expect(h.call).toHaveBeenCalledTimes(readCount)
})

it('表单只有匹配原命令和冻结内容，才能标记明确拒绝', () => {
  rememberFarmOperation(scope, original)
  const altered = { ...original, body: { ...original.body, note: '改成另一份' } }
  expect(() => markFarmOperationRejected(scope, altered, 'VALIDATION_FAILED')).toThrow('未标记其他操作')
  markFarmOperationRejected(scope, original, 'VERSION_CONFLICT')
  markFarmOperationRejected(scope, original, 'VERSION_CONFLICT')
  expect(() => markFarmOperationRejected(scope, original, 'VALIDATION_FAILED')).toThrow('未标记其他操作')
  const h = fixture(); render(h.panel())
  expect(screen.getByRole('button', { name: '保留原操作并关闭' })).toBeVisible()
  expect(h.call).not.toHaveBeenCalled()
  expect(readFarmOperation(scope)).toEqual(original)
})

it('更正回执必须对应同记录与精确新版本；不接受批量或空编号', () => {
  expect(validateFarmOperationReceipt(scope, correction, correctionReceipt)).toEqual(correctionReceipt)
  for (const bad of [
    { ...correctionReceipt, record_id: 'other' }, { ...correctionReceipt, revision: 4 },
    { ...correctionReceipt, revision_id: ' ' }, { ...correctionReceipt, records: [] },
  ]) expect(() => validateFarmOperationReceipt(scope, correction, bad)).toThrow('回执尚未确认')
})

it('本机存储不可写时先失败，不能把未保留的操作当成已保留', () => {
  const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => { throw Error('quota') })
  expect(() => rememberFarmOperation(scope, original)).toThrow('本机暂无法保留')
  write.mockRestore()
  expect(readFarmOperation(scope)).toBeNull()
})

it('回执已确认但本机清理失败时明确告知已保存，不能再次写入', async () => {
  rememberFarmOperation(scope, original)
  let found = true
  const h = fixture({ lookup: () => { if (!found) throw exactMissing(); return receipt } })
  const remove = vi.spyOn(Storage.prototype, 'removeItem').mockImplementationOnce(() => { throw Error('blocked') })
  try {
    render(h.panel())
    fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('服务器已确认保存')
    expect(readFarmOperation(scope)).toEqual(original)
    found = false
    fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('原操作曾确认保存')
    expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
    expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  } finally { remove.mockRestore() }
})

it('回执到达后仍核对原身份公司；不把切换账号后的回执当原命令成功', async () => {
  rememberFarmOperation(scope, original)
  const h = fixture({ lookup: () => receipt, boot: () => ({
    organization: { organization_id: scope.company },
    member: { user_id: 'other', permissions: ['production.observation'] },
  }) })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  await screen.findByRole('alert')
  expect(h.onSaved).not.toHaveBeenCalled()
  expect(readFarmOperation(scope)).toEqual(original)
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
})

it.each([true, false])('当前版本更高后重新查原回执；存在=%s，均不再次发送', async receiptFound => {
  rememberFarmOperation(scope, correction)
  let checks = 0
  const h = fixture({
    lookup: () => { if (++checks === 3 && receiptFound) return correctionReceipt; throw exactMissing() },
    detail: () => ({ ...validDetail, record: { ...validDetail.record, current_version: 3 }, revision: 3 }),
  })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  if (receiptFound) {
    await waitFor(() => expect(h.onSaved).toHaveBeenCalledWith(correctionReceipt))
    expect(readFarmOperation(scope)).toBeNull()
  } else {
    const leave = await screen.findByRole('button', { name: '保留原操作并关闭' })
    expect(screen.getByRole('status')).toHaveTextContent('记录已有新版本')
    expect(readFarmOperation(scope)).toEqual(correction)
    fireEvent.click(leave)
    expect(readFarmOperation(scope)).toBeNull()
  }
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  const readRecord = h.call.mock.calls.findIndex(([path]) => path.endsWith('/records/record-a'))
  expect(readRecord).toBeGreaterThan(-1)
  expect(h.call.mock.calls[readRecord + 1][0]).toBe('/organizations/company-a/sync/receipts/' + correction.body.client_command_id)
})

it.each([
  { ...validDetail, record: { ...validDetail.record, current_version: 1 }, revision: 1 },
  { ...validDetail, record: { ...validDetail.record, record_id: 'other', current_version: 3 }, revision: 3 },
  { ...validDetail, record: { ...validDetail.record, current_version: 3 }, revision: 3, allowed_actions: [] },
])('错误目标、较旧版本或失权不当成明确拒绝，不解除原记录保护', async detail => {
  rememberFarmOperation(scope, correction)
  const h = fixture({ detail: () => detail })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '保留原操作并关闭' })).not.toBeInTheDocument()
  expect(readFarmOperation(scope)).toEqual(correction)
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
})

it('新增回执须为版本一和单笔格式，分料须逐条返回唯一的新记录', () => {
  for (const bad of [{ ...receipt, revision: 2 }, { ...receipt, records: [receipt] }]) {
    expect(() => validateFarmOperationReceipt(scope, original, bad)).toThrow('回执尚未确认')
    expect(() => validateFarmOperationReceipt(scope, { ...original, path: '/organizations/company-a/inventory/documents' }, bad)).toThrow('回执尚未确认')
  }
  const allocation = {
    path: '/organizations/company-a/material-allocations',
    body: { ...original.body, allocations: [{ unit_id: 'pond-a' }, { unit_id: 'pond-b' }] },
  }
  const second = { ...receipt, record_id: 'record-b' }
  expect(validateFarmOperationReceipt(scope, allocation, { records: [receipt, second] })).toEqual({ records: [receipt, second] })
  for (const records of [[receipt], [receipt, receipt], [receipt, { ...second, revision: 2 }]]) {
    expect(() => validateFarmOperationReceipt(scope, allocation, { records })).toThrow('回执尚未确认')
  }
})


it('更高版本后的回执核对仍不明确时，保留原操作待核对', async () => {
  rememberFarmOperation(scope, correction)
  let checks = 0
  const h = fixture({
    lookup: () => { if (++checks === 3) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前不可访问', 403); throw exactMissing() },
    detail: () => ({ ...validDetail, record: { ...validDetail.record, current_version: 3 }, revision: 3 }),
  })
  render(h.panel())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作回执' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '保留原操作并关闭' })).not.toBeInTheDocument()
  expect(readFarmOperation(scope)).toEqual(correction)
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
})
