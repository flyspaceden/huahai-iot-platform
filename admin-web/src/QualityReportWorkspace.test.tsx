import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import QualityReportWorkspace, { matchesQualityReceipt } from './QualityReportWorkspace'
import { FarmRequestError } from './api/farm'
import FarmWorkspace from './FarmWorkspace'
import type { FarmClient } from './api/farm'
import { reportDetail, reportOptions } from './qualityReportTestFixtures'
import { openCompany } from './test/farmCompany'

beforeEach(() => { window.history.replaceState({}, '', '/'); localStorage.clear() })
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
it('权限刷新后用户明确继续同命令；实际422归档并恢复所选塘日期原稿', async () => {
  sessionStorage.clear(); let writes = 0
  const request = vi.fn(async (path: string, method = 'GET', _body?: unknown) => {
    if (path.endsWith('/quality-report-options')) return reportOptions
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'u' } }
    if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未见原回执', 404)
    if (method === 'POST') { if (++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '回执丢失'); throw new FarmRequestError('VALIDATION_FAILED', '请核对日期', 422) }
    if (path.includes('/quality-report-preview')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }
    return { items: [], has_more: false, next_cursor: null }
  }), client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportWorkspace client={client} company="A" userId="u" permissions={['reports.read', 'reports.generate']} view="reports" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '生成报告' })); fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await screen.findByRole('button', { name: '继续本次保存' })
  act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await waitFor(() => expect(screen.getByRole('button', { name: '继续本次保存' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '继续本次保存' }))
  fireEvent.click(await screen.findByRole('button', { name: '修改原稿' })); await waitFor(() => expect(screen.getByLabelText('生成报告塘口')).toBeEnabled())
  expect(screen.getByLabelText('生成报告塘口')).toHaveValue('pond'); expect(screen.getByLabelText('报告开始日期')).toHaveValue('2026-10-01'); expect(screen.getByLabelText('报告结束日期')).toHaveValue('2026-10-20')
  const bodies = request.mock.calls.filter(([, method]) => method === 'POST').map(([, , body]) => body); expect(bodies).toHaveLength(2); expect(bodies[1]).toEqual(bodies[0]); expect(JSON.parse(sessionStorage.getItem('farm:quality-rejected:u:A')!)[0].command.body).toEqual(bodies[0])
  expect(screen.queryByRole('button', { name: '继续本次保存' })).not.toBeInTheDocument()
})
function fixture(custom?: (path: string) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string) => {
    const result = custom?.(path); if (result !== undefined) return result
    if (path.endsWith('/quality-report-options')) return reportOptions
    if (path.endsWith('/quality-reports/report')) return reportDetail()
    return { items: [], has_more: false, next_cursor: null }
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
it('独立报告权限从专用完整目录选塘，不依赖生产或结构目录', async () => {
  const h = fixture()
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read', 'reports.generate']} view="reports" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  expect(await screen.findByRole('option', { name: '海湾基地 / 34号塘' })).toBeVisible()
  expect(h.request.mock.calls.every(([path]) => /quality-report/.test(path))).toBe(true)
})
it('同公司三视图职责分开，已访问页面切回保留所选塘与日期', async () => {
  const h = fixture(), props = { client: h.client, company: 'A', userId: 'u', permissions: ['reports.read', 'reports.generate', 'lab.read', 'report_standards.read'], onPendingChange: vi.fn(), onSource: vi.fn() }
  const view = render(<QualityReportWorkspace {...props} view="reports" />)
  await screen.findByRole('option', { name: '海湾基地 / 34号塘' }); fireEvent.change(screen.getByLabelText('报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告日期'), { target: { value: 'custom' } }); fireEvent.change(screen.getByLabelText('报告日期从'), { target: { value: '2026-10-01' } })
  view.rerender(<QualityReportWorkspace {...props} view="labDocuments" />); await screen.findByRole('heading', { name: '检测资料' }); expect(screen.queryByRole('heading', { name: '报告中心' })).not.toBeInTheDocument()
  view.rerender(<QualityReportWorkspace {...props} view="reports" />); expect(screen.getByLabelText('报告塘口')).toHaveValue('pond'); expect(screen.getByLabelText('报告日期从')).toHaveValue('2026-10-01')
})
it('必要目录不完整时明确失败，不当成无塘目录', async () => {
  const h = fixture(path => path.endsWith('/quality-report-options') ? { unit_options: [], permissions: {} } : undefined)
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read']} view="reports" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('资料未完整读取'); expect(screen.queryByLabelText('报告塘口')).not.toBeInTheDocument()
})
it('恶意或跨组织依据路径不能被当作可信原始接口', async () => {
  window.history.replaceState({}, '', '/?quality-report=report')
  const malicious = reportDetail(); malicious.version!.evidence[0] = { ...malicious.version!.evidence[0], can_open: true, path: 'https://outside.example/private' }
  const h = fixture(path => path.endsWith('/quality-reports/report') ? malicious : undefined), onSource = vi.fn()
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read']} view="reports" onPendingChange={vi.fn()} onSource={onSource} />)
  const summary = await screen.findByText('资料依据'); await act(async () => { const element = summary.closest('details')!; element.open = true; fireEvent(element, new Event('toggle')) }); fireEvent.click(screen.getByRole('button', { name: '查看原始依据' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('原始依据暂不能打开'); expect(onSource).not.toHaveBeenCalled()
})
it('撤权事件清除已显示报告，重新核验权限不保留旧摘要', async () => {
  window.history.replaceState({}, '', '/?quality-report=report'); let denied = false
  const h = fixture(path => path.endsWith('/quality-report-options') && denied ? { ...reportOptions, permissions: { ...reportOptions.permissions, can_read: false, can_generate: false } } : undefined)
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read']} view="reports" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  await screen.findByText('本区间已记录投喂，仍有资料待核对。'); denied = true; act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  await waitFor(() => expect(screen.queryByText('本区间已记录投喂，仍有资料待核对。')).not.toBeInTheDocument()); expect(screen.queryByRole('button', { name: '查看报告 PDF' })).not.toBeInTheDocument()
})

it('生产管理首次报告账号直接落到报告中心，三类权限各自显示入口', async () => {
  const calls: string[] = [], company = '10000000-0000-4000-8000-000000000001'
  const data = (value: unknown) => new Response(JSON.stringify({ data: value }), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    calls.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return data({ csrf_token: 'csrf' })
    if (path.includes('/me/companies?')) return data({ items: [{ organization_id: company, name: '报告公司' }], has_more: false, next_cursor: null })
    if (path.endsWith('/auth/company-context')) return data({ access_token: 'scoped' })
    if (path.endsWith('/bootstrap')) return data({ organization: { organization_id: company, name: '报告公司' }, member: { user_id: 'user', role_code: 'MEMBER', scope_mode: 'SCOPED', is_reviewer: false, permissions: ['reports.read', 'reports.generate', 'lab.edit'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/quality-report-options')) return data(reportOptions)
    return data({ items: [], next_cursor: null, has_more: false })
  }))
  render(<FarmWorkspace />);openCompany(company)
  expect(await screen.findByRole('heading', { name: '报告中心' })).toBeVisible(); expect(screen.getByRole('button', { name: '报告中心' })).toHaveAttribute('aria-current', 'page'); expect(screen.getByRole('button', { name: '检测资料' })).toBeVisible(); expect(screen.queryByRole('button', { name: '标准依据' })).not.toBeInTheDocument()
  expect(calls.some(path => /production\/events|overview-settings|photo-assignment-units/.test(path))).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '检测资料' })); await screen.findByRole('heading', { name: '检测资料' }); expect(new URLSearchParams(window.location.search).get('farm-section')).toBe('labDocuments')
})
it('未知结果遇权限刷新保留原UUID，只GET核对回执；404不重发、撤权不开放新写', async () => {
  let canGenerate = true, receiptReady = false
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET') => {
    if (path.endsWith('/quality-report-options')) return { ...reportOptions, permissions: { ...reportOptions.permissions, can_generate: canGenerate } }
    if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '请求中断')
    if (path.includes('/sync/receipts/')) { if (!receiptReady) throw new FarmRequestError('RESOURCE_NOT_FOUND', '回执未找到', 404); return { report_id: 'report', job_id: 'job', status: 'PENDING', replayed: true } }
    if (path.endsWith('/quality-reports/report')) return reportDetail()
    if (path.includes('/quality-report-preview')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }
    return { items: [], has_more: false, next_cursor: null }
  })
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient, pending = vi.fn()
  const view = render(<QualityReportWorkspace client={client} company="A" userId="u" permissions={['reports.read', 'reports.generate']} view="reports" onPendingChange={pending} onSource={vi.fn()} />)
  await screen.findByRole('option', { name: '海湾基地 / 34号塘' }); fireEvent.click(screen.getByRole('button', { name: '生成报告' })); fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await screen.findByRole('button', { name: '核对原操作结果' })
  const body = structuredClone(request.mock.calls.find(([, method]) => method === 'POST')![2])
  canGenerate = false; view.rerender(<QualityReportWorkspace client={client} company="A" userId="u" permissions={['reports.read']} view="reports" onPendingChange={pending} onSource={vi.fn()} />)
  expect(await screen.findByLabelText('待确认的原操作')).toBeVisible(); await waitFor(() => expect(screen.getByRole('button', { name: '核对原操作结果' })).toBeDisabled()); expect(screen.queryByRole('button', { name: '生成报告' })).not.toBeInTheDocument()
  canGenerate = true; act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await waitFor(() => expect(screen.getByRole('button', { name: '核对原操作结果' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '核对原操作结果' })); expect(await screen.findByRole('alert')).toHaveTextContent('原操作仍保留')
  expect(request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + body.client_command_id, 'GET', undefined, expect.any(AbortSignal)); expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1); expect(pending).toHaveBeenLastCalledWith(true)
  receiptReady = true; fireEvent.click(screen.getByRole('button', { name: '核对原操作结果' })); await screen.findByText('原操作已保存，请查看最新资料。'); expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1); expect(request.mock.calls.find(([, method]) => method === 'POST')![2]).toEqual(body)
})
it('换账号或公司不恢复另一身份的未决原命令', async () => {
  const h = fixture(path => { if (path.includes('/quality-report-preview')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }; return undefined })
  const originalRequest = h.request.getMockImplementation()!
  h.request.mockImplementation(async (path: string, method = 'GET', body?: unknown, signal?: AbortSignal) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '请求中断'); return originalRequest(path, method, body, signal) })
  const props = { client: h.client, company: 'A', userId: 'u', permissions: ['reports.read', 'reports.generate'], view: 'reports' as const, onPendingChange: vi.fn(), onSource: vi.fn() }
  const view = render(<QualityReportWorkspace {...props} />); await screen.findByLabelText('报告塘口'); fireEvent.click(screen.getByRole('button', { name: '生成报告' })); fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await screen.findByRole('button', { name: '核对原操作结果' })
  view.rerender(<QualityReportWorkspace {...props} company="B" userId="other" />); await waitFor(() => expect(h.request.mock.calls.some(([path]) => path === '/organizations/B/quality-report-options')).toBe(true))
  expect(screen.queryByLabelText('待确认的原操作')).not.toBeInTheDocument(); expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(false); expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
})
it('资料和标准回执必须匹配原对象、预期版本及免复核状态', () => {
  const lab = { kind: 'LAB' as const, path: '/organizations/A/lab-documents/doc/versions', body: { client_command_id: 'cmd', expected_version: 2 } }
  expect(matchesQualityReceipt(lab, { document_id: 'doc', version: 3, current_version: 3, review_status: 'NONE' })).toBe(true)
  expect(matchesQualityReceipt(lab, { document_id: 'other', version: 3, current_version: 3, review_status: 'NONE' })).toBe(false)
  const standard = { kind: 'STANDARD' as const, path: '/organizations/A/report-standards/standard', body: { client_command_id: 'cmd', expected_version: 1 } }
  expect(matchesQualityReceipt(standard, { standard_id: 'standard', version: 2, review_status: 'NONE' })).toBe(true)
  expect(matchesQualityReceipt(standard, { standard_id: 'standard', version: 1, review_status: 'NONE' })).toBe(false)
  expect(matchesQualityReceipt(standard, { standard_id: 'standard', version: 2, review_status: 'PENDING' })).toBe(false)
})
it('报告机构依据固定打开所引历史版本，不导航到当前资料', async () => {
  window.history.replaceState({}, '', '/?quality-report=report')
  const detail = reportDetail(); detail.version!.evidence[0] = { ...detail.version!.evidence[0], kind: 'LAB', source_id: 'doc', source_version: 1, can_open: true, path: '/lab-documents/doc/versions/1' }
  const h = fixture(path => {
    if (path.endsWith('/quality-reports/report')) return detail
    if (path.endsWith('/lab-documents/doc/versions/1')) return { can_open_original: true, is_historical: true, permissions: { ...reportOptions.permissions, can_edit_lab: false }, document: { document_id: 'doc', current_version: 3 }, version: { document_id: 'doc', version: 1, asset_id: 'old-original', title: '报告引用的旧原件', results: [], sample: { institution: null, report_number: null, sample_number: null, sample_matrix: null, species_name: null, sampled_at: null, sample_date: null, report_date: null, sampling_location: null } } }
  }), onSource = vi.fn()
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read', 'lab.read']} view="reports" onPendingChange={vi.fn()} onSource={onSource} />)
  const summary = await screen.findByText('资料依据'); await act(async () => { const element = summary.closest('details')!; element.open = true; fireEvent(element, new Event('toggle')) }); fireEvent.click(screen.getByRole('button', { name: '查看原始依据' }))
  await screen.findByRole('heading', { name: '报告引用的旧原件' }); expect(h.request).toHaveBeenCalledWith('/organizations/A/lab-documents/doc/versions/1', 'GET', undefined, expect.any(AbortSignal)); expect(h.request.mock.calls.some(([path]) => path === '/organizations/A/lab-documents/doc')).toBe(false); expect(onSource).not.toHaveBeenCalled(); expect(screen.queryByRole('button', { name: '更正资料' })).not.toBeInTheDocument()
})
it('未决LAB原件遇权限刷新保留文件ID和用户草稿，恢复后只核原上传再明确保存资料', async () => {
  const randomUUID = crypto.randomUUID.bind(crypto); vi.stubGlobal('crypto', { randomUUID, subtle: { digest: vi.fn().mockResolvedValue(new Uint8Array(32).buffer) } })
  const asset = '10000000-0000-4000-8000-000000000001', sha = '00'.repeat(32), local = new File(['%PDF-test'], '机构原件.pdf', { type: 'application/pdf' }); Object.defineProperty(local, 'arrayBuffer', { value: async () => new Uint8Array(local.size).buffer })
  let canEdit = true, verified = false, metadata: Record<string, unknown> = {}, completeId = ''
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (path.endsWith('/quality-report-options')) return { ...reportOptions, unit_options: reportOptions.unit_options.map(unit => ({ ...unit, can_edit_lab: canEdit })), permissions: { ...reportOptions.permissions, can_edit_lab: canEdit } }
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'actor' } }
    if (path.endsWith('/upload-tickets')) { metadata = body!; return { asset_id: asset, upload_url: '/api/iot/farm/v1/organizations/A/media/' + asset + '/content', upload_method: 'PUT', upload_state: verified ? 'VERIFIED' : 'PENDING', client_asset_id: body!.client_asset_id, organization_id: 'A', uploaded_by: 'actor', content_type: local.type, byte_size: local.size, sha256: sha } }
    if (path.endsWith('/complete')) { verified = true; completeId = String(body!.client_command_id); throw new FarmRequestError('NETWORK_UNAVAILABLE', '完成回执未收到') }
    if (path.includes('/sync/receipts/')) return { asset_id: asset, upload_state: 'VERIFIED', byte_size: local.size, sha256: sha }
    if (path.endsWith('/lab-documents') && method === 'POST') return { ...(body?.schema_version === 2 ? { schema_version: 2 } : {}), document_id: 'doc', version: 1, current_version: 1, review_status: 'NONE' }
    return { items: [], has_more: false, next_cursor: null }
  }), upload = vi.fn().mockResolvedValue({}), client = { request, upload, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportWorkspace client={client} company="A" userId="actor" permissions={['lab.read', 'lab.edit']} view="labDocuments" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '上传检测资料' })); fireEvent.change(screen.getByLabelText('多样本资料名称'), { target: { value: '我的检测草稿' } }); fireEvent.change(screen.getByLabelText('样本归属'), { target: { value: 'UNIT:pond' } }); fireEvent.change(screen.getByLabelText('报告编号'), { target: { value: '原编号' } }); fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [local] } }); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await screen.findByRole('button', { name: '核对原上传' })
  const originalMetadata = structuredClone(metadata); canEdit = false; act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await waitFor(() => expect(screen.getByRole('button', { name: '核对原上传' })).toBeDisabled()); expect(screen.getByLabelText('多样本资料名称')).toHaveValue('我的检测草稿'); expect(screen.getByLabelText('报告编号')).toHaveValue('原编号')
  canEdit = true; fireEvent.click(screen.getByRole('button', { name: '重新读取权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '核对原上传' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '核对原上传' })); await screen.findByText('已选原件：机构原件.pdf'); expect(metadata).toEqual(originalMetadata); expect(request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + completeId, 'GET', undefined, expect.any(AbortSignal)); expect(upload).toHaveBeenCalledOnce(); expect(request.mock.calls.filter(([path]) => path.endsWith('/complete'))).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: '保存并引用' })); await waitFor(() => expect(request.mock.calls.some(([path, method]) => path.endsWith('/lab-documents') && method === 'POST')).toBe(true)); expect(request.mock.calls.find(([path, method]) => path.endsWith('/lab-documents') && method === 'POST')![2]).toMatchObject({ schema_version: 2, title: '我的检测草稿', samples: [{ sample: { report_number: '原编号' } }], asset_id: asset })
})
it('续存冲突读取的服务器最新资料在权限刷新时清除，只保用户原请求', async () => {
  sessionStorage.clear(); let writes = 0, allowed = true
  const request = vi.fn(async (path: string, method = 'GET') => {
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'u' } }
    if (path.endsWith('/quality-report-options')) return { ...reportOptions, permissions: { ...reportOptions.permissions, can_generate: allowed } }
    if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '原回执未见', 404)
    if (method === 'POST') { if (++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '原回执丢失'); throw new FarmRequestError('VERSION_CONFLICT', '时区版本已变化', 409) }
    if (path.includes('/quality-report-preview')) return { available: true, counts: { production_records: 0, photos: 0, lab_documents: 0, valid_samples: null }, issues: [], data_cutoff_at: '' }
    return { items: [], has_more: false, next_cursor: null }
  }), client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<QualityReportWorkspace client={client} company="A" userId="u" permissions={['reports.read', 'reports.generate']} view="reports" onPendingChange={vi.fn()} onSource={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '生成报告' })); fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } }); fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } }); fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '开始生成' })); await screen.findByRole('button', { name: '继续本次保存' }); act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  await waitFor(() => expect(screen.getByRole('button', { name: '继续本次保存' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '继续本次保存' })); fireEvent.click(await screen.findByRole('button', { name: '读取最新资料' })); await screen.findByText('北京时间')
  allowed = false; act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await waitFor(() => expect(screen.queryByText('北京时间')).not.toBeInTheDocument()); expect(screen.getByRole('button', { name: '读取最新资料' })).toBeDisabled(); expect(writes).toBe(2)
})

