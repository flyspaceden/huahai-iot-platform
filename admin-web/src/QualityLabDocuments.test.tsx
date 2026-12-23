import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import QualityLabDocuments, { QualityLabHistorical } from './QualityLabDocuments'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { LabDetail, QualityOptions } from './qualityReportTypes'

vi.mock('./FarmFiles', () => ({ default: ({ purpose, disabled, onUploaded }: { purpose: string; disabled: boolean; onUploaded: (value: unknown) => void }) => <button type="button" disabled={disabled} data-purpose={purpose} onClick={() => onUploaded({ asset_id: 'new-asset', name: '机构原件.pdf', content_type: 'application/pdf' })}>选择合成检测原件</button> }))
const flags = { can_read: false, can_generate: false, can_download: false, can_read_lab: false, can_edit_lab: true, can_read_standards: false, can_configure_standards: false }
const options: QualityOptions = { unit_options: [{ unit_id: 'pond', can_generate: true, can_edit_lab: true, station_id: 'base', code: '34', name: '34号塘', base_name: '海湾基地', business_timezone: 'Asia/Shanghai', timezone_version: 1 }], batch_options: [], permissions: flags }
const original: LabDetail = { can_open_original: true, document: { document_id: 'doc', unit_id: 'pond', batch_id: null, current_version: 1, status: 'ACTIVE', updated_at: '' }, version: { document_id: 'doc', version: 1, asset_id: 'asset', title: '药残检测原件', unit_id: 'pond', batch_id: null, sample: { institution: '检测机构', report_number: null, sample_number: null, sample_matrix: null, species_name: null, sampled_at: '2026-10-20T00:01:02.123456Z', sample_date: null, report_date: null, sampling_location: null }, results: [{ name: '药残项目', raw_result: '未检出', qualifier: 'NOT_DETECTED', value: null, unit: 'mg/kg', method: null, lod: '0.005', loq: null, page: 2, analyte_form: null }], status: 'ACTIVE', reason: '原始上传', created_at: '', created_by: 'user', institution_verified: false }, permissions: flags }
function fixture(custom?: (path: string, method: string, body: Record<string, unknown> | undefined) => unknown) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const result = custom?.(path, method, body); if (result !== undefined) return result
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'user' } }
    if (path.endsWith('/quality-report-options')) return options
    if (path.includes('/sync/receipts/')) return { document_id: 'doc', version: 2, current_version: 2, review_status: 'NONE' }
    if (method === 'POST') return { ...(body?.schema_version === 2 ? { schema_version: 2 } : {}), document_id: body?.expected_version ? 'doc' : 'new-doc', version: Number(body?.expected_version || 0) + 1, current_version: Number(body?.expected_version || 0) + 1, review_status: 'NONE' }
    if (path.endsWith('/lab-documents/doc')) return original
    return { items: [{ ...original.document, title: original.version.title }], has_more: false, next_cursor: null }
  })
  const mediaUrl = vi.fn().mockResolvedValue('blob:lab')
  return { request, mediaUrl, client: { request, mediaUrl, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
async function edit() { fireEvent.click(await screen.findByRole('button', { name: '查看资料' })); fireEvent.click(await screen.findByRole('button', { name: '更正资料' })); await waitFor(() => expect(screen.getByLabelText('资料名称')).toBeEnabled()) }
it('显式继续资料更正保原UUID微秒小数；实际422归档后保稿恢复编辑', async () => {
  sessionStorage.clear(); let writes = 0
  const h = fixture((path, method) => { if (path.includes('/sync/receipts/')) throw new FarmRequestError('RESOURCE_NOT_FOUND', '未见原回执', 404); if (method === 'POST') { if (++writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '回执丢失'); throw new FarmRequestError('VALIDATION_FAILED', '请核对项目', 422) } })
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '保留准确来源' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); fireEvent.click(await screen.findByRole('button', { name: '继续本次保存' }))
  await waitFor(() => expect(screen.getByLabelText('更正原因')).toBeEnabled())
  const calls = h.request.mock.calls.filter(([, method]) => method === 'POST'); expect(calls).toHaveLength(2); expect(calls[1][2]).toEqual(calls[0][2]); expect(calls[1][2]).toMatchObject({ sample: original.version.sample, results: original.version.results }); expect(screen.getByLabelText('更正原因')).toHaveValue('保留准确来源')
  expect(JSON.parse(sessionStorage.getItem('farm:quality-rejected:user:A')!)[0].command.body).toEqual(calls[0][2])
})
it('仅资料编辑权限也可读必要字段和原件，不开放生产或通用文件资料', async () => {
  const h = fixture(); render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看资料' })); fireEvent.click(await screen.findByRole('button', { name: '查看原件' }))
  await screen.findByTitle('药残检测原件'); expect(h.mediaUrl).toHaveBeenCalledWith('A', 'asset', 'VIEW', expect.any(AbortSignal))
  expect(h.request.mock.calls.every(([path]) => path.includes('/lab-documents'))).toBe(true)
})
it('只选塘和原件即可直接引用，不填猜测采样时间或增加复核门禁', async () => {
  const h = fixture(); render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '上传检测资料' })); expect(screen.getByText('上传后将直接引用到各样本所选塘口／批次的养殖报告中（地块样本不进养殖报告）。')).toBeVisible()
  fireEvent.change(screen.getByLabelText('样本归属'), { target: { value: 'UNIT:pond' } }); fireEvent.click(screen.getByRole('button', { name: '选择合成检测原件' })); expect(screen.getByRole('button', { name: '选择合成检测原件' })).toHaveAttribute('data-purpose', 'LAB_REPORT')
  fireEvent.click(screen.getByRole('button', { name: '保存并引用' })); await waitFor(() => expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1))
  const body = h.request.mock.calls.find(([, method]) => method === 'POST')![2]
  expect(body).toMatchObject({ schema_version: 2, expected_version: 0, asset_id: 'new-asset', title: '机构原件', samples: [{ unit_id: 'pond', batch_id: null, sample: { sampled_at: null, sample_date: null }, results: [], dirty_paths: [] }] }); expect(body).not.toHaveProperty('review_status')
  for (const key of ['category', 'scope_level', 'station_ids', 'unit_ids', 'valid_until']) expect(body).not.toHaveProperty(key)
})
it('已存在的未检出限定符、检出限与精确时间在仅改名称时逐字保留', async () => {
  const h = fixture(); render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('资料名称'), { target: { value: '更正名称' } }); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '更正标题' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' }))
  await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(true))
  const body = h.request.mock.calls.find(([, method]) => method === 'POST')![2]
  expect(body).toMatchObject({ expected_version: 1, title: '更正名称', sample: original.version.sample, results: original.version.results })
})
it('明确仅知日期时只发日期，不补零点且清除原精确时间', async () => {
  const h = fixture(); render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('采样时间依据'), { target: { value: 'DATE' } }); fireEvent.change(screen.getByLabelText('采样日期'), { target: { value: '2026-10-19' } }); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '只能确认日期' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' }))
  await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(true)); expect(h.request.mock.calls.find(([, method]) => method === 'POST')![2]).toMatchObject({ sample: { sampled_at: null, sample_date: '2026-10-19' } })
})
it('断网后只GET原UUID回执，不重复提交资料', async () => {
  let attempts = 0
  const h = fixture((_, method) => { if (method === 'POST' && ++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断') })
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '更正机构信息' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' }))
  await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true)); const writes = h.request.mock.calls.filter(([, method]) => method === 'POST'); expect(writes).toHaveLength(1); expect(h.request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + writes[0][2].client_command_id, 'GET', undefined)
})
it('409不静默覆盖，重读后保留草稿，明确核对才使用新CAS和新UUID', async () => {
  let attempts = 0, gets = 0
  const h = fixture((path, method) => {
    if (method === 'POST' && ++attempts === 1) throw new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409)
    if (path.endsWith('/lab-documents/doc') && method === 'GET' && ++gets > 1) return { ...original, document: { ...original.document, current_version: 2 }, version: { ...original.version, version: 2, title: '其他人更正后的名称' } }
  })
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit()
  fireEvent.change(screen.getByLabelText('资料名称'), { target: { value: '我的草稿' } }); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '核对资料' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' }))
  fireEvent.click(await screen.findByRole('button', { name: '读取最新资料' })); await screen.findByText('其他人更正后的名称'); expect(screen.getByLabelText('资料名称')).toHaveValue('我的草稿'); expect(screen.getByRole('button', { name: '保存更正' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '已核对，按当前草稿另行更正' })); fireEvent.click(screen.getByRole('button', { name: '保存更正' }))
  await waitFor(() => expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(2)); const writes = h.request.mock.calls.filter(([, method]) => method === 'POST'); expect(writes[1][2]).toMatchObject({ expected_version: 2, title: '我的草稿' }); expect(writes[1][2].client_command_id).not.toBe(writes[0][2].client_command_id)
})
it('只查看权限不出现上传、更正或停用操作', async () => {
  const h = fixture((path, method) => path.endsWith('/lab-documents/doc') && method === 'GET' ? { ...original, permissions: { ...flags, can_read_lab: true, can_edit_lab: false } } : undefined)
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={{ ...options, permissions: { ...flags, can_read_lab: true, can_edit_lab: false } }} onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看资料' })); await screen.findByRole('button', { name: '查看原件' }); expect(screen.queryByRole('button', { name: '上传检测资料' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '更正资料' })).not.toBeInTheDocument()
})
it.each([404, 403])('未知资料回执返回%s保留完整草稿，不依据未找到重发写入', async status => {
  const h = fixture((path, method) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '中断'); if (path.includes('/sync/receipts/')) throw new FarmRequestError(status === 404 ? 'RESOURCE_NOT_FOUND' : 'SCOPE_FORBIDDEN', '暂不能核对', status) })
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit(); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '核对原件' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); fireEvent.click(await screen.findByRole('button', { name: '核对原操作结果' })); await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true))
  expect(h.request.mock.calls.filter(([, method]) => method === 'POST')).toHaveLength(1); expect(screen.getByLabelText('更正原因')).toHaveValue('核对原件'); expect(screen.getByLabelText('更正原因')).toBeDisabled()
})
it('历史引用只打开指定版本原件，不跳当前替换文件或提供编辑', async () => {
  const h = fixture((path, method) => path.endsWith('/lab-documents/doc/versions/1') && method === 'GET' ? { ...original, document: { ...original.document, current_version: 3 }, version: { ...original.version, asset_id: 'old-asset', title: '原报告引用资料' }, can_open_original: true, is_historical: true, permissions: { ...flags, can_edit_lab: false } } : undefined)
  render(<QualityLabHistorical client={h.client} company="A" documentId="doc" version={1} onClose={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看原件' })); await screen.findByTitle('原报告引用资料'); expect(h.mediaUrl).toHaveBeenCalledWith('A', 'old-asset', 'VIEW', expect.any(AbortSignal)); expect(h.request.mock.calls.every(([path]) => path.endsWith('/lab-documents/doc/versions/1'))).toBe(true); expect(screen.queryByRole('button', { name: '更正资料' })).not.toBeInTheDocument()
})
it('原件入口只用服务端can_open_original，不凭编辑功能推定历史读取范围', async () => {
  const h = fixture((path, method) => path.endsWith('/lab-documents/doc/versions/1') && method === 'GET' ? { ...original, can_open_original: false, is_historical: true } : undefined)
  render(<QualityLabHistorical client={h.client} company="A" documentId="doc" version={1} onClose={vi.fn()} />)
  await screen.findByRole('heading', { name: '药残检测原件' }); expect(screen.queryByRole('button', { name: '查看原件' })).not.toBeInTheDocument(); expect(h.mediaUrl).not.toHaveBeenCalled()
})
it('基地共享只读塘列入资料筛选，上传对象只列明确可编辑的塘', async () => {
  const h = fixture(), readOnly = { ...options.unit_options[0], unit_id: 'read-only', name: '35号塘', can_generate: false, can_edit_lab: false }
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={{ ...options, unit_options: [...options.unit_options, readOnly] }} onPendingChange={vi.fn()} />)
  await screen.findByRole('button', { name: '查看资料' }); expect(within(screen.getByLabelText('检测资料塘口或地块')).getByRole('option', { name: '海湾基地 / 35号塘' })).toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '上传检测资料' })); expect(within(screen.getByLabelText('样本归属')).queryByRole('option', { name: '海湾基地 / 35号塘' })).not.toBeInTheDocument()
})
it('具全局资料编辑功能仍按目标级can_edit_lab隐藏只读塘资料更正', async () => {
  const h = fixture((path, method) => path.endsWith('/lab-documents/doc') && method === 'GET' ? { ...original, can_open_original: true, permissions: { ...flags, can_read_lab: true, can_edit_lab: false } } : undefined)
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看资料' })); await screen.findByRole('button', { name: '查看原件' }); expect(screen.queryByRole('button', { name: '更正资料' })).not.toBeInTheDocument()
})
it.each(['UNIT_UNKNOWN', 'BATCH_MULTI'])('采样准确时刻%s不默认为UTC，必须明确选时区后才提交', async mode => {
  const h = fixture(), scoped = mode === 'UNIT_UNKNOWN' ? { ...options, unit_options: [{ ...options.unit_options[0], business_timezone: null }] } : { ...options, unit_options: [...options.unit_options, { ...options.unit_options[0], unit_id: 'other', station_id: 'other-base', business_timezone: 'America/New_York' }], batch_options: [{ batch_id: 'batch', batch_code: '待核来源批次', species_name: null, status: 'ACTIVE', unit_ids: ['pond', 'other'], start_date: null, end_date: null, business_timezone: null, can_edit_lab: true, can_generate: false }] }
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={scoped} onPendingChange={vi.fn()} />); fireEvent.click(screen.getByRole('button', { name: '上传检测资料' })); fireEvent.change(screen.getByLabelText('样本归属'), { target: { value: mode === 'UNIT_UNKNOWN' ? 'UNIT:pond' : 'BATCH:batch' } })
  fireEvent.click(screen.getByRole('button', { name: '选择合成检测原件' })); fireEvent.change(screen.getByLabelText('样本采样时间依据'), { target: { value: 'TIME' } }); fireEvent.change(screen.getByLabelText('准确采样时刻'), { target: { value: '2026-10-20T08:00' } }); expect(screen.getByLabelText('采样时区')).toHaveValue(''); expect(screen.getByRole('option', { name: '北京时间' })).toBeInTheDocument(); fireEvent.click(screen.getByRole('button', { name: '保存并引用' })); expect((await screen.findAllByRole('alert')).some(node => node.textContent?.includes('请明确选择采样时区'))).toBe(true); expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  fireEvent.change(screen.getByLabelText('采样时区'), { target: { value: 'UTC' } }); fireEvent.click(screen.getByRole('button', { name: '保存并引用' })); await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(true)); const body = h.request.mock.calls.find(([, method]) => method === 'POST')![2]; expect(body.samples[0].sample.sampled_at).toMatch(/^2026-10-20T08:00:00/); expect(body.samples[0].sample.sample_date).toBeNull()
})
it('旧准确时刻在基地时区缺失时仍原样保留，不因显示UTC而改写', async () => {
  const h = fixture(), scoped = { ...options, unit_options: [{ ...options.unit_options[0], business_timezone: null }] }
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={scoped} onPendingChange={vi.fn()} />); await edit(); expect(screen.getByLabelText('采样时区')).toHaveValue(''); fireEvent.change(screen.getByLabelText('资料名称'), { target: { value: '只更正标题' } }); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '核对名称' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'POST')).toBe(true)); expect(h.request.mock.calls.find(([, method]) => method === 'POST')![2].sample.sampled_at).toBe(original.version.sample.sampled_at)
})
it.each(['RETAIN', 'REASSIGN'])('旧批次缺当前chooser仍按新详情授权%s，更正不借目录缺失推无权', async mode => {
  const oldBatch = 'cancelled', saved: unknown[] = [], snapshot = { ...original, document: { ...original.document, unit_id: null, batch_id: oldBatch }, version: { ...original.version, unit_id: null, batch_id: oldBatch } }
  const h = fixture((path, method, body) => { if (path.endsWith('/lab-documents/doc') && method === 'GET') return snapshot; if (method === 'POST') saved.push(body) })
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); await edit(); expect(screen.getByLabelText('所属批次')).toHaveValue(oldBatch); expect(screen.getByRole('option', { name: '保留原批次关联（待核）' })).toBeInTheDocument(); if (mode === 'RETAIN') fireEvent.change(screen.getByLabelText('资料状态'), { target: { value: 'INACTIVE' } }); else { fireEvent.change(screen.getByLabelText('关联对象'), { target: { value: 'UNIT' } }); fireEvent.change(screen.getByLabelText('所属塘口或地块'), { target: { value: 'pond' } }) } fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '原批次关联需核对，先停用' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); await waitFor(() => expect(saved).toHaveLength(1)); expect(saved[0]).toMatchObject(mode === 'RETAIN' ? { batch_id: oldBatch, unit_id: null, status: 'INACTIVE' } : { batch_id: null, unit_id: 'pond', status: 'ACTIVE' })
})

