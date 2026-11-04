import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import LabExternalSettings from './LabExternalSettings'
import QualityReportWorkspace from './QualityReportWorkspace'
import FarmWorkspace from './FarmWorkspace'
import { FarmRequestError, type FarmClient } from './api/farm'
import { reportOptions } from './qualityReportTestFixtures'

const initial = { enabled: false, version: 0, can_configure: true, availability: 'UNAVAILABLE' as const }
const workspace = { company: 'A', userId: 'u', permissions: ['lab.external_configure'], view: 'labDocuments' as const, onPendingChange: vi.fn(), onSource: vi.fn() }
const id = '10000000-0000-4000-8000-000000000007'
const pending = { body: { client_command_id: id, expected_version: 0, enabled: true }, conflict: false }
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }
const makeClient = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => '/organizations/' + company + path }) as unknown as FarmClient
beforeEach(() => { sessionStorage.clear(); window.history.replaceState({}, '', '/') })
afterEach(() => vi.unstubAllGlobals())

it('仅配置权限可查看默认关闭，但受控链未接通时不能修改或请求资料目录', async () => {
  const request = vi.fn(async (_path: string, _method = 'GET') => initial)
  render(<QualityReportWorkspace {...workspace} client={makeClient(request)} />)
  expect(await screen.findByText('当前设置：关闭')).toBeVisible()
  expect(screen.getByText('识别服务尚未接通。')).toBeVisible()
  const button = screen.getByRole('button', { name: '开启图片识别' }); expect(button).toBeDisabled(); fireEvent.click(button)
  expect(request.mock.calls.every(([path, method]) => path.endsWith('/lab-external-settings') && method === 'GET')).toBe(true)
  expect(screen.queryByRole('heading', { name: '图片识别设置' })).not.toBeInTheDocument()
})

it('生产管理中仅设置权限也能进入设置，不读取报告或塘口目录', async () => {
  const company = '10000000-0000-4000-8000-000000000001', calls: string[] = []
  const data = (value: unknown) => new Response(JSON.stringify({ data: value }), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    calls.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'csrf' })
    if (path.includes('/me/companies?')) return data({ items: [{ organization_id: company, name: '测试公司' }], has_more: false, next_cursor: null })
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'scoped' })
    if (path.endsWith('/bootstrap')) return data({ organization: { organization_id: company, name: '测试公司' }, member: { user_id: 'user', role_code: 'MEMBER', scope_mode: 'SCOPED', is_reviewer: false, permissions: ['lab.external_configure'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/lab-external-settings')) return data(initial)
    return data({ items: [], next_cursor: null, has_more: false })
  }))
  render(<FarmWorkspace />); await screen.findByRole('option', { name: '测试公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  expect(await screen.findByLabelText('图片识别设置')).toBeVisible(); expect(screen.getByRole('button', { name: '检测资料' })).toHaveAttribute('aria-current', 'page')
  expect(calls.some(path => /quality-report-options|\/lab-documents|\/units/.test(path))).toBe(false)
})

it('只有资料编辑权限时不读取或显示公司识别设置', async () => {
  const request = vi.fn(async (path: string) => path.endsWith('/quality-report-options') ? reportOptions : { items: [], has_more: false, next_cursor: null })
  render(<QualityReportWorkspace {...workspace} permissions={['lab.edit']} client={makeClient(request)} />)
  await screen.findByRole('heading', { name: '检测资料' })
  expect(screen.queryByLabelText('图片识别设置')).not.toBeInTheDocument(); expect(request.mock.calls.some(([path]) => path.endsWith('/lab-external-settings'))).toBe(false)
})

it('原操作只通过专用回执地址核对，回执缺失时保留原请求且不写入', async () => {
  sessionStorage.setItem('farm:lab-external-pending:u:A', JSON.stringify(pending))
  const request = vi.fn(async (path: string, _method = 'GET') => { if (path.includes('/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未见原回执', 404); return initial })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  expect(await screen.findByText('尚未查到原操作结果，原操作已保留。')).toBeVisible()
  expect(request).toHaveBeenCalledWith('/organizations/A/lab-external-settings/receipts/' + id, 'GET', undefined, expect.any(AbortSignal))
  expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true); expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toContain(id)
})

it('专用回执核实原编号与期望版本后，才清除待确认状态', async () => {
  sessionStorage.setItem('farm:lab-external-pending:u:A', JSON.stringify(pending))
  const request = vi.fn(async (path: string, _method = 'GET') => path.includes('/receipts/') ? { ...initial, enabled: true, version: 1, receipt_id: 'receipt', replayed: true } : initial)
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await waitFor(() => expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toBeNull())
  expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})

it.each([401, 403])('实际读取返回 %s 时立即封住结果核对并保留原请求', async code => {
  sessionStorage.setItem('farm:lab-external-pending:u:A', JSON.stringify(pending))
  const request = vi.fn(async (path: string, _method = 'GET') => { if (path.includes('/receipts/')) throw new FarmRequestError(code === 401 ? 'AUTH_REQUIRED' : 'SCOPE_FORBIDDEN', '当前没有权限', code); return initial })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' })); await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: '核对原操作结果' })).toBeDisabled(); expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toContain(id)
  expect(screen.queryByText('当前设置：关闭')).not.toBeInTheDocument(); expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})

it('初次读取 403 不能显示旧状态或触发写操作', async () => {
  const request = vi.fn(async (_path: string, _method = 'GET') => { throw new FarmRequestError('SCOPE_FORBIDDEN', '没有权限', 403) })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  await screen.findByRole('alert'); expect(screen.queryByRole('button', { name: '开启图片识别' })).not.toBeInTheDocument()
  expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})

it('公司切换后旧回执迟到不能清除原公司操作或改变新公司页面', async () => {
  sessionStorage.setItem('farm:lab-external-pending:u:A', JSON.stringify(pending))
  const held = deferred<typeof initial & { receipt_id: string; replayed: boolean }>()
  const request = vi.fn((path: string, _method = 'GET') => path.includes('/receipts/') ? held.promise : Promise.resolve(path.includes('/A/') ? initial : { ...initial, enabled: true, version: 1 }))
  const client = makeClient(request), view = render(<QualityReportWorkspace {...workspace} client={client} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await waitFor(() => expect(request.mock.calls.some(([path]) => path.includes('/receipts/'))).toBe(true))
  view.rerender(<QualityReportWorkspace {...workspace} company="B" client={client} />)
  expect(await screen.findByText('当前设置：开启')).toBeVisible()
  await act(async () => held.resolve({ ...initial, enabled: true, version: 1, receipt_id: 'receipt', replayed: true }))
  expect(screen.getByText('当前设置：开启')).toBeVisible(); expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toContain(id)
})

const connected = { ...initial, availability: 'AVAILABLE' as const, can_enable: true, can_disable: true }
it('接通后开启前先保存原命令，完整回执后再读取当前状态', async () => {
  let state = { ...connected }
  const request = vi.fn(async (_path: string, method = 'GET', body?: unknown) => {
    if (method === 'POST') { expect(JSON.parse(sessionStorage.getItem('farm:lab-external-pending:u:A') || '{}').body).toEqual(body); state = { ...state, enabled: true, version: 1 }; return { ...state, receipt_id: 'receipt', replayed: false } }
    return state
  })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '开启图片识别' }))
  expect(await screen.findByText('当前设置：开启')).toBeVisible()
  expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
  expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toBeNull()
})