it('报告首次POST前保存原编号，重开后可先浏览其它报告再核对同一回执', async () => {
  let mayGenerate = true
  const key = 'farm:pending-report:v1:u:A'
  const request = vi.fn(async (path: string, method = 'GET', body?: unknown) => {
    if (path.endsWith('/quality-report-options')) return { ...reportOptions, permissions: { ...reportOptions.permissions, can_generate: mayGenerate } }
    if (path.includes('/sync/receipts/')) return { report_id: 'report', job_id: 'job', status: 'PENDING', replayed: true }
    if (method === 'POST') {
      expect(JSON.parse(localStorage.getItem(key)!).body).toEqual(body)
      throw new FarmRequestError('NETWORK_UNAVAILABLE', '请求中断')
    }
    if (path.endsWith('/quality-reports/report')) return reportDetail()
    return { items: [], has_more: false, next_cursor: null }
  })
  const client = { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  const onPendingChange = vi.fn(), props = { client, company: 'A', userId: 'u', onPendingChange, onSource: vi.fn(), view: 'reports' as const, permissions: ['reports.read', 'reports.generate'] }
  const first = render(<QualityReportWorkspace {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '生成报告' }))
  fireEvent.change(screen.getByLabelText('生成报告塘口'), { target: { value: 'pond' } })
  fireEvent.change(screen.getByLabelText('报告开始日期'), { target: { value: '2026-10-01' } })
  fireEvent.change(screen.getByLabelText('报告结束日期'), { target: { value: '2026-10-20' } })
  fireEvent.click(screen.getByRole('button', { name: '开始生成' }))
  fireEvent.click(await screen.findByRole('button', { name: '稍后处理' }))
  const original = JSON.parse(localStorage.getItem(key)!).body
  await waitFor(() => expect(onPendingChange).toHaveBeenLastCalledWith(false))
  fireEvent.click(screen.getByRole('button', { name: '批次报告' }))
  await waitFor(() => expect(request.mock.calls.some(([path]) => path.includes('report_type=BATCH'))).toBe(true))
  first.unmount()

  mayGenerate = false
  const other = render(<QualityReportWorkspace {...props} company="B" permissions={['reports.read']} />)
  await screen.findByRole('heading', { name: '报告中心' })
  expect(screen.queryByRole('button', { name: '处理原请求' })).not.toBeInTheDocument()
  other.rerender(<QualityReportWorkspace {...props} permissions={['reports.read']} />)
  fireEvent.click(await screen.findByRole('button', { name: '处理原请求' }))
  expect(screen.getByRole('button', { name: '核对原操作结果' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
  expect(await screen.findByRole('button', { name: '批次报告' })).toBeEnabled()
  expect(JSON.parse(localStorage.getItem(key)!).body).toEqual(original)

  mayGenerate = true
  other.rerender(<QualityReportWorkspace {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '处理原请求' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '核对原操作结果' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '核对原操作结果' }))
  await screen.findByText('原操作已保存，请查看最新资料。')
  expect(request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1)
  expect(request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + original.client_command_id, 'GET', undefined, expect.any(AbortSignal))
  expect(localStorage.getItem(key)).toBeNull()
})

it('报告引用冻结生产版本，版本路径不匹配时不打开当前记录', async () => {
  window.history.replaceState({}, '', '/?quality-report=report')
  const detail = reportDetail(), id = '00000000-0000-4000-8000-000000000001', revision = '00000000-0000-4000-8000-000000000002'
  const path = '/records/' + id + '?revision_id=' + revision
  detail.version!.evidence = [
    { id: 'pinned', kind: 'PRODUCTION', source_id: id, revision_id: revision, path, label: '原投喂', can_open: true },
    { id: 'mismatch', kind: 'INVENTORY', source_id: id, revision_id: id, path, label: '原领料', can_open: true },
  ]
  const h = fixture(path => path.endsWith('/quality-reports/report') ? detail : undefined), onSource = vi.fn()
  render(<QualityReportWorkspace client={h.client} company="A" userId="u" permissions={['reports.read']} view="reports" onPendingChange={vi.fn()} onSource={onSource} />)
  const summary = await screen.findByText('资料依据'); const section = summary.closest('details')!
  await act(async () => { section.open = true; fireEvent(section, new Event('toggle')) })
  const buttons = screen.getAllByRole('button', { name: '查看原始依据' })
  fireEvent.click(buttons[0]); fireEvent.click(buttons[1])
  expect(onSource).toHaveBeenCalledExactlyOnceWith(path, '原投喂')
  expect(await screen.findByRole('alert')).toHaveTextContent('原始依据暂不能打开')
})
