import { sessionCoordinator } from './api/sessionCoordinator'
import { AdminRequestError, httpAdapter } from './api/http'
import { FarmRequestError, FarmClient } from './api/farm'
import { archiveRejectedQualityCommand, continueQualityCommand, knownContinuationRejection } from './qualityCommandRecovery'
import type { QualityPendingCommand } from './qualityReportTypes'
import { reportOptions } from './qualityReportTestFixtures'

const original: QualityPendingCommand = { kind: 'REPORT', path: '/organizations/A/quality-reports', body: { client_command_id: 'original-command', report_type: 'POND_PERIOD', unit_id: 'pond', date_from: '2026-10-01', date_to: '2026-10-20', expected_timezone_version: 1 } }
const saved = { report_id: 'report', job_id: 'job', status: 'PENDING' }
function fixture({ receipt = 404, reason = 'RESOURCE_NOT_FOUND', actor = 'owner', options = reportOptions, detail = {} as unknown } = {}) {
  let epoch = 1
  const request = vi.fn(async (path: string, method = 'GET') => {
    if (path.includes('/sync/receipts/')) { if (receipt === 200) return saved; throw new FarmRequestError(reason, '原回执暂不能读取', receipt) }
    if (path.endsWith('/bootstrap')) return { member: { user_id: actor } }
    if (path.endsWith('/quality-report-options')) return options
    if (method === 'GET') return detail
    return saved
  })
  const client = { request, contextVersion: () => epoch, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  return { client, request, change: () => { epoch++ } }
}
beforeEach(() => sessionStorage.clear())
it('明确继续先GET原回执；成功直接返回不重复业务提交', async () => {
  const h = fixture({ receipt: 200 })
  expect(await continueQualityCommand(h.client, 'A', original, { userId: 'owner', active: () => true })).toEqual(saved)
  expect(h.request.mock.calls.map(([path]) => path)).toEqual(['/organizations/A/sync/receipts/original-command', '/organizations/A/bootstrap'])
})
it.each([
  [401, 'AUTH_REQUIRED'], [403, 'SCOPE_FORBIDDEN'], [404, 'SCOPE_FORBIDDEN'], [422, 'VALIDATION_FAILED'], [500, 'SERVICE_ERROR'],
])('回执%s/%s不是可续发证明', async (receipt, reason) => {
  const h = fixture({ receipt, reason })
  await expect(continueQualityCommand(h.client, 'A', original, { userId: 'owner', active: () => true })).rejects.toBeInstanceOf(FarmRequestError)
  expect(h.request).toHaveBeenCalledTimes(1)
})
it('404后重验当前身份、权限、目标，再同UUID和原body原样发送', async () => {
  const h = fixture(), snapshot = structuredClone(original), onWrite = vi.fn()
  await continueQualityCommand(h.client, 'A', original, { userId: 'owner', active: () => true, onWrite })
  expect(h.request.mock.calls.map(([path]) => path)).toEqual(['/organizations/A/sync/receipts/original-command', '/organizations/A/bootstrap', '/organizations/A/quality-report-options', original.path])
  expect(h.request).toHaveBeenLastCalledWith(original.path, 'POST', snapshot.body, undefined)
  expect(original).toEqual(snapshot); expect(onWrite).toHaveBeenCalledOnce()
})
it.each(['actor', 'action', 'scope', 'company'])('当前%s不匹配时不续发', async boundary => {
  const options = structuredClone(reportOptions)
  if (boundary === 'action') options.permissions.can_generate = false
  if (boundary === 'scope') options.unit_options[0].can_generate = false
  const h = fixture({ actor: boundary === 'actor' ? 'other' : 'owner', options })
  await expect(continueQualityCommand(h.client, boundary === 'company' ? 'B' : 'A', original, { userId: 'owner', active: () => true })).rejects.toBeInstanceOf(FarmRequestError)
  expect(h.request.mock.calls.some(([, method]) => method !== 'GET')).toBe(false)
})
it('原调用期间同账号会话改变也丢弃迟到结果，不继续写', async () => {
  const h = fixture(), request = h.request.getMockImplementation()!
  h.request.mockImplementation(async (path, method) => { const result = await request(path, method); if (path.endsWith('/bootstrap')) h.change(); return result })
  await expect(continueQualityCommand(h.client, 'A', original, { userId: 'owner', active: () => true })).rejects.toMatchObject({ name: 'AbortError' })
  expect(h.request.mock.calls.some(([, method]) => method !== 'GET')).toBe(false)
})
it('保留已作废原关联仍须当前对象可编辑；换新关联还须新目标可写', async () => {
  const command: QualityPendingCommand = { kind: 'LAB', path: '/organizations/A/lab-documents/doc/versions', body: { client_command_id: 'lab-command', expected_version: 3, unit_id: null, batch_id: 'cancelled', sample: { sampled_at: '2026-10-20T01:02:03.123456+08:00' }, results: [{ value: '0.0100' }] } }
  const detail = { document: { document_id: 'doc' }, version: { document_id: 'doc', unit_id: null, batch_id: 'cancelled' }, permissions: { can_edit_lab: true } }
  const options = { ...reportOptions, batch_options: [] }, h = fixture({ detail, options })
  await continueQualityCommand(h.client, 'A', command, { userId: 'owner', active: () => true })
  expect(h.request).toHaveBeenLastCalledWith(command.path, 'POST', command.body, undefined)
  const denied = fixture({ options, detail: { ...detail, permissions: { can_edit_lab: false } } })
  await expect(continueQualityCommand(denied.client, 'A', command, { userId: 'owner', active: () => true })).rejects.toMatchObject({ status: 403 })
  const changed = { ...command, body: { ...command.body, batch_id: 'another' } }, missing = fixture({ options, detail })
  await expect(continueQualityCommand(missing.client, 'A', changed, { userId: 'owner', active: () => true })).rejects.toMatchObject({ status: 403 })
})
it('标准续存用原PUT且检查当前标准权限，不改变小数或条款', async () => {
  const command: QualityPendingCommand = { kind: 'STANDARD', path: '/organizations/A/report-standards/standard', body: { client_command_id: 'std-command', expected_version: 2, clauses: [{ lower: null, upper: '0.0100', unit: 'µg/kg' }] } }
  const options = { ...reportOptions, permissions: { ...reportOptions.permissions, can_configure_standards: true } }
  const h = fixture({ options, detail: { standard: { standard_id: 'standard' }, permissions: { can_configure_standards: true } } })
  await continueQualityCommand(h.client, 'A', command, { userId: 'owner', active: () => true })
  expect(h.request).toHaveBeenLastCalledWith(command.path, 'PUT', command.body, undefined)
})
it('失败归档同UUID不覆盖原body，存储失败向调用方保留未决', () => {
  const failure = { command: original, status: 422, reason_code: 'VALIDATION_FAILED' }
  archiveRejectedQualityCommand('A', 'owner', failure); archiveRejectedQualityCommand('A', 'owner', failure)
  expect(JSON.parse(sessionStorage.getItem('farm:quality-rejected:owner:A')!)).toEqual([failure])
  expect(() => archiveRejectedQualityCommand('A', 'owner', { ...failure, command: { ...original, body: { ...original.body, date_to: '2026-10-21' } } })).toThrow('不一致')
  const store = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('空间不足') })
  expect(() => archiveRejectedQualityCommand('B', 'owner', failure)).toThrow('空间不足'); store.mockRestore()
})

