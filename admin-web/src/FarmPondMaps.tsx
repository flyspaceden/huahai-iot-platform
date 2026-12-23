import Identifier from './Identifier'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { farmError, releaseFarmMediaUrl, isMediaGrantError, FarmRequestError, type FarmClient } from './api/farm'
import FarmFiles, { type FarmUploadedFile } from './FarmFiles'
import type { FarmPage } from './farmTypes'
import type { FarmBootstrap } from './farmTypes'
import './farm-pond-maps.css'
import { Button, ListFrame, useListView } from './design'
import { useShowRow } from './farmUnitList'

type Job = { job_id: string; map_id: string; state: string; error_code?: string | null; apply_state?: string; status_label?: string; status_message?: string; version: number }
type PondMap = { map_id: string; station_id: string; title: string; asset_id: string; version: number; default_group_id?: string | null; latest_job: Job | null }
type MapItem = { item_id: string; job_id: string; code_text: string | null; normalized_code?: string | null; area_text: string | null; area_value: string | null; area_unit: string | null; bbox: number[] | null; uncertainties: string[]; source_text?: string; state: string; reason_codes: string[]; version: number; allowed_actions: string[]; can_open_unit?: boolean; matched_unit: { unit_id: string; code: string; area_value: string | null; area_unit: string | null; version: number } | null }
type Detail = { map: PondMap; items: MapItem[]; latest_job: Job | null }
type Options = { stations: { station_id: string; name: string }[]; groups: { group_id: string; station_id: string; name: string }[]; capabilities: { upload: boolean; analyze: boolean; resolve: boolean; correct_code?: boolean; create_unit: boolean; provider_configured: boolean } }
type Command = { kind: 'create' | 'analyze' | 'resolve'; path: string; body: Record<string, unknown> }
type ReviewDraft = { code: string; area: string; unit: string; group: string; reason: string }
const statuses: Record<string, string> = { QUEUED: '等待识别', RUNNING: '正在识别', SUCCEEDED: '识别完成', FAILED_BEFORE_ATTEMPT: '尚未调用识别服务', UNKNOWN: '未取得可用识别结果', HELD_PERMISSION: '权限已变更，等待核对', AUTO_CREATED: '已建档', MATCHED: '已匹配', NEEDS_REVIEW: '待核对', CORRECTED: '已更正', KEPT_EXISTING: '保留原档案', IGNORED: '已忽略', CREATED: '已建档' }
const reasons: Record<string, string> = { GROUP_REQUIRED: '请选择管理组', CODE_DUPLICATE: '图内塘号重复', DUPLICATE_CODE: '图内塘号重复', AREA_CONFLICT: '面积与原档案不同', AREA_MISSING: '面积不完整', CODE_MISSING: '塘号不完整', NOT_READABLE: '原图不清晰', PERMISSION_REQUIRED: '需要建档权限', UNIT_CREATE_FORBIDDEN: '缺少该管理组的建档权限', GROUP_UNKNOWN: '所属管理组未确定' }
Object.assign(reasons, { DEFAULT_GROUP_REQUIRED: '所属管理组未确定', CREATE_AUTHORITY_REQUIRED: '需要该管理组的建档权限', STRUCTURE_TYPE_CONFLICT: '该编号已有其他类型的生产单元', UNREADABLE_CODE: '塘号不清晰', CODE_UNREADABLE: '塘号不清晰', DUPLICATE_CODE_IN_IMAGE: '同图中塘号重复', UNREADABLE_AREA: '面积不清晰', AREA_UNREADABLE: '面积不清晰', AREA_UNIT_UNREADABLE: '面积单位不清晰', AREA_REQUIRES_CONFIRMATION: '面积需要核对', IMAGE_LOCATION_UNAVAILABLE: '原图位置未确定', SOURCE_EVIDENCE_MISSING: '缺少原图文字依据', MODEL_REPORTED_UNREADABLE: '原图信息不清晰', AREA_TEXT_REQUIRES_REVIEW: '面积与原图文字不一致', AREA_UNIT_TEXT_MISMATCH: '面积单位与原图不一致' })
reasons.DUPLICATE_IMAGE_LOCATION = '不同塘号的原图位置重复'
reasons.RESULT_FORMAT_REQUIRES_REVIEW = '识别信息不完整，需核对'
reasons.PROVIDER_QUALITY_REQUIRES_REVIEW = '识别质量待核对'
reasons.USER_CONFIRMATION_REQUIRED = '请确认塘号和面积'
reasons.CROP_LOCATION_INVALID = '原图位置需核对'
reasons.CROP_COVERAGE_REQUIRES_REVIEW = '部分分区未完整识别'
reasons.CROP_OWNERSHIP_CONFLICT = '分区边界标签需核对'
reasons.GLOBAL_UNCERTAINTY_REQUIRES_REVIEW = '整张原图存在识别疑点'
reasons.REGION_UNCERTAINTY_REQUIRES_REVIEW = '该分区存在识别疑点'
const issueText = (value: string) => Object.prototype.hasOwnProperty.call(reasons, value) ? reasons[value] : (/[\u3400-\u9fff]/.test(value) ? value : '识别信息待核对')
const validBox = (box: number[] | null): box is number[] => Array.isArray(box) && box.length === 4 && box.every(value => Number.isFinite(value) && value >= 0 && value <= 1) && box[2] > box[0] && box[3] > box[1]
const boxArea = (box: number[]) => (box[2] - box[0]) * (box[3] - box[1])
const pondCode = (item: MapItem) => item.matched_unit?.code || item.normalized_code || item.code_text || '塘号待核对'
const registeredArea = (item: MapItem) => item.matched_unit?.area_value?.trim() && item.matched_unit.area_unit?.trim() ? `${item.matched_unit.area_value} ${item.matched_unit.area_unit}` : ''
const pondArea = (item: MapItem) => registeredArea(item) || (item.area_text ? `原识别 ${item.area_text}` : '面积待核对')
const jobLabel = (job: Job) => job.state === 'SUCCEEDED' && job.apply_state === 'PENDING' ? '正在整理识别结果' : job.status_label || statuses[job.state] || '识别状态待核对'
const waitingJob = (job: Job) => ['QUEUED', 'RUNNING'].includes(job.state) || (job.state === 'SUCCEEDED' && job.apply_state === 'PENDING')
const emptyJob = (job: Job | null | undefined) => !job ? '暂无塘号与面积' : job.state === 'SUCCEEDED' && !waitingJob(job) ? '本次没有识别到塘号和面积。' : job.status_message || (waitingJob(job) ? '正在读取塘号和面积…' : '原图已保存，本次没有可用结果。')
const failureCode = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
const accessFailure = (reason: unknown) => { if (isMediaGrantError(reason)) return false; const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0; return [401, 403].includes(status) || /FORBIDDEN|^AUTH_|HTTP_(?:401|403)/.test(failureCode(reason)) }