it.each(['current', 'historical'])('资料%s按独立列保留原文与登记单位，不把8µg/kg拼成双份', async mode => {
  const version = { ...original.version, results: [{ ...original.version.results[0], raw_result: '8 µg/kg', value: '8', unit: 'µg/kg' }] }, value = { ...original, version, is_historical: mode === 'historical', permissions: { ...flags, can_edit_lab: false, can_read_lab: true } }
  const before = JSON.stringify(value), h = fixture((path, method) => method === 'GET' && (path.endsWith('/lab-documents/doc') || path.endsWith('/lab-documents/doc/versions/1')) ? value : undefined)
  if (mode === 'historical') render(<QualityLabHistorical client={h.client} company="A" documentId="doc" version={1} onClose={vi.fn()} />)
  else { render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />); fireEvent.click(await screen.findByRole('button', { name: '查看资料' })) }
  const table = await screen.findByRole('table'), cells = within(table).getAllByRole('cell'); expect(cells[1]).toHaveTextContent(/^8 µg\/kg$/); expect(cells[2]).toHaveTextContent(/^µg\/kg$/); expect(screen.getByRole('columnheader', { name: '登记单位' })).toBeInTheDocument(); expect(JSON.stringify(value)).toBe(before); expect(h.request.mock.calls.every(([, method]) => method === 'GET')).toBe(true)
})
it('撤权后迟到的最新资料不得重新显示服务器快照或接受旧权限', async () => {
  let hold = false, release!: (value: LabDetail) => void; const held = new Promise<LabDetail>(resolve => { release = resolve })
  const h = fixture((path, method) => { if (method === 'POST') throw new FarmRequestError('VERSION_CONFLICT', '已有新版', 409); if (hold && path.endsWith('/lab-documents/doc') && method === 'GET') return held })
  const props = { userId: 'user', client: h.client, company: 'A', options, onPendingChange: vi.fn() }, view = render(<QualityLabDocuments {...props} />); await edit(); fireEvent.change(screen.getByLabelText('更正原因'), { target: { value: '保原稿' } }); fireEvent.click(screen.getByRole('button', { name: '保存更正' })); hold = true; fireEvent.click(await screen.findByRole('button', { name: '读取最新资料' })); view.rerender(<QualityLabDocuments {...props} options={{ ...options, permissions: { ...flags, can_read_lab: true, can_edit_lab: false } }} />)
  await act(async () => release({ ...original, document: { ...original.document, current_version: 2 }, version: { ...original.version, version: 2, title: '迟到的服务器最新私密标题' } })); expect(screen.queryByText('迟到的服务器最新私密标题')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '已核对，按当前草稿另行更正' })).not.toBeInTheDocument()
})
it('列表显示分类、归属与过期，按分类筛选请求带 category', async () => {
  const h = fixture(path => path.includes('/lab-documents?') ? { items: [{ ...original.document, title: '营业执照', category: 'QUALIFICATION', scope_level: 'COMPANY', station_ids: [], valid_until: '2020-01-01' }, { ...original.document, document_id: 'old', title: '旧检测' }], has_more: false, next_cursor: null, permissions: { ...flags, can_edit_company_lab: true } } : undefined)
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  const rows = await screen.findAllByRole('listitem')
  expect(within(rows[0]).getByText('资质证照')).toBeVisible(); expect(within(rows[0]).getByText('公司')).toBeVisible(); expect(within(rows[0]).getByText('已过期')).toBeVisible()
  expect(within(rows[1]).getByText('检测报告')).toBeVisible(); expect(within(rows[1]).getByText('本塘')).toBeVisible()
  fireEvent.change(screen.getByLabelText('检测资料分类'), { target: { value: 'QUALIFICATION' } })
  await waitFor(() => expect(h.request.mock.calls.some(([path]) => String(path).includes('category=QUALIFICATION'))).toBe(true))
  fireEvent.change(screen.getByLabelText('检测资料有效期'), { target: { value: 'soon' } })
  await waitFor(() => expect(h.request.mock.calls.at(-1)![0]).toContain('expiry=soon'))
})

