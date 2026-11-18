import { timeZoneLabel } from './timeZoneLabel'
import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import FarmFiles from './FarmFiles'
import type { FarmUploadedFile } from './FarmFiles'
import { ConditionFields } from './AlertRuleEditor'
import { FarmClient, FarmRequestError, farmError, releaseFarmMediaUrl, isMediaGrantError } from './api/farm'
import { conditionPreview, invalidateAlertAccess, newCondition } from './alertRuleCenterTypes'
import type { AlertRuleDefinition, RuleMetricOption } from './alertRuleCenterTypes'
import type { FarmResource } from './farmTypes'
import { pondAlertTime } from './pondAlertTypes'

type Definition = Partial<AlertRuleDefinition>
interface Access { can_read: boolean; can_edit: boolean; can_create_draft: boolean }
interface ImportRow { import_id: string; asset_id: string; title: string; state: string; version: number; page_count?: number | null; error_message?: string | null; can_retry: boolean; can_cancel: boolean; candidates?: CandidateSummary[]; missing_text_pages?: number[] }
interface CandidateSummary { candidate_id: string; title: string; version: number; state: string; source_pages: number[]; unresolved_count: number; rule_id?: string | null }
interface Reference { segment_id: string; page_no: number; quote: string; asset_sha256: string; extractor_version: string }
interface Baseline { baseline_id: string; version: number; unit_id: string; status: string; metric_code: number; value: string; unit: string }
interface CandidateHistory { version: number; state: string; reason: string; changed_at: string }
interface CandidateVersion extends CandidateHistory { candidate_id: string; definition: Definition; unresolved: string[]; source_refs: Reference[] }
interface Candidate { import_id: string; candidate_id: string; version: number; state: string; definition: Definition; unresolved: string[]; source_refs: Reference[]; rule_id?: string | null; rule_version?: number | null; versions?: CandidateHistory[]; versions_has_more?: boolean; versions_next_cursor?: string | null }
interface Options { permissions: Access; metric_options: RuleMetricOption[]; unit_options: FarmResource[]; species_options: FarmResource[]; standard_options: FarmResource[]; baseline_permissions: Record<string, boolean>; baselines: Baseline[] }
interface Segment { segment_id: string; page_no: number; quote: string; position: number }
interface Page { import_id: string; page_no: number; page_count: number; segments: Segment[] }
const states: Record<string, string> = { QUEUED: '等待文字提取', RUNNING: '正在提取文字', READY: '原文已就绪', TEXT_REQUIRED: '缺少文字层', FAILED: '文字提取未完成', CANCELLED: '已取消提取', NEEDS_REVIEW: '待逐条核对', SKIPPED: '已跳过', DRAFT_CREATED: '已生成草稿' }
const errorCode = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const uncertain = (error: unknown) => {
  const status = error && typeof error === 'object' && 'status' in error ? Number(error.status) : 0
  return error instanceof SyntaxError || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_2|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(errorCode(error))
}
const validImport = (value: ImportRow) => Boolean(value && typeof value.import_id === 'string' && Number.isInteger(value.version) && states[value.state])
const invalidReceipt = () => new FarmRequestError('RESPONSE_INVALID', '操作回执未确认，请继续原请求。')
const str = (value: unknown) => typeof value === 'string' ? value : ''
function useRead<T>(client: FarmClient, path: string | null, revision: number | string, valid: (value: T) => boolean): { data?: T; error?: string; loading: boolean } {
  const [state, setState] = useState<{ key: string; data?: T; error?: string; loading: boolean }>({ key: '', loading: false })
  const validator = useRef(valid); validator.current = valid
  const key = path + ':' + revision
  useEffect(() => {
    if (!path) return
    const controller = new AbortController(); setState({ key, loading: true })
    void client.request<T>(path, 'GET', undefined, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (!validator.current(data)) throw new Error('资料未完整读取，请重新读取。')
      setState({ key, data, loading: false })
    }).catch(error => { if (!controller.signal.aborted) { invalidateAlertAccess(error); setState({ key, error: farmError(error), loading: false }) } })
    return () => controller.abort()
  }, [client, path, key])
  return path && state.key === key ? state : { loading: Boolean(path) }
}

