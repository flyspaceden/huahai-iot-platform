import { useState } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmSupplementFields from './FarmSupplementFields'
import FarmWorkspace from './FarmWorkspace'
import type { FarmClient } from './api/farm'
import { openCompany } from './test/farmCompany'

const company = '10000000-0000-4000-8000-000000000001'
const unitA = { unit_id: 'pond-a', station_id: 'base', station_name: '海湾基地', group_id: 'group-a', group_name: '一组', name: '一号塘', unit_type: 'POND', status: 'ACTIVE', business_timezone: 'Asia/Shanghai' }
const unitB = { ...unitA, unit_id: 'pond-b', name: '二号塘' }
const cycleA = { cycle_id: 'cycle-a', unit_id: unitA.unit_id, station_id: unitA.station_id, state: 'OPEN', opened_at: '2026-10-01T00:00:00+08:00', closed_at: null }
const oldCycle = { ...cycleA, cycle_id: 'old-cycle', state: 'CLOSED', opened_at: '2026-09-01T00:00:00+08:00', closed_at: '2026-09-30T00:00:00+08:00' }
const batchA = { batch_id: 'batch-a', station_id: 'base', species_id: 'grass', batch_code: 'FARM-12345678-1234-1234-1234-abcdef123456', species: '草鱼', start_date: '2026-09-01', end_date: null, status: 'ACTIVE' }
const batchB = { ...batchA, batch_id: 'batch-b', batch_code: 'FARM-12345678-1234-1234-1234-abcdef234567', status: 'COMPLETED', end_date: '2026-09-30' }
const page = (items: unknown[], has_more = false, next_cursor: string | null = null) => ({ items, has_more, next_cursor })
const context = (items: Array<Record<string, unknown>> = [batchA], unit = unitA) => ({ unit_id: unit.unit_id, cycles: unit.unit_id === unitA.unit_id ? [cycleA, oldCycle] : [{ ...cycleA, cycle_id: 'cycle-b', unit_id: unitB.unit_id }], ...page(items) })
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (id: string, suffix: string) => `/organizations/${id}${suffix}` }) as unknown as FarmClient
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }
function Fields({ client, onChange = vi.fn(), initial = { unit_id: unitA.unit_id, cycle_id: oldCycle.cycle_id, batch_id: batchA.batch_id } }: { client: FarmClient; onChange?: ReturnType<typeof vi.fn>; initial?: Record<string, string> }) {
  const [values, setValues] = useState(initial)
  return <FarmSupplementFields client={client} company={company} allowed disabled={false} unitId={values.unit_id} cycleId={values.cycle_id} batchId={values.batch_id} onChange={patch => { onChange(patch); setValues(previous => ({ ...previous, ...patch })) }} />
}
beforeEach(() => sessionStorage.clear())
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

it('必要目录完整翻页后显示已结束原批次，选择实际轮次可明确清空旧cycle且不改原批次', async () => {
  const changes = vi.fn(), request = vi.fn(async (path: string) => path.includes('supplement-unit-options') ? page([unitA, unitB]) : path.includes('cursor=next') ? { ...context([batchB]), ...page([batchB]) } : { ...context(), ...page([batchA], true, 'next') })
  render(<Fields client={clientFor(request)} onChange={changes} />)
  expect(await screen.findByRole('option', { name: /草鱼.*234567.*已结束/ })).toBeVisible()
  expect(screen.getByLabelText('补苗养殖轮次')).toHaveValue('old-cycle')
  fireEvent.change(screen.getByLabelText('补苗养殖轮次'), { target: { value: '' } })
  expect(changes).toHaveBeenLastCalledWith({ cycle_id: '' })
  expect(screen.getByLabelText('补苗养殖轮次')).toHaveValue('')
  expect(screen.getByLabelText('对应原批次')).toHaveValue('batch-a')
  expect(request.mock.calls.some(call => call[0].includes('cursor=next'))).toBe(true)
  expect(request.mock.calls.every(call => !/\/batches|\/workspace|\/production\/events/.test(call[0]))).toBe(true)
})

