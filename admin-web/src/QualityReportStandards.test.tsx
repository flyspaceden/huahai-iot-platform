import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import QualityReportStandards from './QualityReportStandards'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { QualityOptions, ReportStandard } from './qualityReportTypes'

const flags = { can_read: false, can_generate: false, can_download: false, can_read_lab: false, can_edit_lab: false, can_read_standards: true, can_configure_standards: true }
const options: QualityOptions = { unit_options: [], batch_options: [], permissions: flags }
const original: ReportStandard = { standard_id: 'standard', version: 1, title: '已核标准原文', number: 'GB-编号', version_label: '原文版本', category: 'PRODUCT', official_url: 'https://example.org/standard', asset_id: null, effective_from: null, effective_until: null, status: 'DRAFT', clauses: [{ name: '项目甲', matrix: '鱼体', species_name: null, analyte_form: null, unit: 'mg/kg', method: null, lower: null, upper: '0.0100', page: 4, verified: false }], reason: '原版本原因', updated_at: '' }
const originalAsset = '10000000-0000-4000-8000-000000000001', replacementAsset = '20000000-0000-4000-8000-000000000002'
const attached: ReportStandard = { ...original, status: 'VERIFIED', asset_id: originalAsset, source_attachment: { asset_id: originalAsset, sha256: '11'.repeat(32), byte_size: 100, page_count: 4, content_type: 'application/pdf', index_version: 'STANDARD_PDF_PAGE_INDEX_V1' }, clauses: original.clauses.map(item => ({ ...item, verified: true })) }
function fixture(custom?: (path: string, method: string, body?: Record<string, unknown>) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const result = custom?.(path, method, body); if (result !== undefined) return result
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'owner' } }
    if (path.endsWith('/quality-report-options')) return options
    if (path.includes('/sync/receipts/')) return { standard_id: 'standard', version: 2, review_status: 'NONE' }
    if (method !== 'GET') return { standard_id: 'standard', version: Number(body?.expected_version || 0) + 1, review_status: 'NONE' }
    if (path.endsWith('/report-standards/standard')) return { standard: original, versions: [original], permissions: flags }
    return { items: [original], has_more: false, next_cursor: null, permissions: flags }
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
async function edit() { fireEvent.click(await screen.findByRole('button', { name: '查看条款' })); fireEvent.click(await screen.findByRole('button', { name: '编辑依据' })) }
it('更换 PDF 只在文件回执确认后更新草稿，重置核实状态且保存不回送冻结证据', async () => {
  const randomUUID = crypto.randomUUID.bind(crypto)
  vi.stubGlobal('crypto', { randomUUID, subtle: { digest: vi.fn().mockResolvedValue(new Uint8Array(32).buffer) } })
  const file = new File(['%PDF-test'], '更新原文.pdf', { type: 'application/pdf' })
  Object.defineProperty(file, 'arrayBuffer', { value: vi.fn().mockResolvedValue(new Uint8Array(file.size).buffer) })
  let wrongReceipt = true
  const h = fixture((path, method, body) => {
    if (path.endsWith('/report-standards/standard') && method === 'GET') return { standard: attached, versions: [attached], permissions: flags }
    if (path.endsWith('/upload-tickets')) return { asset_id: replacementAsset, upload_url: '/api/iot/farm/v1/organizations/A/media/' + replacementAsset + '/content', upload_method: 'PUT', upload_state: 'UPLOADED', client_asset_id: body!.client_asset_id, uploaded_by: 'owner', organization_id: 'A', content_type: file.type, byte_size: file.size, sha256: '00'.repeat(32) }
    if (path.endsWith('/complete')) return { asset_id: wrongReceipt ? originalAsset : replacementAsset, upload_state: 'VERIFIED', byte_size: file.size, sha256: '00'.repeat(32) }
  })
  h.client.upload = vi.fn()
  try {
    render(<QualityReportStandards userId="owner" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
    await edit()
    fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: '上传并校验' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('登记结果未确认')
    expect(screen.getByLabelText('依据状态')).toHaveValue('VERIFIED')
    wrongReceipt = false; fireEvent.click(screen.getByRole('button', { name: '用原文件重试' }))
    await waitFor(() => expect(screen.getByLabelText('依据状态')).toHaveValue('DRAFT'))
    expect(screen.getByLabelText('条款核实1')).toHaveValue('false')
    fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '换原件待核对' } })
    fireEvent.click(screen.getByRole('button', { name: '保存标准依据' }))
    await waitFor(() => expect(h.request.mock.calls.some(([path, method]) => path.endsWith('/report-standards/standard') && method === 'PUT')).toBe(true))
    const write = h.request.mock.calls.find(([path, method]) => path.endsWith('/report-standards/standard') && method === 'PUT')!
    expect(write[2]).toMatchObject({ asset_id: replacementAsset, status: 'DRAFT' })
    expect(write[2]).not.toHaveProperty('source_attachment')
    const completed = h.request.mock.calls.filter(([path]) => path.endsWith('/complete'))
    expect(completed[0][2]).toEqual(completed[1][2])
    expect(h.client.upload).not.toHaveBeenCalled()
  } finally { vi.unstubAllGlobals() }
})
it('标准历史只按冻结的原件编号打开，当前版不会替换旧文件', async () => {
  const latest: ReportStandard = { ...attached, version: 2, asset_id: replacementAsset, source_attachment: { ...attached.source_attachment!, asset_id: replacementAsset, page_count: 5 } }
  const h = fixture((path, method) => path.endsWith('/report-standards/standard') && method === 'GET' ? { standard: latest, versions: [latest, attached], permissions: flags } : undefined)
  h.client.mediaUrl = vi.fn().mockResolvedValue('blob:standard-old')
  render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看条款' }))
  expect(await screen.findByRole('button', { name: '查看标准 PDF（5 页）' })).toBeVisible()
  fireEvent.click(screen.getByText('历史版本'))
  fireEvent.click(screen.getByRole('button', { name: '查看标准 PDF（4 页）', hidden: true }))
  expect(await screen.findByTitle('GB-编号 第 1 版原件.pdf')).toHaveAttribute('src', 'blob:standard-old')
  expect(h.client.mediaUrl).toHaveBeenCalledWith('A', originalAsset, 'VIEW', expect.any(AbortSignal))
})
it('标准显式续存原PUT原小数，实际409后保稿按最新版本另行更正', async () => {
  sessionStorage.clear(); let writes = 0, conflicts = false
  const h = fixture((path, method) => { if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未见回执', 404); if (method === 'PUT') { if (++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '原回执丢失'); if (writes === 2) { conflicts = true; throw new FarmRequestError('VERSION_CONFLICT', '已有新版本', 409) } } if (conflicts && path.endsWith('/report-standards/standard')) return { standard: { ...original, version: 2 }, versions: [original], permissions: flags } })
  render(<QualityReportStandards userId="owner" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '保留原条款' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  fireEvent.click(await screen.findByRole('button', { name: '读取最新依据' })); await screen.findByText(/服务器第 2 版/); fireEvent.click(screen.getByRole('button', { name: '已核对，按当前草稿另行更正' })); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' }))
  await waitFor(() => expect(writes).toBe(3)); const calls = h.request.mock.calls.filter(([, method]) => method === 'PUT'); expect(calls[1][2]).toEqual(calls[0][2]); expect(calls[2][2]).toMatchObject({ expected_version: 2, clauses: original.clauses, reason: '保留原条款' }); expect(calls[2][2].client_command_id).not.toBe(calls[0][2].client_command_id)
  expect(JSON.parse(sessionStorage.getItem('farm:quality-rejected:owner:A')!)[0].command.body).toEqual(calls[0][2])
})
it('新增不预填国家阈值、实施日期或核实状态', async () => {
  const h = fixture(); render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  await screen.findByRole('button', { name: '查看条款' }); fireEvent.click(screen.getByRole('button', { name: '新增标准依据' })); fireEvent.click(screen.getByRole('button', { name: '增加对照条款' }))
  expect(screen.getByLabelText('下限1')).toHaveValue(''); expect(screen.getByLabelText('上限1')).toHaveValue(''); expect(screen.getByLabelText('起始有效日')).toHaveValue(''); expect(screen.getByLabelText('条款核实1')).toHaveValue('false'); expect(screen.getByLabelText('依据状态')).toHaveValue('DRAFT')
})
it('标准分类在服务端过滤分页，不把当前一页当全部类别', async () => {
  const h = fixture(); render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('标准类别'), { target: { value: 'PRODUCT' } })
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/report-standards?limit=20&offset=0&sort=number&category=PRODUCT', 'GET', undefined, expect.any(AbortSignal)))
})
it('维护现有依据保留精确小数、未知值和条款，独立配置且无需复核', async () => {
  const h = fixture(); render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  expect(screen.getByLabelText('维护原因')).toHaveValue(''); fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '核对原文' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' }))
  await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'PUT')).toBe(true))
  const body = h.request.mock.calls.find(([, method]) => method === 'PUT')![2]
  expect(body).toMatchObject({ expected_version: 1, clauses: original.clauses, effective_from: null, status: 'DRAFT', reason: '核对原文' }); expect(body).not.toHaveProperty('updated_at'); expect(body).not.toHaveProperty('standard_id'); expect(body).not.toHaveProperty('review_status')
})
it('网络未知保存只GET原UUID回执，不重发维护操作', async () => {
  let writes = 0
  const h = fixture((_, method) => { if (method === 'PUT' && ++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断') })
  render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '核对依据' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true)); const bodies = h.request.mock.calls.filter(([, method]) => method === 'PUT').map(([, , body]) => body); expect(bodies).toHaveLength(1); expect(h.request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + bodies[0].client_command_id, 'GET', undefined)
})
it('并发冲突保稿和最新条款，明确核对后才以新版本另行提交', async () => {
  let writes = 0, gets = 0
  const h = fixture((path, method) => {
    if (method === 'PUT' && ++writes === 1) throw new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409)
    if (path.endsWith('/report-standards/standard') && ++gets > 1) return { standard: { ...original, title: '别人维护的新标准', version: 2 }, versions: [original], permissions: flags }
  })
  render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('标准名称'), { target: { value: '我的草稿标准' } }); fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '重新核对' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' }))
  fireEvent.click(await screen.findByRole('button', { name: '读取最新依据' })); await screen.findByText(/别人维护的新标准/); expect(screen.getByLabelText('标准名称')).toHaveValue('我的草稿标准'); expect(screen.getByRole('button', { name: '保存标准依据' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '已核对，按当前草稿另行更正' })); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' }))
  await waitFor(() => expect(h.request.mock.calls.filter(([, method]) => method === 'PUT')).toHaveLength(2)); const bodies = h.request.mock.calls.filter(([, method]) => method === 'PUT').map(([, , body]) => body); expect(bodies[1]).toMatchObject({ expected_version: 2, title: '我的草稿标准' }); expect(bodies[1].client_command_id).not.toBe(bodies[0].client_command_id)
})
it('只读账号不能增加或编辑，未核实条款不显示为已符合', async () => {
  const h = fixture((path, method) => path.endsWith('/report-standards/standard') && method === 'GET' ? { standard: original, versions: [original], permissions: { ...flags, can_configure_standards: false } } : undefined)
  render(<QualityReportStandards client={h.client} company="A" options={{ ...options, permissions: { ...flags, can_configure_standards: false } }} onPendingChange={vi.fn()} />)
  expect(screen.queryByRole('button', { name: '新增标准依据' })).not.toBeInTheDocument(); fireEvent.click(await screen.findByRole('button', { name: '查看条款' })); await screen.findByRole('link', { name: '查看标准原文来源' }); expect(screen.queryByRole('button', { name: '编辑依据' })).not.toBeInTheDocument(); expect(screen.getByText(/待核实，原文第 4 页/)).toBeVisible()
})
it('水体条款明确选择规范指标，不按名称猜测或预填国家限值', async () => {
  const h = fixture(); render(<QualityReportStandards client={h.client} company="A" options={{ ...options, metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }] }} onPendingChange={vi.fn()} />)
  await screen.findByRole('button', { name: '查看条款' }); fireEvent.click(screen.getByRole('button', { name: '新增标准依据' })); fireEvent.click(screen.getByRole('button', { name: '增加对照条款' }))
  expect(screen.getByLabelText('监测指标1')).toHaveValue(''); expect(screen.getByRole('option', { name: '溶氧（mg/L）' })).toBeVisible()
  fireEvent.change(screen.getByLabelText('监测指标1'), { target: { value: '41206' } }); expect(screen.getByLabelText('上限1')).toHaveValue(''); expect(screen.getByLabelText('下限1')).toHaveValue('')
})
it.each([404, 403])('未知标准回执返回%s仍保原草稿和命令，不重发PUT', async status => {
  const h = fixture((path, method) => { if (method === 'PUT') throw new FarmRequestError('NETWORK_UNAVAILABLE', '中断'); if (path.includes('/sync/receipts/')) throw new FarmRequestError(status === 404 ? 'RESOURCE_NOT_FOUND' : 'SCOPE_FORBIDDEN', '暂不能核对', status) })
  render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit(); fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '核对原文' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' })); await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true))
  expect(h.request.mock.calls.filter(([, method]) => method === 'PUT')).toHaveLength(1); expect(screen.getByLabelText('维护原因')).toHaveValue('核对原文'); expect(screen.getByLabelText('维护原因')).toBeDisabled()
})
it('标准有效至含当天，允许同日生效结束，早于起始日才拒绝', async () => {
  const h = fixture(); render(<QualityReportStandards client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit(); fireEvent.change(screen.getByLabelText('起始有效日'), { target: { value: '2026-10-20' } }); fireEvent.change(screen.getByLabelText('有效至'), { target: { value: '2026-10-19' } }); fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '核实适用日期' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); expect(await screen.findByRole('alert')).toHaveTextContent('有效至不能早于起始有效日'); expect(h.request.mock.calls.some(([, method]) => method === 'PUT')).toBe(false)
  fireEvent.change(screen.getByLabelText('有效至'), { target: { value: '2026-10-20' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'PUT')).toBe(true)); expect(h.request.mock.calls.find(([, method]) => method === 'PUT')![2]).toMatchObject({ effective_from: '2026-10-20', effective_until: '2026-10-20' })
})
it('撤权后迟到的最新依据不得重新显示或借旧权限接受', async () => {
  let hold = false, release!: (value: unknown) => void; const held = new Promise(resolve => { release = resolve })
  const h = fixture((path, method) => { if (method === 'PUT') throw new FarmRequestError('VERSION_CONFLICT', '已有新版', 409); if (hold && path.endsWith('/report-standards/standard') && method === 'GET') return held })
  const props = { userId: 'owner', client: h.client, company: 'A', options, onPendingChange: vi.fn() }, view = render(<QualityReportStandards {...props} />); await edit(); fireEvent.change(screen.getByLabelText('维护原因'), { target: { value: '保留原稿' } }); fireEvent.click(screen.getByRole('button', { name: '保存标准依据' })); hold = true; fireEvent.click(await screen.findByRole('button', { name: '读取最新依据' })); view.rerender(<QualityReportStandards {...props} options={{ ...options, permissions: { ...flags, can_configure_standards: false } }} />)
  await act(async () => release({ standard: { ...original, version: 2, title: '迟到的服务器私密新版标准' }, versions: [original], permissions: flags })); expect(screen.queryByText(/迟到的服务器私密新版标准/)).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '已核对，按当前草稿另行更正' })).not.toBeInTheDocument()
})