export default function AlertRuleImports({ client, company, permissions, onOpenRules }: { client: FarmClient; company: string; permissions: string[]; onOpenRules?: () => void }) {
  const context = company + ':' + [...permissions].sort().join(','), canEdit = permissions.includes('iot.alert_imports.edit')
  const [deniedContext, setDeniedContext] = useState('')
  const canRead = deniedContext !== context && (canEdit || permissions.includes('iot.alert_imports.read'))
  const [revision, setRevision] = useState(0), [paging, setPaging] = useState({ context, cursor: '' }), [selected, setSelected] = useState({ context, id: '' }), [pageNo, setPageNo] = useState(1), [selection, setSelection] = useState<{ key: string; values: Record<string, Segment> }>({ key: '', values: {} }), [dialog, setDialog] = useState<{ context: string; type: 'upload' | 'candidate' | 'selection' | 'retry' | 'cancel'; id?: string } | null>(null), [media, writeMedia] = useState<{ context: string; url?: string; error?: string } | null>(null)
  const ownedMedia = useRef<string | undefined>(undefined), mediaAbort = useRef<AbortController | null>(null)
  const setMedia = (next: { context: string; url?: string; error?: string } | null) => { if (ownedMedia.current !== next?.url) releaseFarmMediaUrl(ownedMedia.current); ownedMedia.current = next?.url; writeMedia(next) }
  useEffect(() => () => { mediaAbort.current?.abort(); releaseFarmMediaUrl(ownedMedia.current); ownedMedia.current = undefined }, [context])
  const cursor = paging.context === context ? paging.cursor : ''
  const setCursor = (value: string) => setPaging({ context, cursor: value })
  const importId = selected.context === context ? selected.id : '', key = context + ':' + importId
  const chosen = selection.key === key ? selection.values : {}
  const path = (suffix: string) => client.organizationPath(company, suffix)
  const options = useRead<Options>(client, canRead ? path('/alert-rule-import-options') : null, context, value => Boolean(value?.permissions && Array.isArray(value.metric_options) && Array.isArray(value.unit_options) && Array.isArray(value.species_options) && Array.isArray(value.standard_options) && value.baseline_permissions && Array.isArray(value.baselines)))
  const editAllowed = canEdit && options.data?.permissions.can_edit === true
  const library = useRead<{ items: ImportRow[]; has_more: boolean; next_cursor: string | null }>(client, canRead ? path('/alert-rule-imports' + (cursor ? '?cursor=' + encodeURIComponent(cursor) : '')) : null, revision, value => Array.isArray(value?.items) && value.items.every(validImport) && typeof value.has_more === 'boolean')
  const meta = useRead<ImportRow>(client, canRead && importId ? path('/alert-rule-imports/' + encodeURIComponent(importId)) : null, revision, value => validImport(value) && value.import_id === importId && Array.isArray(value.candidates))
  const page = useRead<Page>(client, canRead && meta.data && meta.data.state === 'READY' && meta.data.page_count ? path('/alert-rule-imports/' + encodeURIComponent(importId) + '/pages?page_no=' + pageNo) : null, 0, value => value?.import_id === importId && value.page_no === pageNo && Array.isArray(value.segments))
  const polling = useRef({ key, count: 0 }), mediaSequence = useRef(0), currentContext = useRef(context), alive = useLive()
  currentContext.current = context
  const clearMedia = () => { mediaSequence.current += 1; mediaAbort.current?.abort(); setMedia(null) }
  useEffect(clearMedia, [context])
  useEffect(() => { const clear = () => { clearMedia(); setDeniedContext(context) }; const events = ['huahai-permissions-changed', 'huahai-admin-session-ended', 'huahai-alert-access-ended']; for (const event of events) window.addEventListener(event, clear); return () => { for (const event of events) window.removeEventListener(event, clear) } }, [context])
  useEffect(() => {
    if (polling.current.key !== key) polling.current = { key, count: 0 }
    if (!canRead || !meta.data || !['QUEUED', 'RUNNING'].includes(meta.data.state) || polling.current.count >= 60) return
    const timer = window.setTimeout(() => { polling.current.count += 1; setRevision(value => value + 1) }, 2500)
    return () => window.clearTimeout(timer)
  }, [key, meta.data, canRead])
  const changed = () => setRevision(value => value + 1)
  function choose(id: string) { clearMedia(); setSelected({ context, id }); setPageNo(1); setSelection({ key: context + ':' + id, values: {} }) }
  async function openOriginal() {
    if (!meta.data) return
    mediaAbort.current?.abort(); const controller = new AbortController(); mediaAbort.current = controller
    const controllerContext = context, ticket = ++mediaSequence.current; setMedia({ context })
    try { const url = await client.mediaUrl(company, meta.data.asset_id, 'VIEW', controller.signal); if (alive.current && currentContext.current === controllerContext && ticket === mediaSequence.current) setMedia({ context: controllerContext, url }); else releaseFarmMediaUrl(url) }
    catch (error) {
      if (!alive.current || currentContext.current !== controllerContext || ticket !== mediaSequence.current || controller.signal.aborted) return
      if (!isMediaGrantError(error)) invalidateAlertAccess(error)
      setMedia({ context: controllerContext, error: farmError(error) })
    }
  }
  const active = dialog?.context === context ? dialog : null
  if (deniedContext === context) return <p role="alert" className="alert-message">访问权限已变化，请重新读取公司资料。</p>
  return <><header className="alert-page-header"><h2>资料导入</h2><div className="alert-row-actions"><button type="button" className="secondary" onClick={() => { polling.current.count = 0; changed() }}>重新读取</button>{editAllowed && <button type="button" className="primary" onClick={() => setDialog({ context, type: 'upload' })}>上传PDF</button>}</div></header>
    {(library.loading || options.loading) && <p role="status">正在读取资料…</p>}{[library.error, options.error].filter(Boolean).map((error, index) => <p key={index} role="alert" className="alert-message">{error}</p>)}
    {library.data && <><ul className="alert-list">{library.data.items.map(row => <li key={row.import_id}><div className="alert-row-head"><h3>{row.title}</h3><span className="alert-state">{states[row.state]}</span></div><button type="button" className="secondary" onClick={() => choose(row.import_id)}>查看资料与候选</button></li>)}</ul>{!library.data.items.length && <p className="alert-empty">当前没有导入资料。</p>}{library.data.has_more && <button type="button" className="secondary" disabled={!library.data.next_cursor} onClick={() => { choose(''); setCursor(library.data!.next_cursor!) }}>下一页资料</button>}{cursor && <button type="button" className="secondary" onClick={() => setCursor('')}>返回第一页</button>}</>}
    {meta.loading && <p role="status">正在读取原文与候选…</p>}{meta.error && <p role="alert" className="alert-message">{meta.error}</p>}{meta.data && <section><header className="alert-page-header"><h3>{meta.data.title}</h3><button type="button" className="secondary" onClick={() => { void openOriginal() }}>查看PDF原件</button></header><div className="alert-inline-facts"><span>{states[meta.data.state]}</span><span>版本 {meta.data.version}</span>{meta.data.page_count ? <span>{meta.data.page_count} 页</span> : null}</div>{meta.data.error_message && <p role="alert" className="alert-message">{meta.data.error_message}</p>}{meta.data.state === 'TEXT_REQUIRED' && <p className="alert-message">本资料没有可读取的文字层，尚未生成候选。</p>}{Boolean(meta.data.missing_text_pages?.length) && meta.data.state === 'READY' && <p className="alert-message">第 {meta.data.missing_text_pages!.join('、')} 页没有文字层，提取范围不完整。</p>}{editAllowed && <div className="alert-row-actions">{meta.data.can_retry && <button type="button" className="secondary" onClick={() => setDialog({ context, type: 'retry' })}>继续文字提取</button>}{meta.data.can_cancel && <button type="button" className="secondary" onClick={() => setDialog({ context, type: 'cancel' })}>取消文字提取</button>}</div>}
    {meta.data.state === 'READY' && <div className="alert-form-grid"><section><label>原文页码<select value={pageNo} onChange={event => setPageNo(Number(event.target.value))}>{Array.from({ length: meta.data!.page_count ?? 0 }, (_, index) => <option key={index + 1} value={index + 1}>第 {index + 1} 页</option>)}</select></label>{page.loading && <p role="status">正在读取本页…</p>}{page.error && <p role="alert">{page.error}</p>}{page.data?.segments.map(segment => <label key={segment.segment_id} className="alert-condition-group" style={{ display: 'block' }}>{editAllowed && <input type="checkbox" aria-label={'选择第' + segment.page_no + '页片段' + (segment.position + 1)} checked={Boolean(chosen[segment.segment_id])} disabled={!chosen[segment.segment_id] && Object.keys(chosen).length >= 16} onChange={event => setSelection(current => { const values = current.key === key ? { ...current.values } : {}; if (event.target.checked) values[segment.segment_id] = segment; else delete values[segment.segment_id]; return { key, values } })} />}<pre style={{ fontFamily: 'inherit', fontSize: 'inherit', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{segment.quote}</pre></label>)}{page.data && !page.data.segments.length && <p className="alert-empty">本页没有文字层。</p>}{editAllowed && <div className="alert-row-actions"><button type="button" className="primary" disabled={!Object.keys(chosen).length} onClick={() => setDialog({ context, type: 'selection' })}>从已选 {Object.keys(chosen).length} 段建立候选</button>{Object.keys(chosen).length > 0 && <button type="button" className="secondary" onClick={() => setSelection({ key, values: {} })}>清空选段</button>}</div>}</section><section><h3>逐条核对</h3><ul className="alert-list">{meta.data.candidates!.map((row, index) => <li key={row.candidate_id}><h4>{row.title || '候选 ' + (index + 1)}</h4><div className="alert-inline-facts"><span>{states[row.state]}</span><span>来源第 {row.source_pages.join('、')} 页</span>{row.unresolved_count > 0 && <span>{row.unresolved_count} 项待核对</span>}</div><button type="button" className="secondary" onClick={() => setDialog({ context, type: 'candidate', id: row.candidate_id })}>{editAllowed ? '逐条核对候选' : '查看候选'}</button></li>)}</ul>{!meta.data.candidates!.length && <p className="alert-empty">选择原文片段后建立候选；文字提取不会自动生成已核对规则。</p>}</section></div>}</section>}
    {active?.type === 'upload' && <UploadDialog client={client} company={company} onClose={() => setDialog(null)} onSaved={row => { setDialog(null); choose(row.import_id); setCursor(''); changed() }} />}
    {active?.type === 'selection' && meta.data && <SelectionDialog client={client} company={company} importId={importId} segments={Object.values(chosen)} onClose={() => setDialog(null)} onSaved={candidate => { setSelection({ key, values: {} }); setDialog({ context, type: 'candidate', id: candidate.candidate_id }); changed() }} />}
    {(active?.type === 'retry' || active?.type === 'cancel') && meta.data && <TaskDialog client={client} company={company} item={meta.data} cancelling={active.type === 'cancel'} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); changed() }} />}
    {active?.type === 'candidate' && active.id && options.data && <CandidateDialog key={context + ':' + active.id} client={client} company={company} candidateId={active.id} options={{ ...options.data, permissions: { ...options.data.permissions, can_edit: editAllowed, can_create_draft: editAllowed && options.data.permissions.can_create_draft } }} onClose={() => setDialog(null)} onChanged={changed} onOpenRules={onOpenRules} />}
    {media?.context === context && <AssetDialog title="资料原件" onClose={clearMedia}>{media.error ? <p role="alert">{media.error}</p> : media.url ? <a href={media.url} target="_blank" rel="noreferrer">打开PDF原件</a> : <p role="status">正在读取原件链接…</p>}</AssetDialog>}
  </>
}

