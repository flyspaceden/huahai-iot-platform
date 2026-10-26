import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SensorDocumentUploader from './SensorDocumentUploader'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const pdf = {
  document_id: 'pdf-1',
  original_filename: 'sensor-manual.pdf',
  media_type: 'application/pdf',
  revision: 4,
  state: 'READY',
}
const docx = {
  document_id: 'docx-1',
  original_filename: 'sensor-manual.docx',
  media_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  revision: 7,
  state: 'QUARANTINED',
  quarantine_reason: 'PARSER_UNSUPPORTED',
  validation_label: 'QUARANTINED_PARSER_UNSUPPORTED',
}
const localResult = {
  draft_id: 'local-draft-1',
  revision: 2,
  processing_mode: 'LOCAL_TEXT',
  parse_summary: { source_kind: 'PDF', page_count: 3, table_count: 2, unreadable_pages: [], truncated: false },
}

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [pdf]))
  mutate.mockReset().mockResolvedValue(localResult)
})

it('补充整理仅由点击触发，复用队列接口且不发布模板', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [docx]))
  mutate.mockResolvedValue({ job_id: 'supplement-1', status: 'PENDING' })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  const button = await screen.findByRole('button', { name: '补充整理（可能计费）', hidden: true })
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(button)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][0]).toBe('/sensor-documents/docx-1/extract')
  expect(mutate.mock.calls[0][2]).toEqual({ expected_document_revision: 7 })
})

it('复用旧任务后查看的是实际返回任务，不跳到另一配置的新任务', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path.includes('sensor-document-extractions') ? { job_id: 'job-A', status: 'SUCCEEDED' } : path.includes('batches') ? [] : [{ ...docx, latest_job_id: 'job-B' }]))
  mutate.mockResolvedValue({ job_id: 'job-A', document_id: docx.document_id, status: 'SUCCEEDED', reused: true })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '补充整理（可能计费）', hidden: true }))
  await screen.findByText('已复用同资料、同版本的任务，本次未重复发起识别。')
  fireEvent.click(screen.getByRole('button', { name: '查看补充整理进度', hidden: true }))
  await waitFor(() => expect(read).toHaveBeenCalledWith('/sensor-document-extractions/job-A'))
  expect(read).not.toHaveBeenCalledWith('/sensor-document-extractions/job-B')
})

afterEach(() => vi.unstubAllGlobals())

it.each([
  ['PDF', pdf, '共3页'],
  ['DOCX', docx, '文档内容（不对应Word分页）'],
])('以本地文字和表格解析处理%s，不依赖 AI 配置并打开返回草稿', async (_label, document, summaryText) => {
  const result = { ...localResult, parse_summary: { ...localResult.parse_summary, source_kind: _label } }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [document]))
  mutate.mockResolvedValue(result)
  const onDraft = vi.fn()
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={onDraft} />)

  fireEvent.click(await screen.findByRole('button', { name: '本地解析（不调用模型）' }))
  await screen.findByRole('button', { name: '打开本地解析草稿' })
  expect(screen.getByRole('status')).toHaveTextContent(summaryText)

  expect(mutate).toHaveBeenCalledWith(
    `/sensor-documents/${document.document_id}/parse`,
    'POST',
    { expected_document_revision: document.revision },
    { idempotencyKey: expect.any(String) },
  )
  expect(mutate.mock.calls.some((call: unknown[]) => String(call[0]).endsWith('/extract'))).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '打开本地解析草稿' }))
  expect(onDraft).toHaveBeenCalledWith('local-draft-1')
})

it('同一份本地文档重试沿用稳定幂等键，不启动识别轮询', async () => {
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  const parseButton = await screen.findByRole('button', { name: '本地解析（不调用模型）' })
  fireEvent.click(parseButton)
  await screen.findByRole('button', { name: '打开本地解析草稿' })
  const firstKey = mutate.mock.calls[0][3]
  fireEvent.click(parseButton)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[1][0]).toBe('/sensor-documents/pdf-1/parse')
  expect(mutate.mock.calls[1][3]).toEqual(firstKey)
  expect(read.mock.calls.some((call: unknown[]) => String(call[0]).includes('/sensor-document-extractions/'))).toBe(false)
})

it('恶意软件隔离文档不显示本地解析入口，并提示管理员核对', async () => {
  const malware = { ...pdf, document_id: 'malware-1', state: 'QUARANTINED', quarantine_reason: 'MALWARE', validation_label: 'QUARANTINED_MALWARE' }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [malware]))
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  await screen.findByText('sensor-manual.pdf')
  expect(screen.queryByRole('button', { name: '本地解析（不调用模型）' })).not.toBeInTheDocument()
  expect(screen.getByText('已隔离，需管理员核对')).toBeInTheDocument()
})