it('换塘清除旧轮次、原批次、阶段和品种，旧塘迟到回包不能覆盖新塘', async () => {
  const held = deferred<ReturnType<typeof context>>(), changes = vi.fn()
  const request = vi.fn(async (path: string) => path.includes('supplement-unit-options') ? page([unitA, unitB]) : path.includes('unit_id=pond-b') ? context([batchB], unitB) : held.promise)
  render(<Fields client={clientFor(request)} onChange={changes} />)
  await screen.findByRole('option', { name: /一号塘/ })
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  fireEvent.change(screen.getByLabelText('补苗塘口'), { target: { value: unitB.unit_id } })
  expect(changes).toHaveBeenLastCalledWith({ unit_id: unitB.unit_id, cycle_id: '', batch_id: '', species_id: '', alert_standard_id: '' })
  await screen.findByRole('option', { name: /234567/ })
  await act(async () => held.resolve(context()))
  expect(screen.getByLabelText('补苗塘口')).toHaveValue(unitB.unit_id)
  expect(screen.queryByRole('option', { name: /123456/ })).not.toBeInTheDocument()
  expect(screen.getByLabelText('补苗养殖轮次')).toHaveValue('')
})

it('错塘或不完整分页不能被当成可提交资料；权限消失不自动替换原关联', async () => {
  const request = vi.fn().mockResolvedValueOnce(page([unitA])).mockResolvedValueOnce({ ...context(), unit_id: unitB.unit_id }), ready = vi.fn(), changes = vi.fn(), client = clientFor(request)
  const view = render(<FarmSupplementFields client={client} company={company} allowed disabled={false} unitId={unitA.unit_id} cycleId={oldCycle.cycle_id} batchId={batchA.batch_id} onReadyChange={ready} onChange={changes} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('补苗资料未完整读取')
  expect(screen.getByLabelText('对应原批次')).toBeDisabled()
  expect(ready).toHaveBeenLastCalledWith('')
  view.rerender(<FarmSupplementFields client={client} company={company} allowed={false} disabled={false} unitId={unitA.unit_id} cycleId={oldCycle.cycle_id} batchId={batchA.batch_id} onReadyChange={ready} onChange={changes} />)
  expect(screen.getByText('当前没有补苗操作权限。')).toBeVisible()
  expect(changes).not.toHaveBeenCalled()
})

it('只有原记录更正才显示缺失的原关联占位，不默选其他批次或轮次', async () => {
  const request = vi.fn().mockResolvedValueOnce(page([unitA])).mockResolvedValueOnce(context([])), ready = vi.fn(), change = vi.fn()
  render(<FarmSupplementFields client={clientFor(request)} company={company} allowed disabled={false} unitId={unitA.unit_id} cycleId="historic-unlisted-cycle" batchId="historic-unlisted-batch" original={{ unitId: unitA.unit_id, cycleId: 'historic-unlisted-cycle', batchId: 'historic-unlisted-batch' }} onChange={change} onReadyChange={ready} />)
  expect(await screen.findByRole('option', { name: '保留原关联批次（当前目录未列出）' })).toBeVisible()
  expect(screen.getByLabelText('补苗养殖轮次')).toHaveValue('historic-unlisted-cycle')
  await waitFor(() => expect(ready).toHaveBeenLastCalledWith(JSON.stringify([unitA.unit_id, 'historic-unlisted-cycle', 'historic-unlisted-batch'])))
  expect(change).not.toHaveBeenCalled()
})

const bootstrap = { organization: { organization_id: company, name: '试用公司' }, member: { user_id: 'actor', role_code: 'FARMER', scope_mode: 'SCOPED', is_reviewer: false, permissions: ['production.supplement'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], templates: [], capabilities: {}, business_timezones: {} }
const response = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
function installFetch(extra: (path: string, init: RequestInit) => Response | Promise<Response> | undefined) {
  const calls: Array<{ path: string; method: string; body?: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    calls.push({ path, method: init.method ?? 'GET', body: init.body ? JSON.parse(String(init.body)) : undefined })
    const supplied = extra(path, init); if (supplied !== undefined) return supplied
    if (path.includes('/sync/receipts/')) return response({ reason_code: 'RESOURCE_NOT_FOUND', message: '尚无回执' }, 404)
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response(page([{ organization_id: company, name: '试用公司' }]))
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'scoped' })
    if (path.endsWith('/bootstrap')) return response(bootstrap)
    if (path.includes('/production/supplement-unit-options')) return response(page([unitA, unitB]))
    if (path.includes('/production/supplement-options')) return response(context([batchA, batchB]))
    if (path.endsWith('/species-alert-standards')) return response({ version: 1, standards: [], species_options: [], metric_options: [] })
    return response(page([]))
  }))
  return calls
}
async function selectCompany() {
  render(<FarmWorkspace />)
  openCompany(company)
  await screen.findByRole('navigation', { name: '生产管理分区' })
}

