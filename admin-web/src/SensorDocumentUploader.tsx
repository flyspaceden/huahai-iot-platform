import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'

type DocumentRow = { document_id: string; original_filename: string; media_type: string; revision: number; state: string; quarantine_reason?: string | null; validation_label?: string | null; latest_job_id?: string | null }
type BatchRow = { batch_id: string; revision: number; item_count: number; latest_job_id?: string | null; state?: string; documents?: DocumentRow[] }
type Job = { job_id: string; document_id?: string; batch_id?: string; status: string; draft_id?: string | null; draft_payload?: Record<string, unknown> | null; error_code?: string | null; reused?: boolean }
type LocalParseSummary = { source_kind: 'PDF' | 'DOCX'; page_count: number; table_count: number; unreadable_pages: number[]; truncated: boolean; mapped_output_count?: number; recognized_field_count?: number }
export type LocalParseResult = { draft_id: string; revision: number; processing_mode: 'LOCAL_TEXT'; parse_summary: LocalParseSummary }
export type DocumentCheckpoint = { organizationId: string; ids: string[]; parseKeys: Array<[string, string]>; extractionKeys: Array<[string, string]> }
type Page = { file: File; key: string }
export const fileBase64 = (file: File) => new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(new Error('file read failed')); reader.readAsDataURL(file) })
const jobText: Record<string, string> = { PENDING: '等待识别', RUNNING: '正在识别', SUCCEEDED: '候选草稿已生成，待人工核对', FAILED: '识别失败', UNSUPPORTED: '此格式尚未支持安全解析', CANCELLED: '已取消' }
const reasonCode = (error: unknown) => {
  if (!error || typeof error !== 'object') return ''
  if ('reasonCode' in error && typeof error.reasonCode === 'string') return error.reasonCode
  if ('reason_code' in error && typeof error.reason_code === 'string') return error.reason_code
  if ('message' in error && typeof error.message === 'string' && /^[A-Z][A-Z0-9_]+$/.test(error.message)) return error.message
  return ''
}
const message = (error: unknown) => reasonCode(error) === 'AI_NOT_CONFIGURED' ? '图片已保留。识别服务尚未配置，你可以先手工建立模板；系统不会把资料发送到未知第三方。' : '资料操作未完成，请检查文件格式、大小或使用相同按钮重试。'
const localMessage = (error: unknown) => {
  switch (reasonCode(error)) {
    case 'LOCAL_DOCUMENT_ENCRYPTED': return 'PDF 已加密或限制提取，未生成草稿。原文已保留；请上传厂家提供的可读取 PDF/DOCX，或单独上传协议页图片。重复解析不会解除保护。'
    case 'LOCAL_DOCUMENT_NO_TEXT': return '文档是扫描件或没有可提取文字；本次未调用模型，可手工录入或由用户单独上传图片。'
    case 'LOCAL_PARSER_UNAVAILABLE': return '未配置本地解析组件，无需 API Key；可手工录入或由用户单独上传图片。'
    default: return '本地解析未完成；本次未调用模型，请检查文件格式或稍后重试。'
  }
}
const isLocalDocument = (document: DocumentRow) => {
  const mediaType = document.media_type.toLowerCase()
  if (mediaType.startsWith('image/')) return false
  return mediaType === 'application/pdf' || mediaType === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' || /\.(pdf|docx)$/i.test(document.original_filename)
}
const canParseLocally = (document: DocumentRow) => isLocalDocument(document) && (
  document.state === 'READY' ||
  (document.state === 'QUARANTINED' && (document.quarantine_reason === 'PARSER_UNSUPPORTED' || document.validation_label === 'QUARANTINED_PARSER_UNSUPPORTED'))
)