it.each([[422, 'VALIDATION_FAILED'], [409, 'VERSION_CONFLICT']])('正式cookie链继续POST%s识别明确拒绝，仍同body和CSRF且不发本地Bearer', async (status, reason) => {
  const calls: Array<{ path: string; init: RequestInit }> = []
  const reply = (data: unknown, code = 200) => new Response(JSON.stringify(code >= 400 ? { error: data } : { data }), { status: code, headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    calls.push({ path, init })
    if (path.includes('/sync/receipts/')) return reply({ reason_code: 'RESOURCE_NOT_FOUND', message: '原回执未见' }, 404)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'synthetic-csrf' })
    if (path.endsWith('/bootstrap')) return reply({ member: { user_id: 'owner' } })
    if (path.endsWith('/quality-report-options')) return reply(reportOptions)
    return reply({ reason_code: reason, message: '需要核对原输入' }, Number(status))
  }))
  const onWrite = vi.fn()
  try {
    await continueQualityCommand(new FarmClient(), 'A', original, { userId: 'owner', active: () => true, onWrite })
    throw Error('预期明确拒绝')
  } catch (error) {
    expect(error).toBeInstanceOf(AdminRequestError); expect(knownContinuationRejection(error)).toBe(true)
    const writes = calls.filter(row => row.path.endsWith('/quality-reports')); expect(writes).toHaveLength(1); expect(writes[0].init.body).toBe(JSON.stringify(original.body)); expect(writes[0].init.credentials).toBe('include'); expect(new Headers(writes[0].init.headers).get('X-CSRF-Token')).toBe('synthetic-csrf'); expect(new Headers(writes[0].init.headers).has('Authorization')).toBe(false); expect(onWrite).toHaveBeenCalledOnce()
  } finally { vi.unstubAllGlobals(); httpAdapter.clearLocalSession() }
})
it('正式链明确拒绝谓词只接受两类错误的精确状态码，不放宽未知GET/幂等失败', () => {
  expect(knownContinuationRejection(new AdminRequestError('VALIDATION_FAILED', undefined, '校验拒绝', 422))).toBe(true)
  for (const error of [new AdminRequestError('VALIDATION_FAILED', undefined, '未知', 500), new AdminRequestError('COMMAND_PAYLOAD_CONFLICT', undefined, '冲突', 409), new AdminRequestError('RESOURCE_NOT_FOUND', undefined, '未知', 404), { status: 422, reasonCode: 'VALIDATION_FAILED' }]) expect(knownContinuationRejection(error)).toBe(false)
})

it('正式cookie跨请求序列会话epoch改变时不把旧owner命令续给新cookie', async () => {
  const calls: Array<{ path: string; init: RequestInit }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    calls.push({ path, init }); const ok = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
    if (path.includes('/sync/receipts/')) return new Response(JSON.stringify({ error: { reason_code: 'RESOURCE_NOT_FOUND', message: '原回执未见' } }), { status: 404 })
    if (path.endsWith('/auth/session/bootstrap')) return ok({ csrf_token: 'synthetic-csrf' })
    if (path.endsWith('/bootstrap')) return ok({ member: { user_id: 'owner' } })
    if (path.endsWith('/quality-report-options')) return ok(reportOptions)
    return ok(saved)
  }))
  class ChangedAfterOptions extends FarmClient {
    async request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
      const result = await super.request<T>(path, method, body, signal)
      if (path.endsWith('/quality-report-options')) sessionCoordinator.bumpEpoch()
      return result
    }
  }
  try { await expect(continueQualityCommand(new ChangedAfterOptions(), 'A', original, { userId: 'owner', active: () => true })).rejects.toMatchObject({ name: 'AbortError' }); expect(calls.some(row => row.path.endsWith('/quality-reports'))).toBe(false) }
  finally { vi.unstubAllGlobals(); httpAdapter.clearLocalSession() }
})