it.each([401, 403, 409])('补苗未知结果后再遇%d保留原内容；会话故障可重试，明确冲突可关闭', async status => {
  const bodies: Array<Record<string, unknown>> = []
  const calls = installFetch((path, init) => {
    if (path.split('?')[0].endsWith('/production/events') && init.method === 'POST') {
      bodies.push(JSON.parse(String(init.body)))
      if (bodies.length === 1) return Promise.reject(new TypeError('保存后连接断开'))
      if (bodies.length === 2) return response({ reason_code: status === 401 ? 'AUTH_REQUIRED' : status === 409 ? 'VERSION_CONFLICT' : 'SCOPE_FORBIDDEN', message: '会话或授权变化' }, status)
      return response({ record_id: 'new-supplement', revision: 1, effect_status: 'POSTED', review_status: 'PENDING' })
    }
  })
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  fireEvent.change(screen.getByLabelText(/作业类型/), { target: { value: 'SUPPLEMENT' } })
  fireEvent.change(await screen.findByLabelText('补苗塘口'), { target: { value: unitA.unit_id } })
  await screen.findByRole('option', { name: /123456/ })
  fireEvent.change(screen.getByLabelText('对应原批次'), { target: { value: batchA.batch_id } })
  fireEvent.change(screen.getByLabelText('数量'), { target: { value: '20' } })
  fireEvent.click(screen.getByRole('dialog').querySelector('button[type=submit]')!)
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(bodies).toHaveLength(2))
  if (status === 409) {
    expect(screen.getByRole('button', { name: '用原操作重试' })).toBeDisabled()
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭' }))
    expect(await screen.findByRole('button', { name: '保留原操作并关闭' })).toBeEnabled()
    expect(bodies[1]).toEqual(bodies[0])
    return
  }
  expect(screen.getByRole('button', { name: '用原操作重试' })).toBeEnabled()
  expect(screen.getByLabelText('补苗塘口')).toBeDisabled()
  expect(screen.getByLabelText('数量')).toBeDisabled()
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '刷新工作台' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  await screen.findByText(/已记录，正式生效/)
  expect(bodies).toHaveLength(3)
  expect(bodies[1]).toEqual(bodies[0]); expect(bodies[2]).toEqual(bodies[0])
  expect(calls.every(call => !/\/batches|\/workspace/.test(call.path) && !(call.method === 'GET' && call.path.includes('/production/events')))).toBe(true)
})

it('更正补苗明确选择按实际时间匹配后提交null cycle_id，不保留旧轮次', async () => {
  const original = { event_type: 'SUPPLEMENT', unit_id: unitA.unit_id, cycle_id: oldCycle.cycle_id, batch_id: batchA.batch_id, count: '20', measurement_basis: 'REPORTED', occurred_at: '2026-09-10T08:30:00+08:00', note: '现场原记', extra_values: {} }
  let submitted: Record<string, unknown> | undefined
  installFetch((path, init) => {
    if (path.endsWith('/bootstrap') && !path.endsWith('/auth/session/bootstrap')) return response({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'production.supplement', 'records.correct'] }, units: [unitA, unitB] })
    if (path.split('?')[0].endsWith('/production/events') && init.method !== 'POST') return response(page([{ record_id: 'original-supplement', event_type: 'SUPPLEMENT', occurred_at: original.occurred_at, unit_id: unitA.unit_id }]))
    if (path.endsWith('/records/original-supplement')) return response({ record: { record_id: 'original-supplement', record_kind: 'SUPPLEMENT' }, current_revision: { occurred_at: original.occurred_at, operation: 'CREATE' }, revision: 1, review_status: 'PENDING', payload: original, production_lines: [{ unit_id: unitA.unit_id, cycle_id: oldCycle.cycle_id }], allowed_actions: ['CORRECT'] })
    if (path.endsWith('/records/original-supplement/corrections') && init.method === 'POST') { submitted = JSON.parse(String(init.body)); return response({ record_id: 'original-supplement', revision: 2, effect_status: 'POSTED', review_status: 'PENDING' }) }
    if (path.endsWith('/overview-settings')) return response({ version: 0, metric_codes: [], metric_options: [] })
  })
  await selectCompany()
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }))
  fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' }))
  const dialog = screen.getAllByRole('dialog').at(-1)!
  await within(dialog).findByRole('option', { name: /123456/ })
  fireEvent.change(within(dialog).getByLabelText('补苗养殖轮次'), { target: { value: '' } })
  fireEvent.change(within(dialog).getByLabelText(/更正／撤销原因/), { target: { value: '按实际时间核对归属轮次' } })
  fireEvent.click(dialog.querySelector('button[type=submit]')!)
  await waitFor(() => expect(submitted).toBeDefined())
  expect(submitted!.expected_version).toBe(1)
  expect(submitted!.production).toMatchObject({ event_type: 'SUPPLEMENT', unit_id: unitA.unit_id, cycle_id: null, batch_id: batchA.batch_id, count: '20' })
})