it('切换组织时清理旧本地结果，且待完成请求不会回写旧草稿', async () => {
  let resolveParse: (value: typeof localResult) => void = () => {}
  mutate.mockReturnValueOnce(new Promise<typeof localResult>(resolve => { resolveParse = resolve }))
  const view = render(<SensorDocumentUploader organizationId="org-a" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '本地解析（不调用模型）' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '正在本地解析…' })).toBeDisabled())

  view.rerender(<SensorDocumentUploader organizationId="org-b" canEdit onDraft={() => {}} />)
  expect(screen.queryByRole('button', { name: '打开本地解析草稿' })).not.toBeInTheDocument()
  resolveParse(localResult)
  await waitFor(() => expect(screen.getByRole('button', { name: '本地解析（不调用模型）' })).toBeEnabled())
  expect(screen.queryByRole('button', { name: '打开本地解析草稿' })).not.toBeInTheDocument()
})

it.each([
  ['LOCAL_DOCUMENT_NO_TEXT', '扫描件或没有可提取文字', '未调用模型', '可手工录入或由用户单独上传图片'],
  ['LOCAL_PARSER_UNAVAILABLE', '未配置本地解析组件', '无需 API Key', '可手工录入或由用户单独上传图片'],
])('本地解析错误 %s 给出不调用模型的安全指引', async (reasonCode, ...phrases) => {
  mutate.mockRejectedValue({ reasonCode })
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '本地解析（不调用模型）' }))
  const alert = await screen.findByRole('alert')
  for (const phrase of phrases) expect(alert).toHaveTextContent(phrase)
  expect(screen.queryByRole('button', { name: '打开本地解析草稿' })).not.toBeInTheDocument()
})

it('只读用户看不到本地解析或图片识别按钮', async () => {
  render(<SensorDocumentUploader organizationId="org" canEdit={false} onDraft={() => {}} />)
  await waitFor(() => expect(screen.getByText('sensor-manual.pdf')).toBeInTheDocument())
  expect(screen.queryByRole('button', { name: '本地解析（不调用模型）' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '识别为候选草稿' })).not.toBeInTheDocument()
})

it('图片仍保留模型辅助识别入口，不被本地解析分支替换', async () => {
  const image = { document_id: 'image-1', original_filename: 'sensor-manual.png', media_type: 'image/png', revision: 1, state: 'READY' }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [image]))
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  expect(await screen.findByRole('button', { name: '识别为候选草稿' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '本地解析（不调用模型）' })).not.toBeInTheDocument()
})

it('上传单份可读PDF后自动本地解析，不触发付费模型', async () => {
  mutate.mockImplementation((path: string) => Promise.resolve(path === '/sensor-documents' ? pdf : localResult))
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.change(screen.getByLabelText('选择说明书文件'), {
    target: { files: [new File(['%PDF-1.7'], 'sensor-manual.pdf', { type: 'application/pdf' })] },
  })
  fireEvent.click(screen.getByRole('button', { name: '上传并保留原文' }))
  await screen.findByRole('button', { name: '打开本地解析草稿' })
  expect(mutate.mock.calls.map((call: unknown[]) => call[0])).toEqual([
    '/sensor-documents', '/sensor-documents/pdf-1/parse',
  ])
  expect(screen.getByRole('status')).toHaveTextContent('本次未调用模型')
})

it('已有识别失败任务显示中文下一步，保留失败状态和原诊断且不重新调用模型', async () => {
  const failed = { job_id: 'failed-job', status: 'FAILED', error_code: 'MODEL_SCHEMA_UNEXPECTED' }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('sensor-document-extractions') ? failed : path.includes('batches') ? [] : [{ ...docx, latest_job_id: failed.job_id }]))
  render(<SensorDocumentUploader organizationId="org" canEdit onDraft={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看补充整理进度', hidden: true }))
  const status = await screen.findByRole('status')
  expect(status).toHaveTextContent('识别失败'); expect(status).toHaveTextContent('请检查文件格式、大小或使用相同按钮重试')
  expect(status).not.toHaveTextContent(failed.error_code); expect(failed.error_code).toBe('MODEL_SCHEMA_UNEXPECTED'); expect(mutate).not.toHaveBeenCalled()
})
