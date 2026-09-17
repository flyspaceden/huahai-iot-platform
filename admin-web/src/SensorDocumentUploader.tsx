import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'

type DocumentRow = { document_id: string; original_filename: string; media_type: string; revision: number; state: string; latest_job_id?: string | null }
type BatchRow = { batch_id: string; revision: number; item_count: number; latest_job_id?: string | null; state?: string; documents?: DocumentRow[] }
type Job = { job_id: string; document_id?: string; batch_id?: string; status: string; draft_id?: string | null; draft_payload?: Record<string, unknown> | null; error_code?: string | null }
type Page = { file: File; key: string }
const fileBase64 = (file: File) => new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(new Error('file read failed')); reader.readAsDataURL(file) })
const jobText: Record<string, string> = { PENDING: '等待识别', RUNNING: '正在识别', SUCCEEDED: '候选草稿已生成，待人工核对', FAILED: '识别失败', UNSUPPORTED: '此格式尚未支持安全解析', CANCELLED: '已取消' }
const message = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error && error.reasonCode === 'AI_NOT_CONFIGURED' ? '图片已保留。识别服务尚未配置，你可以先手工建立模板；系统不会把资料发送到未知第三方。' : '资料操作未完成，请检查文件格式、大小或使用相同按钮重试。'

export default function SensorDocumentUploader({ organizationId, canEdit, onDraft }: { organizationId: string; canEdit: boolean; onDraft: (draftId: string) => void }) {
  const [documents, setDocuments] = useState<DocumentRow[]>([])
  const [batches, setBatches] = useState<BatchRow[]>([])
  const [pages, setPages] = useState<Page[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [job, setJob] = useState<Job | null>(null)
  const [refresh, setRefresh] = useState(0)
  const templateId = useRef(crypto.randomUUID())
  const mounted = useRef(true)
  const lock = useRef(false)
  const uploaded = useRef(new Map<string, DocumentRow>())
  const input = useRef<HTMLInputElement>(null)
  const extractionKeys = useRef(new Map<string, string>())
  const progressRequest = useRef(0)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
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
    uploaded.current.clear(); templateId.current = crypto.randomUUID(); setError('')
    setPages(Array.from(files ?? []).map(file => ({ file, key: crypto.randomUUID() })))
  }
  const upload = async () => {
    if (!pages.length || lock.current || !canEdit) return
    const size = pages.reduce((total, page) => total + page.file.size, 0)
    if (pages.length > 8 || pages.some(page => page.file.size < 1) || size > 8 * 1024 * 1024) { setError('一次最多选择8张图片，文件总大小不能超过8 MiB。'); return }
    if (pages.length > 1 && pages.some(page => !/\.(png|jpe?g)$/i.test(page.file.name))) { setError('多页合读只支持JPG/PNG图片；PDF、DOCX请单独上传。'); return }
    lock.current = true; setBusy(true); setError('')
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
      if (sources.length > 1) await adminApi.mutate<BatchRow>('/sensor-document-batches', 'POST', { organization_id: organizationId, template_id: templateId.current, document_ids: sources.map(source => source.document_id) }, { idempotencyKey: `pages-${pages.map(page => page.key.slice(0, 20)).join('-')}` })
      if (mounted.current) { setRefresh(v => v + 1); setPages([]); uploaded.current.clear(); if (input.current) input.current.value = '' }
    } catch (reason) { if (mounted.current) { setError(message(reason)); setRefresh(v => v + 1) } }
    finally { lock.current = false; if (mounted.current) setBusy(false) }
  }
  const extract = async (source: DocumentRow | BatchRow) => {
    if (lock.current || !canEdit) return
    const batch = 'batch_id' in source
    const id = batch ? source.batch_id : source.document_id
    const key = `${batch ? 'batch' : 'document'}-${id}-v${source.revision}`
    progressRequest.current++
    lock.current = true; setBusy(true); setError('')
    if ((job?.batch_id === id || job?.document_id === id) && ['FAILED', 'CANCELLED'].includes(job.status)) { extractionKeys.current.delete(key); setJob(null) }
    if (!extractionKeys.current.has(key)) extractionKeys.current.set(key, crypto.randomUUID())
    try {
      const value = await adminApi.mutate<Job>(`/${batch ? 'sensor-document-batches' : 'sensor-documents'}/${id}/extract`, 'POST', batch ? { expected_batch_revision: source.revision } : { expected_document_revision: source.revision }, { idempotencyKey: extractionKeys.current.get(key)! })
      if (mounted.current) { setJob(value); setRefresh(v => v + 1) }
    } catch (reason) { if (mounted.current) setError(message(reason)) }
    finally { lock.current = false; if (mounted.current) setBusy(false) }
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
  return <section className="sensor-documents"><h2>说明书资料</h2><p>一份说明书可选择2至8张JPG/PNG照片一起识别，总大小不超过8 MiB。PDF、DOCX目前仅单独隔离保存。识别摘录未经核实，必须对照原文确认后才能发布。</p>
    {canEdit && <><div className="collection-document-upload"><label>选择说明书文件<input ref={input} type="file" multiple accept=".jpg,.jpeg,.png,.pdf,.docx" disabled={busy} onChange={e => choose(e.target.files)} /></label><button className="secondary" disabled={busy || !pages.length} onClick={() => { void upload() }}>{busy ? '正在处理…' : '上传并保留原文'}</button></div>
      {pages.length > 0 && <ol>{pages.map((page, index) => <li key={page.key}>{page.file.name} <button className="text-button" aria-label={`上移第${index + 1}页`} disabled={busy || index === 0} onClick={() => move(index, -1)}>上移</button><button className="text-button" aria-label={`下移第${index + 1}页`} disabled={busy || index === pages.length - 1} onClick={() => move(index, 1)}>下移</button></li>)}</ol>}</>}
    {error && <p role="alert" className="form-error">{error}</p>}
    {batches.map((batch, index) => <div className="sensor-document-row" key={batch.batch_id}><span>{batch.documents?.[0]?.original_filename ?? `说明书照片组 ${index + 1}`}<small className="asset-code">共{batch.item_count}页 · 按已保存页序合读</small>{batch.documents && <details><summary>查看各页原文</summary><ol>{batch.documents.map(page => <li key={page.document_id}><a href={`/api/iot/admin/v1/sensor-documents/${page.document_id}/content`} target="_blank" rel="noreferrer">{page.original_filename}</a></li>)}</ol></details>}</span>{canEdit && <button className="secondary" disabled={busy} onClick={() => { void extract(batch) }}>合读照片组</button>}{batch.latest_job_id && <button className="text-button" disabled={busy} onClick={() => { void progress(batch.latest_job_id!) }}>查看合读进度</button>}</div>)}
    {documents.map(document => <div className="sensor-document-row" key={document.document_id}><span>{document.original_filename}<small className="asset-code">{document.state === 'READY' ? '结构校验通过，尚未进行恶意软件扫描' : '已隔离，等待安全解析支持'}</small></span><a href={`/api/iot/admin/v1/sensor-documents/${document.document_id}/content`} target="_blank" rel="noreferrer">查看原文</a>{canEdit && <button className="secondary" disabled={busy || document.state !== 'READY'} onClick={() => { void extract(document) }}>识别为候选草稿</button>}{document.latest_job_id && <button className="text-button" disabled={busy} onClick={() => { void progress(document.latest_job_id!) }}>查看识别进度</button>}</div>)}
    {job && <div role="status" className="boundary-note"><p>{jobText[job.status] ?? '等待状态确认'}</p>{job.error_code && <p>原因：{job.error_code}。失败任务不会自动重复调用模型；重新识别可能再次计费。</p>}{job.status === 'SUCCEEDED' && <button className="primary" disabled={busy || !canEdit} onClick={() => { void review() }}>打开候选草稿核对</button>}</div>}
  </section>
}