it('缺失下一页游标不能把首批候选当作完整目录，保持不可提交', async () => {
  const request = vi.fn().mockResolvedValueOnce(page([unitA])).mockResolvedValueOnce({ ...context(), has_more: true, next_cursor: null }), ready = vi.fn()
  render(<FarmSupplementFields client={clientFor(request)} company={company} allowed disabled={false} unitId={unitA.unit_id} cycleId={oldCycle.cycle_id} batchId={batchA.batch_id} onChange={vi.fn()} onReadyChange={ready} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('原批次分页未完成')
  expect(screen.getByLabelText('对应原批次')).toBeDisabled()
  expect(ready).toHaveBeenLastCalledWith('')
})

it.each([false, true])('更正补苗原时刻保持精度，明确改时才转换（修改时间：%s）', async changed => {
  const occurred = '2026-09-10T08:30:12.123456+08:00'
  const original = { event_type: 'SUPPLEMENT', unit_id: unitA.unit_id, cycle_id: oldCycle.cycle_id, batch_id: batchA.batch_id, count: '20', measurement_basis: 'REPORTED', occurred_at: occurred, note: '原记', extra_values: {} }
  let submitted: Record<string, unknown> | undefined
  installFetch((path, init) => {
    if (path.endsWith('/bootstrap') && !path.endsWith('/auth/session/bootstrap')) return response({ ...bootstrap, member: { ...bootstrap.member, permissions: ['production.read', 'production.supplement', 'records.correct'] }, units: [unitA] })
    if (path.split('?')[0].endsWith('/production/events') && init.method !== 'POST') return response(page([{ record_id: 'precise-supplement', event_type: 'SUPPLEMENT', occurred_at: occurred, unit_id: unitA.unit_id }]))
    if (path.endsWith('/records/precise-supplement')) return response({ record: { record_id: 'precise-supplement', record_kind: 'SUPPLEMENT' }, current_revision: { occurred_at: occurred, operation: 'CREATE' }, revision: 1, review_status: 'PENDING', payload: original, production_lines: [{ unit_id: unitA.unit_id, cycle_id: oldCycle.cycle_id }], allowed_actions: ['CORRECT'] })
    if (path.endsWith('/records/precise-supplement/corrections') && init.method === 'POST') { submitted = JSON.parse(String(init.body)); return response({ record_id: 'precise-supplement', revision: 2, effect_status: 'POSTED', review_status: 'PENDING' }) }
    if (path.endsWith('/overview-settings')) return response({ version: 0, metric_codes: [], metric_options: [] })
  })
  await selectCompany(); fireEvent.click(screen.getByRole('button', { name: '批次与作业' })); fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正作业内容' }))
  const dialog = screen.getAllByRole('dialog').at(-1)!
  await within(dialog).findByRole('option', { name: /123456/ })
  if (changed) fireEvent.change(within(dialog).getByLabelText(/发生时间/), { target: { value: '2026-09-10T10:31' } })
  fireEvent.change(within(dialog).getByLabelText('备注'), { target: { value: '只补充说明' } })
  fireEvent.change(within(dialog).getByLabelText(/更正／撤销原因/), { target: { value: '不修改实际作业时间' } })
  fireEvent.click(dialog.querySelector('button[type=submit]')!)
  await waitFor(() => expect(submitted).toBeDefined())
  expect((submitted!.production as Record<string, unknown>).occurred_at).toBe(changed ? new Date('2026-09-10T10:31').toISOString() : occurred)
  expect((submitted!.production as Record<string, unknown>).cycle_id).toBe(oldCycle.cycle_id)
})