it('旧版编辑器的单元下拉与新版一致：所属塘口或地块、带类型、空选项请选择塘口或地块', async () => {
  const h = fixture(), typed = { ...options, unit_options: [{ ...options.unit_options[0], unit_type: 'POND' }, { ...options.unit_options[0], unit_id: 'field', name: '荔枝一区', unit_type: 'FIELD', can_generate: false }] }
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={typed} onPendingChange={vi.fn()} />); await edit()
  const select = screen.getByLabelText('所属塘口或地块')
  expect(within(select).getByRole('option', { name: '请选择塘口或地块' })).toBeInTheDocument()
  expect(within(select).getByRole('option', { name: '塘口 · 海湾基地 / 34号塘' })).toBeInTheDocument()
  expect(within(select).getByRole('option', { name: '地块 · 海湾基地 / 荔枝一区' })).toBeInTheDocument()
  expect(within(screen.getByLabelText('关联对象')).getByRole('option', { name: '塘口或地块' })).toBeInTheDocument()
})

it('资质证照快到期时写出还有几天，离得远的只写有效期', async () => {
  const until = (days: number) => new Date(Date.now() + 8 * 3_600_000 + days * 86_400_000).toISOString().slice(0, 10)
  const paper = (document_id: string, valid_until: string) => ({ ...original.document, document_id, title: document_id, category: 'QUALIFICATION', valid_until })
  const h = fixture(path => path.includes('/lab-documents?') ? { items: [paper('近', until(12)), paper('远', until(90))], total: 2, has_more: false, next_cursor: null } : undefined)
  render(<QualityLabDocuments userId="user" client={h.client} company="A" options={options} onPendingChange={vi.fn()} />)
  const rows = await screen.findAllByRole('listitem')
  expect(within(rows[0]).getByText('还有 12 天到期')).toBeVisible(); expect(within(rows[1]).getByText('有效期至 ' + until(90))).toBeVisible(); expect(within(rows[1]).queryByText(/天到期/)).toBeNull()
})