it('服务暂不可用仍允许关闭，等待响应时不提前显示已关闭', async () => {
  let state = { ...connected, availability: 'UNAVAILABLE' as const, can_enable: false, enabled: true, version: 4 }
  const held = deferred<typeof state & { receipt_id: string; replayed: boolean }>()
  const request = vi.fn(async (_path: string, method = 'GET') => method === 'POST' ? held.promise : state)
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '关闭图片识别' }))
  expect(await screen.findByText('正在关闭，等待当前识别结束…')).toBeVisible()
  expect(screen.getByText('当前设置：开启')).toBeVisible()
  state = { ...state, enabled: false, version: 5 }
  await act(async () => held.resolve({ ...state, receipt_id: 'receipt', replayed: false }))
  expect(await screen.findByText('当前设置：关闭')).toBeVisible()
})

it('断网后核对未找到结果，可继续同一编号和内容', async () => {
  let state = { ...connected }, saved: unknown
  const posted: unknown[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: unknown) => {
    if (path.includes('/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '尚未找到', 404)
    if (method === 'POST') { posted.push(body); if (posted.length === 1) { saved = body; throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断') }; expect(body).toEqual(saved); state = { ...state, enabled: true, version: 1 }; return { ...state, receipt_id: 'receipt', replayed: false } }
    return state
  })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '开启图片识别' })); await screen.findByText(/原操作已保留/)
  fireEvent.click(screen.getByRole('button', { name: '核对原操作结果' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续本次设置' }))
  expect(await screen.findByText('当前设置：开启')).toBeVisible(); expect(posted).toHaveLength(2)
  expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toBeNull()
})

it('版本冲突保留失败请求，归档后才能读取新状态并重新设置', async () => {
  let state = { ...connected }
  const request = vi.fn(async (_path: string, method = 'GET') => { if (method === 'POST') { state = { ...state, enabled: true, version: 2 }; throw new FarmRequestError('VERSION_CONFLICT', '设置已有更新', 409) }; return state })
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '开启图片识别' }))
  fireEvent.click(await screen.findByRole('button', { name: '保留记录并重新设置' }))
  expect(await screen.findByText('当前设置：开启')).toBeVisible()
  expect(sessionStorage.getItem('farm:lab-external-pending:u:A')).toBeNull()
  expect(Object.keys(sessionStorage).some(key => key.startsWith('farm:lab-external-pending:u:A:rejected:'))).toBe(true)
  expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
})

it('无法保存本机原命令时不提交到服务器', async () => {
  const request = vi.fn(async (_path: string, _method = 'GET') => connected)
  render(<LabExternalSettings client={makeClient(request)} company="A" userId="u" onPendingChange={vi.fn()} />)
  const button = await screen.findByRole('button', { name: '开启图片识别' }), original = Storage.prototype.setItem
  const mocked = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) { if (key === 'farm:lab-external-pending:u:A') throw new Error('synthetic storage unavailable'); return original.call(this, key, value) })
  try { fireEvent.click(button); expect(await screen.findByText('本机无法保存本次设置，未提交。')).toBeVisible(); expect(request.mock.calls.every(([, method]) => method === 'GET')).toBe(true) } finally { mocked.mockRestore() }
})