export default function FarmPondMaps({ client, company, userId, onOpenUnit, onPendingChange, onSaved }: { client: FarmClient; company: string; userId: string; onOpenUnit?: (unitId: string) => void; onPendingChange?: (pending: boolean) => void; onSaved?: () => void }) {
  const [reload, setReload] = useState(0), [options, setOptions] = useState<Options | null>(null), [maps, setMaps] = useState<PondMap[]>([]), [detail, setDetail] = useState<Detail | null>(null)
  const [boundCompany, setBoundCompany] = useState(''), [station, setStation] = useState(''), [group, setGroup] = useState(''), [title, setTitle] = useState(''), [file, setFile] = useState<FarmUploadedFile | null>(null)
  const [selected, setSelected] = useState(''), [draft, setDraft] = useState<ReviewDraft>({ code: '', area: '', unit: '', group: '', reason: '' }), [resolved, setResolved] = useState(''), [draftCount, setDraftCount] = useState(0)
  const { code, area, unit, group: resolveGroup, reason } = draft
  const [image, writeImage] = useState(''), [imageError, setImageError] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState(''), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [uploadBusy, setUploadBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [cursor, setCursor] = useState<string | null>(null)
  const [accessBlocked, setAccessBlocked] = useState(false), [checkingAccess, setCheckingAccess] = useState(false)
  const ownedImage = useRef('')
  const setImage = (url: string) => { if (ownedImage.current !== url) releaseFarmMediaUrl(ownedImage.current); ownedImage.current = url; writeImage(url) }
  useEffect(() => () => { releaseFarmMediaUrl(ownedImage.current); ownedImage.current = '' }, [company, userId])
  const activeCompany = useRef(company), epoch = useRef(0), detailEpoch = useRef(0), controller = useRef(new AbortController()), detailAbort = useRef<AbortController | null>(null), lock = useRef(false), pending = useRef<Command | null>(null), seenCursors = useRef(new Set<string>())
  const pollProgress = useRef({ jobId: '', count: 0 })
  const pendingContext = useRef<{ mapId: string; itemId: string } | null>(null), activeUser = useRef(userId)
  const drafts = useRef(new Map<string, ReviewDraft>()), pendingCallback = useRef(onPendingChange)
  pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(draftCount > 0 || Boolean(file) || busy || uncertain || uploadBusy) }, [draftCount, file, busy, uncertain, uploadBusy])
  useEffect(() => () => { pendingCallback.current?.(false) }, [])
  activeCompany.current = company
  activeUser.current = userId
  const identity = company + ':' + userId
  const path = (value: string) => client.organizationPath(company, value)
  const clearReads = () => { setMaps([]); setOptions(null); setBoundCompany(''); setDetail(null); setSelected(''); setImage(''); setCursor(null); setResolved(''); setAccessBlocked(true) }
  const active = (ticket: number) => ticket === epoch.current && activeCompany.current === company && activeUser.current === userId && !controller.current.signal.aborted
  useEffect(() => { const clear = () => { detailEpoch.current += 1; detailAbort.current?.abort(); setImage('') }; const events = ['huahai-permissions-changed', 'huahai-admin-session-ended']; for (const event of events) window.addEventListener(event, clear); return () => { for (const event of events) window.removeEventListener(event, clear) } }, [])

  useEffect(() => {
    pollProgress.current = { jobId: '', count: 0 }
    const ticket = ++epoch.current, abort = new AbortController(); controller.current = abort; lock.current = false; pending.current = null; pendingContext.current = null; seenCursors.current.clear(); drafts.current.clear(); setDraftCount(0); setResolved(''); setUploadBusy(false); setAccessBlocked(false); setCheckingAccess(false)
    setBoundCompany(''); setOptions(null); setMaps([]); setDetail(null); setImage(''); setError(''); setNotice(''); setStation(''); setGroup(''); setTitle(''); setFile(null); setBusy(false); setUncertain(false); setConflict(false); setSelected(''); setCursor(null); setLoading(true)
    void Promise.all([client.request<Options>(path('/pond-maps/options'), 'GET', undefined, abort.signal), client.request<FarmPage<PondMap>>(path('/pond-maps'), 'GET', undefined, abort.signal)]).then(([nextOptions, page]) => {
      if (!active(ticket)) return
      if (!Array.isArray(nextOptions.stations) || !Array.isArray(nextOptions.groups) || !nextOptions.capabilities || !Array.isArray(page.items) || typeof page.has_more !== 'boolean' || (page.has_more && !page.next_cursor)) throw new Error('基地图目录未完整读取，请刷新重试。')
      setOptions(nextOptions); setMaps(page.items); setCursor(page.has_more ? page.next_cursor : null); setBoundCompany(identity)
    }).catch(failure => { if (active(ticket)) setError(farmError(failure)) }).finally(() => { if (active(ticket)) setLoading(false) })
    return () => { abort.abort(); detailAbort.current?.abort(); epoch.current++; detailEpoch.current++ }
    // 每次公司切换建立独立读取范围，拒绝旧公司的迟到回包。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [company, userId, client, reload])

  useEffect(() => {
    const current = boundCompany === identity ? detail : null, job = current?.latest_job ?? current?.map.latest_job
    if (!current || !job || !waitingJob(job) || busy || uncertain) return
    if (pollProgress.current.jobId !== job.job_id) pollProgress.current = { jobId: job.job_id, count: 0 }
    if (pollProgress.current.count >= 180) { setError('识别进度尚未完成，已暂停自动刷新。请点击“重新读取结果”。'); return }
    const ticket = epoch.current, selection = detailEpoch.current, abort = new AbortController()
    const valid = () => active(ticket) && selection === detailEpoch.current && !abort.signal.aborted
    const timer = setTimeout(() => {
      if (!valid()) return
      pollProgress.current.count++
      void client.request<Job & { items: MapItem[] }>(path(`/pond-map-jobs/${encodeURIComponent(job.job_id)}`), 'GET', undefined, abort.signal).then(next => {
        if (!valid()) return
        if (next.job_id !== job.job_id || next.map_id !== current.map.map_id || !Array.isArray(next.items)) throw new Error('识别状态未完整读取，请重新读取结果。')
        setDetail(previous => previous?.map.map_id === current.map.map_id ? { ...previous, latest_job: next, items: next.items, map: { ...previous.map, latest_job: next } } : previous)
        setMaps(previous => previous.map(row => row.map_id === current.map.map_id ? { ...row, latest_job: next } : row))
      }).catch(failure => {
        if (!valid()) return
        setError(farmError(failure))
        if (accessFailure(failure)) clearReads()
      })
    }, 4000)
    return () => { clearTimeout(timer); abort.abort() }
    // 只读刷新当前任务，不重签原图，不创建新识别请求；公司或图切换立即停止。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [company, client, boundCompany, detail, busy, uncertain])

  async function readMap(id: string, keepSelection = false) {
    pollProgress.current = { jobId: '', count: 0 }
    detailAbort.current?.abort(); const abort = new AbortController(); detailAbort.current = abort
    const ticket = epoch.current, selection = ++detailEpoch.current; setError(''); setImage(''); setImageError(false)
    if (!keepSelection) { setDetail(null); setSelected(''); setResolved('') }
    try {
      const next = await client.request<Detail>(path(`/pond-maps/${encodeURIComponent(id)}`), 'GET', undefined, abort.signal)
      if (!active(ticket) || selection !== detailEpoch.current) return
      if (next.map?.map_id !== id || !Array.isArray(next.items)) throw new Error('基地图回执不完整，请重新读取。')
      setDetail(next); setConflict(false)
      setMaps(previous => previous.map(row => row.map_id === id ? next.map : row))
      const url = await client.mediaUrl(company, next.map.asset_id, 'VIEW', abort.signal)
      if (active(ticket) && selection === detailEpoch.current) setImage(url)
      else releaseFarmMediaUrl(url)
    } catch (failure) { if (active(ticket) && selection === detailEpoch.current) {
      setError(farmError(failure)); const code = failureCode(failure)
      if (accessFailure(failure)) clearReads()
      else if (code === 'RESOURCE_NOT_FOUND') { setDetail(null); setSelected(''); setImage('') }
    } }
  }
  async function more() {
    if (!cursor || loading || busy) return
    const ticket = epoch.current, captured = cursor; setLoading(true); setError('')
    try {
      if (seenCursors.current.has(captured)) throw new Error('目录分页重复，请刷新重试。')
      const page = await client.request<FarmPage<PondMap>>(path('/pond-maps?cursor=' + encodeURIComponent(captured)), 'GET', undefined, controller.current.signal)
      if (!active(ticket)) return
      if (!Array.isArray(page.items) || (page.has_more && (!page.next_cursor || page.next_cursor === captured || seenCursors.current.has(page.next_cursor)))) throw new Error('目录分页未完成，请刷新重试。')
      seenCursors.current.add(captured); setMaps(previous => [...previous, ...page.items.filter(row => !previous.some(old => old.map_id === row.map_id))]); setCursor(page.has_more ? page.next_cursor : null)
    } catch (failure) { if (active(ticket)) { setError(farmError(failure)); if (accessFailure(failure)) clearReads() } } finally { if (active(ticket)) setLoading(false) }
  }
  async function submit(command: Command) {
    if (lock.current || accessBlocked || checkingAccess) return
    const ticket = epoch.current; lock.current = true; setBusy(true); setError(''); setNotice('')
    pending.current ??= command
    pendingContext.current ??= { mapId: detail?.map.map_id ?? '', itemId: selected }
    const frozen = pending.current, context = pendingContext.current
    try {
      const result = await client.request<PondMap & { map_id: string; job_id?: string; item?: MapItem }>(frozen.path, 'POST', frozen.body, controller.current.signal)
      if (!active(ticket)) return
      const mapId = frozen.kind === 'create' ? result.map_id : context.mapId
      if (!mapId || (frozen.kind === 'create' && result.station_id !== frozen.body.station_id) || (frozen.kind === 'analyze' && (result.map_id !== mapId || !result.job_id)) || (frozen.kind === 'resolve' && result.item?.item_id !== context.itemId)) throw new FarmRequestError('RESPONSE_INVALID', '回执尚未确认，请用原操作重试。')
      pending.current = null; pendingContext.current = null; setUncertain(false); setConflict(false); setNotice(frozen.kind === 'create' ? '基地图已保存。' : frozen.kind === 'analyze' ? '已加入识别队列。' : '核对结果已保存。')
      if (frozen.kind === 'resolve') { drafts.current.delete(mapId + ':' + context.itemId); setDraftCount(drafts.current.size); setSelected(context.itemId); setResolved(context.itemId); if (['CREATE', 'CORRECT_CODE', 'CORRECT_AREA'].some(decision => decision === frozen.body.decision)) onSaved?.() }
      if (frozen.kind === 'create') { setMaps(previous => previous.some(row => row.map_id === mapId) ? previous : [result, ...previous]); setFile(null) }
      await readMap(mapId, frozen.kind === 'resolve')
    } catch (failure) {
      if (!active(ticket)) return
      const code = failureCode(failure)
      setError(code === 'VERSION_CONFLICT' ? '塘号已占用，或资料有更新。填写内容已保留，请重新读取后核对。' : farmError(failure))
      if (accessFailure(failure)) clearReads()
      const status = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code)
      setUncertain(unknown); setConflict(code === 'VERSION_CONFLICT')
      if (!unknown) { pending.current = null; pendingContext.current = null }
    } finally { if (active(ticket)) { lock.current = false; setBusy(false) } }
  }
  async function refreshAccess() {
    if (busy || checkingAccess) return
    const ticket = epoch.current; setCheckingAccess(true); setError('')
    try {
      const bootstrap = await client.request<FarmBootstrap>(path('/bootstrap'))
      if (!active(ticket)) return
      if (bootstrap.organization?.organization_id !== company || bootstrap.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次塘图操作。')
      const nextOptions = await client.request<Options>(path('/pond-maps/options'))
      if (!active(ticket)) return
      if (!Array.isArray(nextOptions.stations) || !Array.isArray(nextOptions.groups) || !nextOptions.capabilities || !Array.isArray(bootstrap.member.permissions)) throw new Error('塘图权限尚未完整读取，请重试。')
      const original = pending.current
      const permission = original?.kind === 'create' ? 'pond_maps.upload' : original?.kind === 'analyze' ? 'pond_maps.analyze' : original?.body.decision === 'CORRECT_CODE' ? 'pond_maps.correct_code' : 'pond_maps.resolve'
      const capability = original?.kind === 'create' ? 'upload' : original?.kind === 'analyze' ? 'analyze' : original?.body.decision === 'CORRECT_CODE' ? 'correct_code' : 'resolve'
      if (original && (!bootstrap.member.permissions.includes(permission) || nextOptions.capabilities[capability] !== true)) throw new Error('原操作权限尚未恢复，原请求已保留。')
      const page = await client.request<FarmPage<PondMap>>(path('/pond-maps'))
      if (!active(ticket)) return
      if (!Array.isArray(page.items) || typeof page.has_more !== 'boolean' || page.has_more && !page.next_cursor) throw new Error('基地图目录未完整读取，请重试。')
      setOptions(nextOptions); setMaps(page.items); setCursor(page.has_more ? page.next_cursor : null); setBoundCompany(identity); setAccessBlocked(false)
      if (pendingContext.current?.mapId) await readMap(pendingContext.current.mapId, true)
    } catch (failure) { if (active(ticket)) setError(farmError(failure)) }
    finally { if (active(ticket)) setCheckingAccess(false) }
  }
  function initialDraft(item: MapItem): ReviewDraft {
    const defaultGroup = options?.groups.find(group => group.group_id === detail?.map.default_group_id && group.station_id === detail?.map.station_id)?.group_id ?? ''
    return { code: item.matched_unit?.code ?? item.normalized_code ?? item.code_text ?? '', area: item.area_value ?? '', unit: item.area_unit ?? '', group: defaultGroup, reason: '' }
  }
  function editItem(item: MapItem) {
    if (busy || uncertain || conflict || !detail) return
    setSelected(item.item_id); setDraft(drafts.current.get(detail.map.map_id + ':' + item.item_id) ?? initialDraft(item)); setConflict(false); setError('')
  }
  function changeDraft(patch: Partial<ReviewDraft>) {
    if (busy || uncertain || conflict || !detail || !selected) return
    const next = { ...draft, ...patch }; drafts.current.set(detail.map.map_id + ':' + selected, next); setDraftCount(drafts.current.size); setDraft(next); setResolved(''); setNotice('')
  }
  function create(event: FormEvent) {
    event.preventDefault(); if (!file || !station || !options?.capabilities.upload || uncertain) return
    void submit({ kind: 'create', path: path('/pond-maps'), body: { client_command_id: crypto.randomUUID(), station_id: station, asset_id: file.asset_id, title: title.trim() || file.name, ...(group ? { default_group_id: group } : {}) } })
  }
  const visible = boundCompany === identity, current = visible ? detail : null, item = current?.items.find(row => row.item_id === selected), caps = visible ? options?.capabilities : undefined
  const job = current?.latest_job ?? current?.map.latest_job, frozen = busy || uncertain || conflict
  // 待核对的在前，其余保持识别时的顺序
  const ordered = current && [...current.items].sort((a, b) => Number(a.state !== 'NEEDS_REVIEW') - Number(b.state !== 'NEEDS_REVIEW'))
  const list = useListView(ordered, {
    id: 'farm.pond-map-items', scope: identity + '|' + (current?.map.map_id ?? ''), natural: '待核对的在前',
    text: row => [pondCode(row), row.code_text, row.normalized_code],
    filters: { state: { all: '全部', label: '核对状态', kind: 'chips', of: row => row.state === 'NEEDS_REVIEW' ? 'TODO' : statuses[row.state] ? 'DONE' : null, options: [{ value: 'TODO', label: '待核对' }, { value: 'DONE', label: '已核对' }] } },
    sorts: { code: { label: '塘号', of: row => row.matched_unit?.code || row.normalized_code || row.code_text } },
  })
  const show = useShowRow(list, ordered ?? [], row => row.item_id)
  /** 打开一项，并把列表翻到它那一页。 */
  const goTo = (row: MapItem) => { if (frozen) return; editItem(row); show(row.item_id) }
  // 先在眼前筛出来的里面找下一项，没有了再看整张图
  const toReview = (row: MapItem) => row.item_id !== selected && row.state === 'NEEDS_REVIEW' && row.allowed_actions.length > 0
  const nextReview = resolved && resolved === selected && item?.state !== 'NEEDS_REVIEW' && !frozen ? list.matched.find(toReview) ?? ordered?.find(toReview) : undefined
  // 有草稿、又不在眼前这一页的那一项
  const awayDraft = current && ordered?.find(row => drafts.current.has(current.map.map_id + ':' + row.item_id) && !list.rows.some(shown => shown.item_id === row.item_id))
  // 大框先画、小框在上，重叠时小的也点得到
  const boxes = (current?.items ?? []).flatMap(row => validBox(row.bbox) ? [{ row, box: row.bbox }] : []).sort((a, b) => boxArea(b.box) - boxArea(a.box))
  function resolve(decision: string) {
    if (!item || !current || !item.allowed_actions.includes(decision) || !reason.trim() || frozen) return
    void submit({ kind: 'resolve', path: path(`/pond-map-items/${encodeURIComponent(item.item_id)}/resolve`), body: { client_command_id: crypto.randomUUID(), expected_version: item.version, decision, reason: reason.trim(), ...(decision === 'CORRECT_CODE' ? { code: code.trim(), expected_unit_version: item.matched_unit?.version } : {}), ...(decision === 'KEEP_EXISTING' && item.matched_unit ? { expected_unit_version: item.matched_unit.version } : {}), ...(['CREATE', 'CORRECT_AREA'].includes(decision) ? { code: code.trim(), area_value: area, area_unit: unit, ...(decision === 'CREATE' ? { group_id: resolveGroup } : { expected_unit_version: item.matched_unit?.version }) } : {}) } })
  }
  const reviewPanel = item && current ? <section className="farm-section pond-map-review" aria-label="核对塘档案"><div><strong className="pond-map-review-title">{pondCode(item)} · {statuses[item.state] ?? '档案状态待核对'}</strong><details className="farm-audit"><summary>原图识别依据</summary>{item.source_text && <p>原识别文字：{item.source_text}</p>}{item.code_text && item.matched_unit?.code && item.code_text !== item.matched_unit.code && <p>原识别编号：{item.code_text} · 当前档案编号：<Identifier value={String(item.matched_unit.code??'—')}/></p>}{item.area_text && (!registeredArea(item) || item.area_text.replace(/\s/g, '') !== registeredArea(item).replace(/\s/g, '')) && <p>原识别面积：{item.area_text}</p>}</details>{item.reason_codes.length > 0 && <p>{item.reason_codes.map(issueText).join(' · ')}</p>}{item.uncertainties.length > 0 && <p>识别疑点：{item.uncertainties.map(issueText).join(' · ')}</p>}{item.matched_unit && <p className="pond-map-original">当前档案：<Identifier value={String(item.matched_unit.code??'—')}/> · {item.matched_unit.area_value ?? '未填'} {item.matched_unit.area_unit ?? ''}</p>}{item.can_open_unit === true && item.matched_unit && onOpenUnit && <Button disabled={busy || uncertain} onClick={() => onOpenUnit(item.matched_unit!.unit_id)}>查看生产详情</Button>}</div>
        {item.allowed_actions.length > 0 ? <form onSubmit={event => event.preventDefault()}><fieldset disabled={frozen}><legend className="farm-visually-hidden">核对内容</legend>{item.allowed_actions.some(value => ['CREATE', 'CORRECT_AREA', 'CORRECT_CODE'].includes(value)) && <label>塘号<input aria-label="核对塘号" readOnly={!item.allowed_actions.some(value => ['CREATE', 'CORRECT_CODE'].includes(value))} value={code} maxLength={64} onChange={event => changeDraft({ code: event.target.value })} /></label>}{item.allowed_actions.some(value => ['CREATE', 'CORRECT_AREA'].includes(value)) && <><label>面积<input aria-label="核对面积" inputMode="decimal" value={area} onChange={event => changeDraft({ area: event.target.value })} /></label><label>面积单位<select aria-label="面积单位" value={unit} onChange={event => changeDraft({ unit: event.target.value })}><option value="">请选择</option>{['亩', '平方米', '公顷'].map(value => <option key={value}>{value}</option>)}</select></label></>}{item.allowed_actions.includes('CREATE') && <label>所属管理组<select aria-label="核对所属管理组" value={resolveGroup} onChange={event => changeDraft({ group: event.target.value })}><option value="">请选择</option>{options?.groups.filter(value => value.station_id === current.map.station_id).map(value => <option value={value.group_id} key={value.group_id}>{value.name}</option>)}</select></label>}<label>核对原因<textarea aria-label="核对原因" required maxLength={2000} value={reason} onChange={event => changeDraft({ reason: event.target.value })} /></label></fieldset><div className="farm-actions">{item.allowed_actions.includes('CREATE') && <Button variant="primary" disabled={frozen || !reason.trim() || !resolveGroup || !code.trim() || !area || !unit} onClick={() => resolve('CREATE')}>确认新建塘档案</Button>}{item.allowed_actions.includes('CORRECT_CODE') && <Button variant="primary" disabled={frozen || !reason.trim() || !code.trim() || code.trim() === item.matched_unit?.code} onClick={() => resolve('CORRECT_CODE')}>确认更正塘号</Button>}{item.allowed_actions.includes('CORRECT_AREA') && <Button variant="primary" disabled={frozen || !reason.trim() || !area || !unit} onClick={() => resolve('CORRECT_AREA')}>确认更正面积</Button>}{item.allowed_actions.includes('KEEP_EXISTING') && <Button disabled={frozen || !reason.trim()} onClick={() => resolve('KEEP_EXISTING')}>保留原档案</Button>}{item.allowed_actions.includes('IGNORE') && <Button disabled={frozen || !reason.trim()} onClick={() => resolve('IGNORE')}>忽略此项</Button>}</div></form> : <p>当前仅可查看</p>}
        {nextReview && <Button variant="primary" onClick={() => goTo(nextReview)}>下一项待核对</Button>}
      </section> : null
  return <section className="pond-maps" aria-label="基地分布图">
    {draftCount > 0 && <div className="farm-actions"><span>未保存核对 {draftCount} 项</span>{awayDraft && <Button disabled={frozen} onClick={() => goTo(awayDraft)}>回到 {pondCode(awayDraft)}</Button>}<Button disabled={busy || uncertain || uploadBusy} onClick={() => { drafts.current.clear(); setDraftCount(0); setConflict(false); pending.current = null; setResolved(''); if (item) setDraft(initialDraft(item)); setError(''); setNotice('未保存的核对内容已放弃。') }}>放弃未保存核对</Button></div>}
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status" className="farm-notice">{notice}</p>}{loading && <p role="status">正在读取基地图…</p>}{!visible && !loading && error && !accessBlocked && <Button disabled={busy || uncertain} onClick={() => setReload(value => value + 1)}>重新读取基地图目录</Button>}
    {accessBlocked && <div className="pond-map-notice"><span>{pending.current ? '塘图权限已变化，原操作已保留。' : '当前无法读取塘图，未保存内容已保留。'}</span><Button disabled={busy || checkingAccess} onClick={() => { void refreshAccess() }}>{checkingAccess ? '正在读取权限…' : '重新读取塘图权限'}</Button></div>}
    {uncertain && <div className="pond-map-notice"><span>操作结果尚未确认</span><Button disabled={busy || accessBlocked || checkingAccess} onClick={() => { if (pending.current) void submit(pending.current) }}>用原操作重试</Button></div>}
    {visible && options && <><div className="pond-map-layout"><aside className="farm-section pond-map-library" aria-label="基地图目录">{!maps.length && <p>还没有基地图</p>}{maps.map(map => <button key={map.map_id} className={`pond-map-link ${current?.map.map_id === map.map_id ? 'active' : ''}`} disabled={frozen} onClick={() => { if (!frozen) void readMap(map.map_id) }}><strong>{map.title || '基地图'}</strong><span>{options.stations.find(base => base.station_id === map.station_id)?.name ?? '所属基地'} · {map.latest_job ? jobLabel(map.latest_job) : '尚未识别'}</span></button>)}{cursor && <Button disabled={loading || busy} onClick={() => { void more() }}>更多基地图</Button>}</aside>
      <div className="pond-map-main">{current ? <><section className="farm-section"><div className="pond-map-title"><div><strong className="pond-map-current-title">{current.map.title}</strong><span>{options.stations.find(base => base.station_id === current.map.station_id)?.name}</span></div><div className="farm-actions"><Button disabled={busy || uncertain} onClick={() => { void readMap(current.map.map_id, true) }}>重新读取结果</Button>{image && !imageError && <a className="secondary" href={image} target="_blank" rel="noreferrer">放大原图</a>}{caps?.analyze && (!job || job.state === 'FAILED_BEFORE_ATTEMPT') && <Button variant="primary" disabled={frozen || !caps.provider_configured} onClick={() => { void submit({ kind: 'analyze', path: path(`/pond-maps/${current.map.map_id}/analysis-jobs`), body: { client_command_id: crypto.randomUUID(), expected_version: current.map.version } }) }}>识别塘号与面积</Button>}</div></div>
        {!caps?.provider_configured && <p className="pond-map-notice">识别服务尚未配置，原图可以正常保存和查看。</p>}{job && <p role="status" className="pond-map-job">{jobLabel(job)}</p>}
        <div className="pond-map-summary"><span><b>{new Set(current.items.flatMap(row => row.matched_unit ? [row.matched_unit.unit_id] : [])).size}</b> 已关联塘</span><span><b>{current.items.filter(row => row.state === 'NEEDS_REVIEW').length}</b> 待核对</span></div>
        {image && !imageError ? <div className="pond-map-image"><img src={image} alt={`${current.map.title}原图`} onError={() => setImageError(true)} /><svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">{boxes.map(({ row, box }) => <rect key={row.item_id} className={row.item_id === selected ? 'is-selected' : undefined} x={box[0] * 100} y={box[1] * 100} width={(box[2] - box[0]) * 100} height={(box[3] - box[1]) * 100} onClick={() => goTo(row)}><title>{pondCode(row)}</title></rect>)}</svg></div> : <p>{imageError ? '原图加载失败，请重新读取。' : '原图尚未读取'}</p>}
      </section><div className="pond-map-workflow"><section className="farm-section pond-map-candidates" aria-label="塘号与面积"><ListFrame list={list} label="塘" unit="项" search="塘号" sortable empty={<p className="pond-map-none">{emptyJob(job)}</p>}><div className="pond-map-rows">{list.rows.map(row => <button key={row.item_id} className={`pond-map-row ${selected === row.item_id ? 'active' : ''}`} disabled={frozen} aria-pressed={selected === row.item_id} onClick={() => editItem(row)}><strong>{pondCode(row)}</strong><span>{pondArea(row)}</span><em className={row.state === 'NEEDS_REVIEW' ? 'review' : ''}>{statuses[row.state] ?? '档案状态待核对'}</em></button>)}</div></ListFrame></section>{reviewPanel}</div></> : <section className="farm-section pond-map-empty">选择一张基地图</section>}</div></div>
      {caps?.upload && <section className="farm-section pond-map-upload" aria-label="添加基地图"><form onSubmit={create}><fieldset disabled={busy || uncertain || uploadBusy}><legend className="farm-visually-hidden">图片所属基地</legend><label>基地<select aria-label="基地图所属基地" value={station} onChange={event => { setStation(event.target.value); setGroup('') }}><option value="">请选择基地</option>{options.stations.map(value => <option key={value.station_id} value={value.station_id}>{value.name}</option>)}</select></label><label>图名<input aria-label="基地图名称" value={title} maxLength={200} onChange={event => setTitle(event.target.value)} /></label><label>本图所属管理组<select aria-label="本图所属管理组" value={group} onChange={event => setGroup(event.target.value)}><option value="">暂不指定，识别后核对</option>{options.groups.filter(value => value.station_id === station).map(value => <option key={value.group_id} value={value.group_id}>{value.name}</option>)}</select></label></fieldset><FarmFiles key={company + '-pond-map-upload'} client={client} company={company} purpose="POND_MAP" disabled={busy || uncertain || Boolean(file)} onBusyChange={setUploadBusy} onUploaded={setFile} />{file && <p>已选择：{file.name} <Button variant="text" size="sm" disabled={frozen || uploadBusy} onClick={() => setFile(null)}>换图</Button></p>}<Button variant="primary" type="submit" disabled={busy || uncertain || uploadBusy || !file || !station}>保存基地图</Button></form></section>}
    </>}
  </section>
}