function useLive() {
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  return alive
}
function UploadDialog({ client, company, onClose, onSaved }: { client: FarmClient; company: string; onClose: () => void; onSaved: (row: ImportRow) => void }) {
  const [file, setFile] = useState<FarmUploadedFile | null>(null), [title, setTitle] = useState(''), [uploadKey, setUploadKey] = useState(0), [uploading, setUploading] = useState(false), [busy, setBusy] = useState(false), [unknown, setUnknown] = useState(false), [error, setError] = useState('')
  const alive = useLive(), pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false)
  async function save() {
    if (lock.current || uploading) return
    lock.current = true; setBusy(true); setError('')
    try {
      if (!pending.current && (!file || !title.trim())) throw new Error('请先上传并校验PDF，填写资料名称。')
      pending.current ??= { client_command_id: crypto.randomUUID(), asset_id: file!.asset_id, title: title.trim() }
      const row = await client.request<ImportRow>(client.organizationPath(company, '/alert-rule-imports'), 'POST', pending.current)
      if (!alive.current) return
      if (!validImport(row) || row.asset_id !== pending.current.asset_id || row.version !== 1) throw invalidReceipt()
      pending.current = null; setUnknown(false); onSaved(row)
    } catch (caught) { if (alive.current) { if (invalidateAlertAccess(caught)) return; setError(farmError(caught)); setUnknown(Boolean(pending.current) && uncertain(caught)); if (!uncertain(caught)) pending.current = null } }
    finally { if (alive.current) { setBusy(false); lock.current = false } }
  }
  return <AssetDialog title="上传预警资料" closeDisabled={busy || unknown || uploading} onClose={() => { if (!busy && !unknown && !uploading) onClose() }}><div className="alert-rule-editor"><fieldset disabled={busy || unknown || uploading}><label>资料名称<input value={title} maxLength={200} onChange={event => setTitle(event.target.value)} /></label></fieldset>{file ? <div className="alert-row-actions"><p>{file.name} · 已校验</p><button type="button" className="secondary" disabled={busy || unknown} onClick={() => { if (title === file.name) setTitle(''); setFile(null); setUploadKey(value => value + 1) }}>更换PDF</button></div> : <FarmFiles key={uploadKey} client={client} company={company} purpose="ALERT_RULE_IMPORT" disabled={busy || unknown} onBusyChange={setUploading} onUploaded={value => { setFile(value); if (!title.trim()) setTitle(value.name) }} />}{error && <p role="alert" className="alert-message">{error}</p>}{unknown && <p role="status">结果未确认，内容已锁定，请继续原请求。</p>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || unknown || uploading} onClick={onClose}>返回</button><button type="button" className="primary" disabled={busy || uploading || !file} onClick={() => { void save() }}>{unknown ? '继续原请求' : '保存资料并提取文字'}</button></div></div></AssetDialog>
}
function SelectionDialog({ client, company, importId, segments, onClose, onSaved }: { client: FarmClient; company: string; importId: string; segments: Segment[]; onClose: () => void; onSaved: (row: Candidate) => void }) {
  const [busy, setBusy] = useState(false), [unknown, setUnknown] = useState(false), [error, setError] = useState('')
  const alive = useLive(), pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false)
  async function save() {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try {
      pending.current ??= { client_command_id: crypto.randomUUID(), segment_ids: segments.map(row => row.segment_id) }
      const row = await client.request<Candidate>(client.organizationPath(company, '/alert-rule-imports/' + encodeURIComponent(importId) + '/candidates'), 'POST', pending.current)
      if (!alive.current) return
      if (typeof row?.candidate_id !== 'string' || row.import_id !== importId || row.version !== 1 || row.state !== 'NEEDS_REVIEW') throw invalidReceipt()
      pending.current = null; setUnknown(false); onSaved(row)
    } catch (caught) { if (alive.current) { if (invalidateAlertAccess(caught)) return; setError(farmError(caught)); setUnknown(Boolean(pending.current) && uncertain(caught)); if (!uncertain(caught)) pending.current = null } }
    finally { if (alive.current) { setBusy(false); lock.current = false } }
  }
  return <AssetDialog title="从原文建立候选" closeDisabled={busy || unknown} onClose={() => { if (!busy && !unknown) onClose() }}><div className="alert-rule-editor">{segments.map(row => <blockquote key={row.segment_id}><p>第 {row.page_no} 页</p><p style={{ whiteSpace: 'pre-wrap' }}>{row.quote}</p></blockquote>)}{error && <p role="alert" className="alert-message">{error}</p>}{unknown && <p role="status">结果未确认，请继续原请求。</p>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || unknown} onClick={onClose}>返回</button><button type="button" className="primary" disabled={busy} onClick={() => { void save() }}>{unknown ? '继续原请求' : '建立待核对候选'}</button></div></div></AssetDialog>
}
function TaskDialog({ client, company, item, cancelling, onClose, onSaved }: { client: FarmClient; company: string; item: ImportRow; cancelling: boolean; onClose: () => void; onSaved: () => void }) {
  const [reason, setReason] = useState(''), [busy, setBusy] = useState(false), [unknown, setUnknown] = useState(false), [conflict, setConflict] = useState(false), [error, setError] = useState('')
  const alive = useLive(), pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false)
  async function save() {
    if (lock.current || conflict) return
    lock.current = true; setBusy(true); setError('')
    try {
      if (!pending.current && !reason.trim()) throw new Error('请填写操作原因。')
      pending.current ??= { client_command_id: crypto.randomUUID(), expected_version: item.version, reason: reason.trim() }
      const row = await client.request<ImportRow>(client.organizationPath(company, '/alert-rule-imports/' + encodeURIComponent(item.import_id) + (cancelling ? '/cancel' : '/extract')), 'POST', pending.current)
      if (!alive.current) return
      if (!validImport(row) || row.import_id !== item.import_id || row.version !== item.version + 1) throw invalidReceipt()
      pending.current = null; setUnknown(false); onSaved()
    } catch (caught) { if (alive.current) { if (invalidateAlertAccess(caught)) return; setError(farmError(caught)); setUnknown(Boolean(pending.current) && uncertain(caught)); setConflict(errorCode(caught) === 'VERSION_CONFLICT'); if (!uncertain(caught)) pending.current = null } }
    finally { if (alive.current) { setBusy(false); lock.current = false } }
  }
  return <AssetDialog title={cancelling ? '取消文字提取' : '继续文字提取'} closeDisabled={busy || unknown} onClose={() => { if (!busy && !unknown) onClose() }}><div className="alert-rule-editor"><p>{item.title} · 第 {item.version} 版</p><label>操作原因<textarea disabled={busy || unknown || conflict} value={reason} onChange={event => setReason(event.target.value)} /></label>{error && <p role="alert" className="alert-message">{error}</p>}{unknown && <p role="status">结果未确认，请继续原请求。</p>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || unknown} onClick={onClose}>返回</button><button type="button" className="primary" disabled={busy || conflict} onClick={() => { void save() }}>{unknown ? '继续原请求' : cancelling ? '确认取消' : '继续提取'}</button></div></div></AssetDialog>
}
interface PendingCandidate { kind: 'save' | 'skip' | 'create-draft'; body: Record<string, unknown>; after?: 'skip' | 'create-draft' }
function CandidateDialog({ client, company, candidateId, options, onClose, onChanged, onOpenRules }: { client: FarmClient; company: string; candidateId: string; options: Options; onClose: () => void; onChanged: () => void; onOpenRules?: () => void }) {
  const [row, setRow] = useState<Candidate | null>(null), [definition, setDefinition] = useState<Definition>({}), [unresolved, setUnresolved] = useState(''), [reason, setReason] = useState(''), [baselines, setBaselines] = useState<Baseline[]>([]), [baselineError, setBaselineError] = useState(''), [busy, setBusy] = useState(false), [loading, setLoading] = useState(true), [unknown, setUnknown] = useState(false), [conflict, setConflict] = useState<Candidate | null>(null), [error, setError] = useState(''), [notice, setNotice] = useState(''), [historyBusy, setHistoryBusy] = useState(false), [historyError, setHistoryError] = useState(''), [historical, setHistorical] = useState<CandidateVersion | null>(null)
  const alive = useLive(), pending = useRef<PendingCandidate | null>(null), lock = useRef(false), historySequence = useRef(0)
  const path = client.organizationPath(company, '/alert-rule-import-candidates/' + encodeURIComponent(candidateId))
  useEffect(() => {
    const controller = new AbortController()
    void client.request<Candidate>(path, 'GET', undefined, controller.signal).then(value => { if (controller.signal.aborted) return; if (value?.candidate_id !== candidateId || !Number.isInteger(value.version) || !Array.isArray(value.source_refs) || !value.definition || !Array.isArray(value.unresolved)) throw new Error('候选未完整读取。'); setRow(value); setDefinition(structuredClone(value.definition)); setUnresolved(value.unresolved.join('\n')) }).catch(caught => { if (!controller.signal.aborted) { invalidateAlertAccess(caught); setError(farmError(caught)) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [client, path, candidateId])
  useEffect(() => {
    if (!Object.values(options.baseline_permissions).some(Boolean)) return
    const controller = new AbortController()
    void (async () => { const confirmed: Baseline[] = []; for (let at = 0; at < options.baselines.length; at += 6) { const batch = await Promise.all(options.baselines.slice(at, at + 6).map(baseline => client.request<{ items: Baseline[] }>(client.organizationPath(company, '/alert-baselines/' + encodeURIComponent(baseline.baseline_id) + '/versions'), 'GET', undefined, controller.signal))); if (controller.signal.aborted) return; for (const result of batch) { if (!Array.isArray(result.items)) throw new Error('固定基线版本未完整读取。'); confirmed.push(...result.items.filter(value => value.status === 'CONFIRMED')) } } setBaselines(confirmed) })().catch(caught => { if (!controller.signal.aborted) { invalidateAlertAccess(caught); setBaselineError(farmError(caught)) } })
    return () => controller.abort()
  }, [client, company, options.baselines, options.baseline_permissions])
  const disabled = loading || busy || unknown || Boolean(conflict) || !options.permissions.can_edit || row?.state === 'DRAFT_CREATED'
  const update = (patch: Definition) => { setDefinition(current => ({ ...current, ...patch })); setNotice('') }
  function refreshHistory(version: number) {
    const ticket = ++historySequence.current
    void client.request<Candidate>(path).then(value => {
      if (!alive.current || ticket !== historySequence.current) return
      if (value?.candidate_id !== candidateId || !Array.isArray(value.versions) || value.version < version) throw new Error('候选历史未完整读取。')
      if (value.version === version) setRow(value)
      else setConflict(value)
    }).catch(caught => { if (alive.current && ticket === historySequence.current) { invalidateAlertAccess(caught); setError('历史读取失败：' + farmError(caught)) } })
  }
  async function readHistory(version?: number) {
    if (!row || busy || unknown || historyBusy) return
    const ticket = ++historySequence.current
    setHistoryBusy(true); setHistoryError('')
    try {
      if (version !== undefined) {
        const value = await client.request<CandidateVersion>(path + '/versions/' + version)
        if (!alive.current || ticket !== historySequence.current) return
        if (value?.candidate_id !== candidateId || value.version !== version || !value.definition || !Array.isArray(value.source_refs) || !Array.isArray(value.unresolved)) throw new Error('历史版本未完整读取。')
        setHistorical(value)
      } else {
        if (!row.versions_next_cursor) return
        const value = await client.request<{ items: CandidateHistory[]; has_more: boolean; next_cursor: string | null }>(path + '/versions?cursor=' + encodeURIComponent(row.versions_next_cursor))
        if (!alive.current || ticket !== historySequence.current) return
        if (!Array.isArray(value?.items) || !value.items.every(item => Number.isInteger(item.version) && states[item.state]) || typeof value.has_more !== 'boolean' || value.has_more && typeof value.next_cursor !== 'string') throw new Error('历史列表未完整读取。')
        setRow(current => current ? { ...current, versions: [...(current.versions ?? []), ...value.items.filter(item => !current.versions?.some(old => old.version === item.version))], versions_has_more: value.has_more, versions_next_cursor: value.next_cursor } : current)
      }
    } catch (caught) { if (alive.current && ticket === historySequence.current) { invalidateAlertAccess(caught); setHistoryError(farmError(caught)) } }
    finally { if (alive.current && ticket === historySequence.current) setHistoryBusy(false) }
  }
  async function execute(request: PendingCandidate) {
    pending.current = request
    const result = await client.request<Candidate & { rule_id: string; candidate_version: number; draft_definition: AlertRuleDefinition; status: string }>(path + (request.kind === 'save' ? '' : '/' + request.kind), request.kind === 'save' ? 'PUT' : 'POST', request.body)
    if (!alive.current) return
    if (request.kind === 'create-draft') {
      if (typeof result?.rule_id !== 'string' || result.candidate_id !== candidateId || result.candidate_version !== Number(request.body.expected_version) + 1 || !result.draft_definition || result.version !== 1 || result.status !== 'DRAFT') throw invalidReceipt()
      pending.current = null; setUnknown(false); setRow(current => current ? { ...current, state: 'DRAFT_CREATED', version: result.candidate_version, rule_id: result.rule_id, rule_version: result.version } : current); setNotice('规则草稿已生成，尚未启用。'); refreshHistory(result.candidate_version); onChanged(); return
    }
    if (result?.candidate_id !== candidateId || result.version !== Number(request.body.expected_version) + 1 || !Array.isArray(result.source_refs) || result.state !== (request.kind === 'skip' ? 'SKIPPED' : 'NEEDS_REVIEW')) throw invalidReceipt()
    pending.current = null; setUnknown(false); setRow(result)
    if (request.after) { await execute({ kind: request.after, body: { client_command_id: crypto.randomUUID(), expected_version: result.version, reason: request.body.reason } }); return }
    setNotice(request.kind === 'skip' ? '候选已跳过，原文和历史保留。' : '候选已保存。'); refreshHistory(result.version); onChanged()
  }
  async function save(after?: 'skip' | 'create-draft') {
    if (lock.current || !row || conflict || !options.permissions.can_edit) return
    historySequence.current += 1; setHistoryBusy(false)
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const questions = unresolved.split('\n').map(value => value.trim()).filter(Boolean)
      if (!pending.current && !reason.trim()) throw new Error('请填写核对或修改原因。')
      if (!pending.current && after === 'create-draft' && questions.length) throw new Error('请先解决待核对项，再生成规则草稿。')
      await execute(pending.current ?? { kind: 'save', body: { client_command_id: crypto.randomUUID(), expected_version: row.version, definition, unresolved: questions, reason: reason.trim() }, after })
    } catch (caught) {
      if (!alive.current) return
      if (invalidateAlertAccess(caught)) return
      setError(farmError(caught)); setUnknown(Boolean(pending.current) && uncertain(caught))
      if (errorCode(caught) === 'VERSION_CONFLICT') void client.request<Candidate>(path).then(value => { if (alive.current && value?.candidate_id === candidateId && Number.isInteger(value.version)) setConflict(value) }).catch(failed => { if (alive.current) { invalidateAlertAccess(failed); setError(farmError(failed)) } })
      if (!uncertain(caught)) pending.current = null
    } finally { if (alive.current) { setBusy(false); lock.current = false } }
  }
  const units: FarmResource[] = [...options.unit_options, ...(definition.unit_ids ?? []).filter(id => !options.unit_options.some(unit => unit.unit_id === id)).map(unit_id => ({ unit_id, name: '原适用塘（当前范围待核对）' }))]
  return <AssetDialog title="逐条核对资料候选" closeDisabled={busy || unknown} onClose={() => { if (!busy && !unknown) onClose() }}><div className="alert-rule-editor">{loading && <p role="status">正在读取候选…</p>}{row && <><section><h3>原文依据</h3>{row.source_refs.map(ref => <blockquote key={ref.segment_id}><strong>第 {ref.page_no} 页</strong><p style={{ whiteSpace: 'pre-wrap' }}>{ref.quote}</p></blockquote>)}</section><fieldset disabled={disabled}><legend>候选规则</legend><label>规则名称<input value={definition.title ?? ''} maxLength={200} onChange={event => update({ title: event.target.value })} /></label><div className="alert-unit-checks">{units.map(unit => <label key={str(unit.unit_id)}><input type="checkbox" checked={definition.unit_ids?.includes(str(unit.unit_id)) ?? false} onChange={event => update({ unit_ids: event.target.checked ? [...(definition.unit_ids ?? []), str(unit.unit_id)] : definition.unit_ids?.filter(value => value !== unit.unit_id) })} />{str(unit.base_name)}{unit.base_name ? ' · ' : ''}{str(unit.name)}</label>)}</div><h4>品种（选填）</h4><div className="alert-unit-checks">{options.species_options.map(species => <label key={str(species.species_id)}><input type="checkbox" checked={definition.species_ids?.includes(str(species.species_id)) ?? false} onChange={event => update({ species_ids: event.target.checked ? [...(definition.species_ids ?? []), str(species.species_id)] : definition.species_ids?.filter(id => id !== species.species_id) })} />{str(species.name)}</label>)}</div><h4>阶段标准（选填）</h4><div className="alert-unit-checks">{options.standard_options.map(standard => <label key={str(standard.standard_id)}><input type="checkbox" checked={definition.standard_ids?.includes(str(standard.standard_id)) ?? false} onChange={event => update({ standard_ids: event.target.checked ? [...(definition.standard_ids ?? []), str(standard.standard_id)] : definition.standard_ids?.filter(id => id !== standard.standard_id) })} />{str(standard.species_name) || '品种待核对'} · {str(standard.stage_name)}</label>)}</div>{baselineError && <p role="alert">固定基线读取失败：{baselineError}</p>}<ConditionFields value={definition.condition ?? newCondition()} onChange={condition => update({ condition })} metrics={options.metric_options} disabled={disabled} baselines={baselines.filter(baseline => definition.unit_ids?.includes(baseline.unit_id))} /><div className="alert-form-grid"><label>预警等级<select value={definition.severity ?? ''} onChange={event => update({ severity: event.target.value ? event.target.value as AlertRuleDefinition['severity'] : undefined })}><option value="">请选择</option><option value="WARNING">预警</option><option value="CRITICAL">严重</option></select></label>{(['sustain_seconds', 'recovery_seconds', 'stale_after_seconds'] as const).map((field, index) => <label key={field}>{['异常持续（秒）', '恢复持续（秒）', '数据有效期（秒）'][index]}<input type="number" min="0" value={definition[field] ?? ''} onChange={event => update({ [field]: event.target.value === '' ? undefined : Number(event.target.value) })} /></label>)}</div><label><input type="checkbox" checked={Boolean(definition.time_window)} onChange={event => update({ time_window: event.target.checked ? { start: '', end: '', timezone: '' } : undefined })} />使用固定时段</label>{definition.time_window && <div className="alert-form-grid">{(['start', 'end', 'timezone'] as const).map((field, index) => <label key={field}>{['时段开始', '时段结束', '基地时区'][index]}<input type={field === 'timezone' ? 'text' : 'time'} value={definition.time_window![field]} onChange={event => update({ time_window: { ...definition.time_window!, [field]: event.target.value } })} /></label>)}</div>}<label>待核对项（每行一项）<textarea value={unresolved} onChange={event => setUnresolved(event.target.value)} /></label><label>核对或修改原因<textarea value={reason} onChange={event => setReason(event.target.value)} /></label></fieldset><section><h3>版本记录</h3>{row.versions?.map(version => <div key={version.version}><p>第 {version.version} 版 · {states[version.state]} · {pondAlertTime(version.changed_at)} · {version.reason}</p><button type="button" className="secondary" disabled={busy || unknown || historyBusy} onClick={() => { void readHistory(version.version) }}>查看第 {version.version} 版</button></div>)}{row.versions_has_more && <button type="button" className="secondary" disabled={busy || unknown || historyBusy || !row.versions_next_cursor} onClick={() => { void readHistory() }}>更多历史</button>}{historyBusy && <p role="status">正在读取历史…</p>}{historyError && <p role="alert">历史读取失败：{historyError}</p>}{historical && <section aria-label={'候选第' + historical.version + '版详情'} className="alert-condition-group"><h4>候选第 {historical.version} 版</h4><p>{states[historical.state]} · {pondAlertTime(historical.changed_at)} · {historical.reason}</p><p>{historical.definition.title || '未填写名称'}</p><p>{historical.definition.condition ? conditionPreview(historical.definition.condition, options.metric_options) : '待完善条件'}</p><p>异常持续 {historical.definition.sustain_seconds ?? '未填写'} 秒；恢复持续 {historical.definition.recovery_seconds ?? '未填写'} 秒；数据有效期 {historical.definition.stale_after_seconds ?? '未填写'} 秒</p><p>适用塘：{historical.definition.unit_ids?.map(id => { const unit = options.unit_options.find(value => value.unit_id === id); return unit ? [str(unit.base_name), str(unit.name)].filter(Boolean).join(' · ') : '原适用塘（当前范围待核对）' }).join('、') || '未选择'}</p>{historical.definition.time_window && <p>时段 {historical.definition.time_window.start} 至 {historical.definition.time_window.end} · {timeZoneLabel(historical.definition.time_window.timezone)}</p>}{historical.unresolved.length > 0 && <p>待核对项：{historical.unresolved.join('；')}</p>}{historical.source_refs.map(ref => <blockquote key={ref.segment_id}><strong>第 {ref.page_no} 页</strong><p style={{ whiteSpace: 'pre-wrap' }}>{ref.quote}</p></blockquote>)}<button type="button" className="secondary" onClick={() => setHistorical(null)}>收起此版</button></section>}</section></>}{error && <p role="alert" className="alert-message">{error}</p>}{notice && <p role="status">{notice}</p>}{unknown && <p role="status">结果未确认，内容已锁定，请继续原请求。</p>}{conflict && <section><h3>当前服务器第 {conflict.version} 版</h3><p>{conflict.definition.title || '未填写名称'} · {states[conflict.state]}</p><p>{conditionPreview(conflict.definition.condition ?? newCondition(), options.metric_options)}</p><p>异常持续 {conflict.definition.sustain_seconds ?? '未填写'} 秒；恢复持续 {conflict.definition.recovery_seconds ?? '未填写'} 秒；数据有效期 {conflict.definition.stale_after_seconds ?? '未填写'} 秒</p><p>适用塘：{conflict.definition.unit_ids?.map(id => { const unit = options.unit_options.find(value => value.unit_id === id); return unit ? [str(unit.base_name), str(unit.name)].filter(Boolean).join(' · ') : '原适用塘（当前范围待核对）' }).join('、') || '未选择'}</p>{conflict.definition.time_window && <p>时段 {conflict.definition.time_window.start} 至 {conflict.definition.time_window.end} · {timeZoneLabel(conflict.definition.time_window.timezone)}</p>}{conflict.unresolved.length > 0 && <p>服务器待核对项：{conflict.unresolved.join('；')}</p>}<p>你的选择和原因保留在上方。</p><button type="button" className="secondary" onClick={() => { setRow(conflict); setConflict(null); setError('') }}>按当前版本继续核对</button></section>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || unknown} onClick={onClose}>返回资料</button>{unknown ? <button type="button" className="primary" disabled={busy} onClick={() => { void save() }}>继续原请求</button> : row?.state === 'DRAFT_CREATED' ? onOpenRules && <button type="button" className="primary" onClick={onOpenRules}>到规则库检查</button> : <><button type="button" className="secondary" disabled={disabled} onClick={() => { void save() }}>{busy ? '正在保存…' : '保存候选'}</button><button type="button" className="secondary" disabled={disabled} onClick={() => { void save('skip') }}>跳过候选</button>{options.permissions.can_create_draft && <button type="button" className="primary" disabled={disabled} onClick={() => { void save('create-draft') }}>核对并生成草稿</button>}</>}</div></div></AssetDialog>
}