export default function SensorDocumentUploader({ organizationId, canEdit, onDraft, onParsed, taskMode = false, checkpoint, onCheckpoint }: { organizationId: string; canEdit: boolean; onDraft: (draftId: string) => void; onParsed?: (result: LocalParseResult) => void; taskMode?: boolean; checkpoint?: DocumentCheckpoint; onCheckpoint?: (value: DocumentCheckpoint) => void }) {
  const [sourceDocuments, setDocuments] = useState<DocumentRow[]>([])
  const [batches, setBatches] = useState<BatchRow[]>([])
  const [pages, setPages] = useState<Page[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [job, setJob] = useState<Job | null>(null)
  const [localResult, setLocalResult] = useState<LocalParseResult | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [currentIds, setCurrentIds] = useState<string[]>([])
  const [activeAction, setActiveAction] = useState('')
  const templateId = useRef(crypto.randomUUID())
  const mounted = useRef(true)
  const organizationScope = useRef(organizationId)
  const lock = useRef(false)
  const uploaded = useRef(new Map<string, DocumentRow>())
  const input = useRef<HTMLInputElement>(null)
  const extractionKeys = useRef(new Map<string, string>())
  const requestedJobs = useRef(new Map<string, string>())
  const documents = sourceDocuments.filter(document => !taskMode || currentIds.includes(document.document_id)).map(document => ({ ...document, latest_job_id: requestedJobs.current.get(document.document_id) ?? document.latest_job_id }))
  const visibleBatches = batches.filter(batch => !taskMode || currentIds.includes(batch.batch_id))
  const localParseKeys = useRef(new Map<string, string>())
  const progressRequest = useRef(0)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    organizationScope.current = organizationId
    requestedJobs.current.clear()
    progressRequest.current++
    setJob(null)
    setLocalResult(null)
    setError('')
    const restored = checkpoint?.organizationId === organizationId ? checkpoint : undefined
    setCurrentIds(restored?.ids ?? []); setPages([]); uploaded.current.clear(); templateId.current = crypto.randomUUID()
    localParseKeys.current = new Map(restored?.parseKeys ?? []); extractionKeys.current = new Map(restored?.extractionKeys ?? [])
  }, [organizationId])
  useEffect(() => {
    let active = true
    if (adminApi.mode !== 'api') return
    const scope = encodeURIComponent(organizationId)
    Promise.all([adminApi.read<DocumentRow[]>(`/sensor-documents?organization_id=${scope}`), adminApi.read<BatchRow[]>(`/sensor-document-batches?organization_id=${scope}`)])
      .then(([sources, groups]) => { if (active) { setDocuments(sources); setBatches(groups) } }).catch(reason => { if (active) setError(message(reason)) })
    return () => { active = false }
  }, [organizationId, refresh])
  useEffect(() => {
    if (!job || !['PENDING','RUNNING'].includes(job.status)) return
    let active = true
    const timer = window.setInterval(() => { void adminApi.read<Job>(`/sensor-document-extractions/${job.job_id}`).then(value => { if (active) setJob(value) }).catch(reason => { if (active) setError(message(reason)) }) }, 3000)
    return () => { active = false; clearInterval(timer) }
  }, [job?.job_id, job?.status])
  const choose = (files: FileList | null) => {
    uploaded.current.clear(); templateId.current = crypto.randomUUID(); progressRequest.current++; setJob(null); setCurrentIds([]); setError(''); setLocalResult(null)
    localParseKeys.current.clear(); extractionKeys.current.clear()
    setPages(Array.from(files ?? []).map(file => ({ file, key: crypto.randomUUID() })))
    onCheckpoint?.({ organizationId, ids: [], parseKeys: [], extractionKeys: [] })
  }
  const upload = async () => {
    if (!pages.length || lock.current || !canEdit) return
    const size = pages.reduce((total, page) => total + page.file.size, 0)
    if (pages.length > 8 || pages.some(page => page.file.size < 1) || size > 8 * 1024 * 1024) { setError('一次最多选择8张图片，文件总大小不能超过8 MiB。'); return }
    if (pages.length > 1 && pages.some(page => !/\.(png|jpe?g)$/i.test(page.file.name))) { setError('多页合读只支持JPG/PNG图片；PDF、DOCX请单独上传。'); return }
    const requestScope = organizationId
    lock.current = true; setBusy(true); setActiveAction('upload'); setError(''); setLocalResult(null)
    try {
      const sources: DocumentRow[] = []
      for (const page of pages) {
        let source = uploaded.current.get(page.key)
        if (!source) {
          source = await adminApi.mutate<DocumentRow>('/sensor-documents', 'POST', { organization_id: organizationId, template_id: templateId.current, filename: page.file.name, declared_media_type: page.file.type || null, content_base64: await fileBase64(page.file) }, { idempotencyKey: page.key })
          uploaded.current.set(page.key, source)
        }
        sources.push(source)
      }
      const batch = sources.length > 1 ? await adminApi.mutate<BatchRow>('/sensor-document-batches', 'POST', { organization_id: organizationId, template_id: templateId.current, document_ids: sources.map(source => source.document_id) }, { idempotencyKey: `pages-${pages.map(page => page.key.slice(0, 20)).join('-')}` }) : null
      if (!mounted.current || organizationScope.current !== requestScope) return
      setCurrentIds([...sources.map(source => source.document_id), ...(batch ? [batch.batch_id] : [])])
      const ids = [...sources.map(source => source.document_id), ...(batch ? [batch.batch_id] : [])]
      onCheckpoint?.({ organizationId, ids, parseKeys: [...localParseKeys.current], extractionKeys: [...extractionKeys.current] })
      // Readable PDF/DOCX extraction is local and cost-free.  Make that the
      // default next step; image/model extraction remains an explicit choice.
      let parsed: LocalParseResult | null = null
      const single = sources.length === 1 ? sources[0] : null
      if (single && canParseLocally(single)) {
        const parseKey = `${single.document_id}-v${single.revision}`
        if (!localParseKeys.current.has(parseKey)) localParseKeys.current.set(parseKey, crypto.randomUUID())
        onCheckpoint?.({ organizationId, ids, parseKeys: [...localParseKeys.current], extractionKeys: [...extractionKeys.current] })
        try {
          parsed = await adminApi.mutate<LocalParseResult>(`/sensor-documents/${single.document_id}/parse`, 'POST', { expected_document_revision: single.revision }, { idempotencyKey: localParseKeys.current.get(parseKey)! })
        } catch (reason) {
          if (mounted.current && organizationScope.current === requestScope) setError(localMessage(reason))
        }
      }
      if (mounted.current && organizationScope.current === requestScope) { setLocalResult(parsed); setRefresh(v => v + 1); setPages([]); uploaded.current.clear(); if (input.current) input.current.value = ''; if (parsed) onParsed?.(parsed) }
    } catch (reason) { if (mounted.current && organizationScope.current === requestScope) { setError(message(reason)); setRefresh(v => v + 1) } }
    finally { lock.current = false; if (mounted.current) { setBusy(false); setActiveAction('') } }
  }
  const extract = async (source: DocumentRow | BatchRow) => {
    if (lock.current || !canEdit) return
    const batch = 'batch_id' in source
    const requestScope = organizationId
    const id = batch ? source.batch_id : source.document_id
    const key = `${batch ? 'batch' : 'document'}-${id}-v${source.revision}`
    progressRequest.current++
    lock.current = true; setBusy(true); setActiveAction(id); setError(''); setLocalResult(null)
    if ((job?.batch_id === id || job?.document_id === id) && ['FAILED', 'CANCELLED'].includes(job.status)) { extractionKeys.current.delete(key); setJob(null) }
    if (!extractionKeys.current.has(key)) extractionKeys.current.set(key, crypto.randomUUID())
    onCheckpoint?.({ organizationId, ids: currentIds, parseKeys: [...localParseKeys.current], extractionKeys: [...extractionKeys.current] })
    try {
      const value = await adminApi.mutate<Job>(`/${batch ? 'sensor-document-batches' : 'sensor-documents'}/${id}/extract`, 'POST', batch ? { expected_batch_revision: source.revision } : { expected_document_revision: source.revision }, { idempotencyKey: extractionKeys.current.get(key)! })
      if (mounted.current && organizationScope.current === requestScope) { if (!batch) requestedJobs.current.set(id, value.job_id); setJob(value); setRefresh(v => v + 1) }
    } catch (reason) { if (mounted.current) setError(message(reason)) }
    finally { lock.current = false; if (mounted.current) setBusy(false) }
  }
  const parseLocally = async (document: DocumentRow) => {
    if (!canParseLocally(document) || lock.current || !canEdit) return
    const requestScope = organizationId
    const key = `${document.document_id}-v${document.revision}`
    if (!localParseKeys.current.has(key)) localParseKeys.current.set(key, crypto.randomUUID())
    onCheckpoint?.({ organizationId, ids: currentIds, parseKeys: [...localParseKeys.current], extractionKeys: [...extractionKeys.current] })
    progressRequest.current++
    lock.current = true; setBusy(true); setActiveAction(document.document_id); setError(''); setJob(null); setLocalResult(null)
    try {
      const value = await adminApi.mutate<LocalParseResult>(`/sensor-documents/${document.document_id}/parse`, 'POST', { expected_document_revision: document.revision }, { idempotencyKey: localParseKeys.current.get(key)! })
      if (mounted.current && organizationScope.current === requestScope) { setLocalResult(value); setRefresh(v => v + 1); onParsed?.(value) }
    } catch (reason) {
      if (mounted.current && organizationScope.current === requestScope) setError(localMessage(reason))
    } finally {
      lock.current = false
      if (mounted.current) setBusy(false)
    }
  }
  const progress = async (id: string) => {
    const request = ++progressRequest.current
    try { const result = await adminApi.read<Job>(`/sensor-document-extractions/${id}`); if (mounted.current && request === progressRequest.current) setJob(result) }
    catch (reason) { if (mounted.current && request === progressRequest.current) setError(message(reason)) }
  }
  const review = async () => {
    if (!job || lock.current || !canEdit) return
    if (job.draft_id) { onDraft(job.draft_id); return }
    if (!job.draft_payload) return
    lock.current = true; setBusy(true)
    try { const draft = await adminApi.mutate<{ draft_id: string }>('/sensor-model-templates/drafts', 'POST', job.draft_payload, { idempotencyKey: `extraction-draft-${job.job_id}` }); if (mounted.current) onDraft(draft.draft_id) }
    catch (reason) { if (mounted.current) setError(message(reason)) }
    finally { lock.current = false; if (mounted.current) setBusy(false) }
  }
  const move = (index: number, direction: number) => setPages(current => { const copy = [...current]; [copy[index], copy[index + direction]] = [copy[index + direction], copy[index]]; return copy })
  return <section className="sensor-documents"><h2>{taskMode ? '上传这只探头的说明书' : '说明书资料'}</h2><p>{taskMode ? 'PDF、DOCX 上传后自动本地解析，不调用模型。图片需另行点击识别，可能计费。支持单份文档或最多 8 张图片，总计 8 MiB。' : '一份说明书可选择2至8张JPG/PNG照片一起识别，总大小不超过8 MiB。PDF、DOCX优先本地解析，不调用模型；信息不足时可选择模型补充整理。识别结果必须对照原文确认后才能发布。'}</p>
    {canEdit && <><div className="collection-document-upload"><label>选择说明书文件<input ref={input} type="file" multiple accept=".jpg,.jpeg,.png,.pdf,.docx" disabled={busy} onChange={e => choose(e.target.files)} /></label><button className="secondary" disabled={busy || !pages.length} onClick={() => { void upload() }}>{busy && activeAction === 'upload' ? '上传并解析中…' : taskMode ? '上传并解析说明书' : '上传并保留原文'}</button></div>
      {pages.length > 0 && <ol>{pages.map((page, index) => <li key={page.key}>{page.file.name} <button className="text-button" aria-label={`上移第${index + 1}页`} disabled={busy || index === 0} onClick={() => move(index, -1)}>上移</button><button className="text-button" aria-label={`下移第${index + 1}页`} disabled={busy || index === pages.length - 1} onClick={() => move(index, 1)}>下移</button></li>)}</ol>}</>}
    {error && <p role="alert" className="form-error">{error}</p>}
    {canEdit && documents.some(canParseLocally) && <details><summary>本地信息不足？使用模型补充整理</summary><p>请优先使用下方的免费本地解析。补充整理可能计费，结果另存为新草稿，不覆盖已经编辑的草稿。PDF仅将无文字页转为图片，最多4页；其他页面使用文字，超出限制会提示处理。</p>{documents.filter(canParseLocally).map(document => <div key={`supplement-${document.document_id}`}><span>{document.original_filename}</span><button className="secondary" disabled={busy} onClick={() => { void extract(document) }}>补充整理（可能计费）</button>{document.latest_job_id && <button className="text-button" disabled={busy} onClick={() => { void progress(document.latest_job_id!) }}>查看补充整理进度</button>}</div>)}</details>}
    {visibleBatches.map((batch, index) => <div className="sensor-document-row" key={batch.batch_id}><span>{batch.documents?.[0]?.original_filename ?? `说明书照片组 ${index + 1}`}<small className="asset-code">共{batch.item_count}页 · 按已保存页序合读</small>{batch.documents && <details><summary>查看各页原文</summary><ol>{batch.documents.map(page => <li key={page.document_id}><a href={`/api/iot/admin/v1/sensor-documents/${page.document_id}/content`} target="_blank" rel="noreferrer">{page.original_filename}</a></li>)}</ol></details>}</span>{canEdit && <button className="secondary" disabled={busy} onClick={() => { void extract(batch) }}>{busy && activeAction === batch.batch_id ? '正在识别照片…' : '合读照片组'}</button>}{batch.latest_job_id && <button className="text-button" disabled={busy} onClick={() => { void progress(batch.latest_job_id!) }}>查看合读进度</button>}</div>)}
    {documents.map(document => <div className="sensor-document-row" key={document.document_id}><span>{document.original_filename}<small className="asset-code">{isLocalDocument(document) ? canParseLocally(document) ? (document.state === 'READY' ? '可进行本地文字和表格解析，不调用模型' : '已隔离，可进行本地文字和表格解析，不调用模型') : '已隔离，需管理员核对' : document.state === 'READY' ? '结构校验通过，尚未进行恶意软件扫描' : '已隔离，等待安全解析支持'}</small></span><a href={`/api/iot/admin/v1/sensor-documents/${document.document_id}/content`} target="_blank" rel="noreferrer">查看原文</a>{canEdit && canParseLocally(document) && <button className="secondary" disabled={busy} onClick={() => { void parseLocally(document) }}>{busy && activeAction === document.document_id ? '正在本地解析…' : '本地解析（不调用模型）'}</button>}{canEdit && !isLocalDocument(document) && <button className="secondary" disabled={busy || document.state !== 'READY'} onClick={() => { void extract(document) }}>{busy && activeAction === document.document_id ? '正在提交识别…' : '识别为候选草稿'}</button>}{document.latest_job_id && !isLocalDocument(document) && <button className="text-button" disabled={busy} onClick={() => { void progress(document.latest_job_id!) }}>查看识别进度</button>}</div>)}
    {localResult && <div role="status" className="boundary-note"><p>本地文字和表格解析完成，待人工核对；本次未调用模型。</p><p>{localResult.parse_summary.source_kind === 'DOCX' ? '文档内容（不对应Word分页）' : `共${localResult.parse_summary.page_count}页`}，{localResult.parse_summary.table_count}个表格；已预填 {localResult.parse_summary.mapped_output_count ?? 0} 个测量通道{localResult.parse_summary.unreadable_pages.length ? `；无法读取第${localResult.parse_summary.unreadable_pages.join('、')}页` : ''}{localResult.parse_summary.truncated ? '；结果已截断' : ''}。预填不是现场验证，仍需核对原文、只读试采和设备回执。</p><button className="primary" disabled={busy || !canEdit} onClick={() => { onDraft(localResult.draft_id) }}>打开本地解析草稿</button></div>}
    {job && <div role="status" className="boundary-note"><p>{jobText[job.status] ?? '等待状态确认'}</p>{job.reused && <p>已复用同资料、同版本的任务，本次未重复发起识别。</p>}{job.error_code && <p>原因：{message({ reasonCode: job.error_code })}失败任务不会自动重复调用模型；重新识别可能再次计费。</p>}{job.status === 'SUCCEEDED' && <button className="primary" disabled={busy || !canEdit} onClick={() => { void review() }}>打开候选草稿核对</button>}</div>}
  </section>
}
