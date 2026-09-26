import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SensorTemplateWorkspace, { usableTemplate, reviewFields } from './SensorTemplateWorkspace'
import SensorDocumentUploader from './SensorDocumentUploader'
import type { Station } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 's', organizationId: 'org', code: 'S', name: '阳江', organization: '华海', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 0 }
it('本地整理信息有长度边界且不能当作可发布模板', () => {
  const value = { review_fields: [{ label: '温度寄存器', value: '0x0000', page: 5, source: '温度 0x0000' }, null, { label: 'bad' }] }
  expect(reviewFields(value)).toEqual([value.review_fields[0]])
  expect(usableTemplate(value)).toBeUndefined()
  expect(reviewFields({ review_fields: Array(100).fill(value.review_fields[0]) })).toHaveLength(64)
})
it('已发布型号可直接进入盒子配置步骤', async () => {
  const template = { template_id: 'ph-model', version: 2, source_ref: 'manual', blocks: [{ block_id: 'read-1', function: 3, start: 0, count: 1 }], outputs: [{ channel_key: 'ph', metric_code: 41202, unit: '—', block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false }] }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('sensor-documents') || path.includes('sensor-document-batches') ? [] : { published: [{ organization_id: 'org', model_name: 'pH探头', manufacturer: '厂家', template }], drafts: [] }))
  const onConfigure = vi.fn()
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} onConfigure={onConfigure} />)
  fireEvent.click(await screen.findByRole('button', { name: '配置到盒子' }))
  expect(onConfigure).toHaveBeenCalledWith('ph-model:2')
  expect(mutate).not.toHaveBeenCalled()
})
it('PDF 草稿按来源页本地预览，不把 PDF 当图片原件加载', async () => {
  const docId = '11111111-1111-4111-8111-111111111111'
  const ref = `sensor-document:${docId}`
  const draft = { draft_id: 'pdf-draft', revision: 1, status: 'DRAFT', template_id: 'ph', organization_id: 'org', manufacturer: '厂家', model_name: 'pH', source_ref: ref, candidate: { review_fields: [{ label: 'pH寄存器', value: '0x0001', page: 5, source: '第5页' }] }, evidence: [{ evidence_id: 'e1', kind: 'PDF', source_ref: ref, sha256: 'a'.repeat(64), locator: 'PDF page 5', excerpt: 'PH 0x01' }], unresolved_issues: ['待核对'], sample_frames: [] }
  read.mockImplementation((path: string) => Promise.resolve(path === `/sensor-documents/${docId}` ? { media_type: 'application/pdf' } : path.endsWith('/pdf-draft') ? draft : path.includes('sensor-documents') || path.includes('sensor-document-batches') ? [] : { published: [], drafts: [draft] }))
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对草稿' }))
  fireEvent.click(await screen.findByRole('button', { name: '查看 PDF 第 5 页' }))
  const image = await screen.findByAltText('PDF 说明书第 5 页，本地渲染；请与候选字段核对')
  expect(image).toHaveAttribute('src', `/api/iot/admin/v1/sensor-documents/${docId}/preview-page/5`)
  expect(screen.getByRole('link', { name: '下载原始说明书' })).toHaveAttribute('href', `/api/iot/admin/v1/sensor-documents/${docId}/content`)
})
it('本地信息保留原文，管理员核对记录不预填整份PDF', async () => {
  const draft = { draft_id: 'local-draft', revision: 1, status: 'DRAFT', template_id: 'local', organization_id: 'org', manufacturer: '待确认', model_name: 'pH', source_ref: 'manual', description: '', candidate: { review_fields: [{ label: 'pH寄存器', value: '0x0001', page: 5, source: 'pH 0x0001' }] }, evidence: [{ kind: 'PDF', sha256: 'a'.repeat(64), source_ref: 'manual', excerpt: '保留完整原文' }], unresolved_issues: ['倍率待确认'], sample_frames: [] }
  read.mockImplementation((path: string) => Promise.resolve(path.endsWith('/local-draft') ? draft : path.includes('sensor-document') ? [] : { published: [], drafts: [draft] }))
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对草稿' }))
  expect(await screen.findByRole('region', { name: '本地识别信息' })).toHaveTextContent('0x0001')
  expect(screen.getByText('保留完整原文')).toBeInTheDocument()
  expect(screen.getByLabelText('原文摘录与核对依据')).toHaveValue('')
  expect(screen.getByRole('button', { name: '确认并发布模板' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})
it('再次编辑草稿保留所有既有证据和历史核对记录', async () => {
  const pdf = { evidence_id: '00000000-0000-4000-8000-000000000001', kind: 'PDF', sha256: 'a'.repeat(64), source_ref: 'manual', locator: '第12页', excerpt: '寄存器表' }
  const priorReview = { evidence_id: '00000000-0000-4000-8000-000000000002', kind: 'MANUAL', sha256: 'b'.repeat(64), source_ref: 'manual', locator: '操作人核对记录', excerpt: '已核对温度倍率' }
  const draft = { draft_id: 'append-only-draft', revision: 2, status: 'DRAFT', template_id: 'soil5', organization_id: 'org', manufacturer: '厂家', model_name: '五插针', source_ref: 'manual', description: '', candidate: null, evidence: [pdf, priorReview], unresolved_issues: ['待结案'], sample_frames: [] }
  read.mockImplementation((path: string) => Promise.resolve(path.endsWith('/append-only-draft') ? draft : path.includes('sensor-document') ? [] : { published: [], drafts: [draft] }))
  mutate.mockResolvedValue({ ...draft, revision: 3 })
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对草稿' }))
  fireEvent.change(await screen.findByLabelText('尚未解决的问题（一行一项）'), { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const evidence = mutate.mock.calls[0][2].evidence
  expect(evidence).toHaveLength(3)
  expect(evidence[0]).toEqual(pdf)
  expect(evidence[1]).toEqual(priorReview)
  expect(evidence[2].kind).toBe('MANUAL')
  expect(evidence[2].evidence_id).not.toBe(priorReview.evidence_id)
})
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.includes('sensor-document') ? [] : { published: [], drafts: [] }))
  mutate.mockReset()
})
afterEach(() => vi.unstubAllGlobals())
it('作废草稿需要单独确认，不触发发布或硬删除', async () => {
  const draft = { draft_id: 'discard-1', revision: 3, status: 'DRAFT', template_id: 't', organization_id: 'org', manufacturer: '厂家', model_name: '型号', source_ref: 'manual', candidate: null, unresolved_issues: [], evidence: [], sample_frames: [] }
  read.mockImplementation((path: string) => Promise.resolve(path.endsWith('/discard-1') ? draft : path.includes('sensor-document') ? [] : { published: [], drafts: [draft] }))
  mutate.mockResolvedValue({ ...draft, status: 'REJECTED', revision: 4 })
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对草稿' }))
  const button = await screen.findByRole('button', { name: '作废草稿', hidden: true })
  expect(button).toBeDisabled()
  fireEvent.click(screen.getByLabelText('确认作废当前草稿，放弃未保存的修改'))
  fireEvent.click(button)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][0]).toBe('/sensor-model-templates/drafts/discard-1/discard')
  expect(mutate.mock.calls[0][1]).toBe('POST')
  expect(mutate.mock.calls[0][2]).toEqual({ expected_revision: 3, confirmed: true })
})
it('手工草稿需要显式确认才允许发布，未解决问题阻止发布', async () => {
  mutate.mockImplementation(async (_path: string, _method: string, body: object) => ({ ...body, draft_id: 'draft-1', revision: 1, status: 'DRAFT', evidence: [] }))
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '手工建立模板' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '手工建立模板' }))
  for (const [label, value] of [['厂家','示例厂家'],['型号','温湿度探头'],['说明书来源与页码','说明书第2页'],['原文摘录与核对依据','倍率0.1，RS485'],['尚未解决的问题（一行一项）','寄存器顺序待核对']]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await screen.findByText(/草稿已保存，尚未发布/)
  expect(screen.getByRole('button', { name: '确认并发布模板' })).toBeDisabled()
  expect(mutate.mock.calls[0][2].evidence[0].evidence_id).toMatch(/^[0-9a-f-]{36}$/)
  expect(mutate.mock.calls[0][2].evidence[0].sha256).toMatch(/^[0-9a-f]{64}$/)
})
it('未知保存结果重试使用同一证据ID和幂等键', async () => {
  mutate.mockRejectedValue(new Error('network'))
  render(<SensorTemplateWorkspace station={station} metrics={[]} roles={['PLATFORM_SUPER_ADMIN']} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '手工建立模板' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '手工建立模板' }))
  for (const [label, value] of [['厂家','厂家'],['型号','型号'],['说明书来源与页码','第2页'],['原文摘录与核对依据','RS485']]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' })); await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[0][2]).toEqual(mutate.mock.calls[1][2])
  expect(mutate.mock.calls[0][3]).toEqual(mutate.mock.calls[1][3])
})
it('模型返回不完整结构不会被当成可执行模板', () => {
  expect(usableTemplate({ template_id: 't', version: 1, source_ref: 'x', blocks: 'execute', outputs: [] })).toBeUndefined()
  expect(usableTemplate(null)).toBeUndefined()
})
it('图片服务未配置时保留手工路径，不声称已识别', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [{ document_id: 'doc-1', original_filename: '土壤说明书.png', media_type: 'image/png', revision: 1, state: 'READY' }]))
  mutate.mockRejectedValue({ reasonCode: 'AI_NOT_CONFIGURED' })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '识别为候选草稿' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('不会把资料发送到未知第三方')
  expect(screen.queryByText('候选草稿已生成，待人工核对')).not.toBeInTheDocument()
})
it('候选草稿只能进入核对流程，不自动发布', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [{ document_id: 'doc-1', original_filename: '说明书.png', media_type: 'image/png', revision: 1, state: 'READY' }]))
  mutate.mockResolvedValueOnce({ job_id: 'job-1', document_id: 'doc-1', status: 'SUCCEEDED', draft_payload: { template_id: 'draft-source' } }).mockResolvedValueOnce({ draft_id: 'draft-1' })
  const onDraft = vi.fn()
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={onDraft} />)
  fireEvent.click(await screen.findByRole('button', { name: '识别为候选草稿' }))
  fireEvent.click(await screen.findByRole('button', { name: '打开候选草稿核对' }))
  await waitFor(() => expect(onDraft).toHaveBeenCalledWith('draft-1'))
  expect(mutate.mock.calls.some(call => call[0].endsWith('/publish'))).toBe(false)
})
it('多张照片按用户页序形成同型号批次，组建失败重试不重复上传页面', async () => {
  read.mockResolvedValue([])
  let failed = false
  mutate.mockImplementation(async (path: string, _method: string, body: { filename?: string }) => {
    if (path === '/sensor-documents') return { document_id: `id-${body.filename}`, revision: 1, state: 'READY' }
    if (!failed) { failed = true; throw new Error('lost response') }
    return { batch_id: 'batch-1', revision: 1, item_count: 2 }
  })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.change(screen.getByLabelText('选择说明书文件'), { target: { files: [new File(['p1'], '1.png', { type: 'image/png' }), new File(['p2'], '2.png', { type: 'image/png' })] } })
  fireEvent.click(screen.getByLabelText('上移第2页'))
  fireEvent.click(screen.getByRole('button', { name: '上传并保留原文' }))
  await screen.findByRole('alert')
  const calls = mutate.mock.calls
  expect(calls[0][2].filename).toBe('2.png')
  expect(calls[1][2].template_id).toBe(calls[0][2].template_id)
  expect(calls[2][2].document_ids).toEqual(['id-2.png', 'id-1.png'])
  const key = calls[2][3]
  fireEvent.click(screen.getByRole('button', { name: '上传并保留原文' }))
  await waitFor(() => expect(mutate.mock.calls).toHaveLength(4))
  expect(mutate.mock.calls[3][0]).toBe('/sensor-document-batches')
  expect(mutate.mock.calls[3][3]).toEqual(key)
})
it('读取已保存照片组后可合读，无需记住内部编号', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [{ batch_id: 'b1', revision: 1, item_count: 3 }] : []))
  mutate.mockResolvedValue({ job_id: 'j1', batch_id: 'b1', status: 'PENDING' })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '合读照片组' }))
  await screen.findByText('等待识别')
  expect(mutate.mock.calls[0].slice(0, 3)).toEqual(['/sensor-document-batches/b1/extract', 'POST', { expected_batch_revision: 1 }])
})
