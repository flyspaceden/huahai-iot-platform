import {abbreviateIdentifier} from './identifierText'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { farmError, FarmRequestError, type FarmClient } from './api/farm'
import type { FarmPage } from './farmTypes'
import { QualityReadStatus, useQualityRead } from './qualityReportRead'
import { qualityStatusLabels, type QualityGeneration, type QualityJob, type QualityOptions, type QualityReport, type QualityPreview, type QualityPendingCommand, type QualityUnit } from './qualityReportTypes'
import { AssetDialog } from './AssetWorkspace'
import { archiveRejectedQualityCommand, assertQualityCommandAccess, knownContinuationRejection, continueQualityCommand, type RejectedQualityCommand, type QualityRestoredDraft } from './qualityCommandRecovery'
import { ComparisonWindowLabel, validComparisonWindow } from './QualityReportComparison'
import { timeZoneLabel } from './timeZoneLabel'

const validList = (data: FarmPage<QualityReport>) => Boolean(data && Array.isArray(data.items) && typeof data.has_more === 'boolean' && (!data.has_more || typeof data.next_cursor === 'string' && data.next_cursor) && data.items.every(row => row && typeof row.report_id === 'string' && typeof row.title === 'string' && ['POND_PERIOD', 'BATCH'].includes(row.report_type) && Array.isArray(row.unit_ids) && (row.awaiting_batch_completion === undefined || typeof row.awaiting_batch_completion === 'boolean') && (row.latest_version === null || Number.isSafeInteger(row.latest_version))))
const validJob = (data: QualityJob) => Boolean(data && typeof data.job_id === 'string' && typeof data.report_id === 'string' && Object.hasOwn(qualityStatusLabels, data.status))
const validPreview = (data: QualityPreview) => Boolean(data && typeof data.available === 'boolean' && data.counts && (['production_records', 'photos', 'lab_documents', 'valid_samples'] as const).every(key => data.counts[key] === null || Number.isSafeInteger(data.counts[key]) && Number(data.counts[key]) >= 0) && Array.isArray(data.issues) && data.issues.every(issue => typeof issue.message === 'string') && (data.comparison === undefined || validComparisonWindow(data.comparison)) && (data.current_period === undefined || validComparisonWindow(data.current_period)))
const uncertainError = (reason: unknown) => {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
  return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|RETRYABLE|RESPONSE_INVALID/.test(code)
}

export default function QualityReportCenter({ client, company, userId, options, onOpen, onPendingChange, onCommandChange, onDefer, generationBlocked = false, restoredDraft, active = true }: { client: FarmClient; company: string; userId?: string; options: QualityOptions; onOpen: (reportId: string) => void; onPendingChange: (value: boolean) => void; onCommandChange?: (command: QualityPendingCommand | null) => void; onDefer?: () => void; generationBlocked?: boolean; active?: boolean; restoredDraft?: QualityRestoredDraft | null }) {
  const generateFormId = useId()
  const [pageVisible, setPageVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => { const update = () => setPageVisible(document.visibilityState !== 'hidden'); document.addEventListener('visibilitychange', update); return () => document.removeEventListener('visibilitychange', update) }, [])
  const completedJob = useRef('')
  const waitingList = useRef<{ path: string | null; pending: boolean; awaiting: boolean }>({ path: null, pending: false, awaiting: false })
  const [cursor, setCursor] = useState(''), [previous, setPrevious] = useState<string[]>([])
  const restored = restoredDraft?.command.kind === 'REPORT' ? restoredDraft.command.body : null
  const [compose, setCompose] = useState(Boolean(restored)), [filterUnit, setFilterUnit] = useState(''), [filterFrom, setFilterFrom] = useState(''), [filterTo, setFilterTo] = useState('')
  const [kind, setKind] = useState<'POND_PERIOD' | 'BATCH'>('POND_PERIOD'), [batchId, setBatchId] = useState('')
  const [unitId, setUnitId] = useState(String(restored?.unit_id || '')), [from, setFrom] = useState(String(restored?.date_from || '')), [to, setTo] = useState(String(restored?.date_to || ''))
  const restoredComparison = restored?.comparison && typeof restored.comparison === 'object' ? restored.comparison as { mode?: string; date_from?: string; date_to?: string } : null
  const [compare, setCompare] = useState(Boolean(restoredComparison)), [compareMode, setCompareMode] = useState(restoredComparison?.mode === 'CUSTOM' ? 'CUSTOM' : 'PREVIOUS_EQUAL_DAYS'), [referenceFrom, setReferenceFrom] = useState(restoredComparison?.date_from || ''), [referenceTo, setReferenceTo] = useState(restoredComparison?.date_to || '')
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [created, setCreated] = useState<QualityGeneration | null>(null)
  const taskReceipt = useRef<HTMLDivElement>(null)
  const body = useRef<Record<string, unknown> | null>(null), lock = useRef(false), alive = useRef(true)
  const rejectedInput = useRef<RejectedQualityCommand | null>(null), conflictCommand = useRef<QualityPendingCommand | null>(null)
  const [conflict, setConflict] = useState(false), [checkingSettings, setCheckingSettings] = useState(false), [latestUnit, setLatestUnit] = useState<QualityUnit | null>(null), [acceptedUnit, setAcceptedUnit] = useState<QualityUnit | null>(null)
  const owner = useRef({ company, userId }), currentOwner = useRef({ company, userId, allowed: options.permissions.can_generate }); currentOwner.current = { company, userId, allowed: options.permissions.can_generate }
  const path = client.organizationPath(company, '/quality-reports')
  const query = new URLSearchParams({ limit: '50', report_type: kind }); if (kind === 'BATCH' && batchId) query.set('batch_id', batchId); if (cursor) query.set('cursor', cursor); if (kind === 'POND_PERIOD' && filterUnit) query.set('unit_id', filterUnit); if (kind === 'POND_PERIOD' && filterFrom) query.set('date_from', filterFrom); if (kind === 'POND_PERIOD' && filterTo) query.set('date_to', filterTo)
  const list = useQualityRead<FarmPage<QualityReport>>(client, active && pageVisible && options.permissions.can_read ? path + '?' + query : null, validList)
  const previewQuery = new URLSearchParams({ report_type: 'POND_PERIOD', unit_id: unitId, date_from: from, date_to: to })
  if (compare) { previewQuery.set('comparison_mode', compareMode); if (compareMode === 'CUSTOM') { previewQuery.set('reference_date_from', referenceFrom); previewQuery.set('reference_date_to', referenceTo) } }
  const comparisonReady = !compare || compareMode === 'PREVIOUS_EQUAL_DAYS' || Boolean(referenceFrom && referenceTo && referenceFrom <= referenceTo)
  const preview = useQualityRead<QualityPreview>(client, compose && comparisonReady && unitId && from && to && from <= to ? client.organizationPath(company, '/quality-report-preview?' + previewQuery) : null, validPreview)
  const validateJob = useCallback((value: QualityJob) => validJob(value) && value.job_id === created?.job_id && value.report_id === created?.report_id, [created?.job_id, created?.report_id])
  const job = useQualityRead<QualityJob>(client, active && pageVisible && created && (options.permissions.can_read || options.permissions.can_generate) ? client.organizationPath(company, '/quality-report-jobs/' + encodeURIComponent(created.job_id)) : null, validateJob)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => { if (created && active) taskReceipt.current?.focus() }, [created, active])
  useEffect(() => { onPendingChange(busy || uncertain); return () => onPendingChange(false) }, [busy, uncertain, onPendingChange])
  useEffect(() => {
    if (!active || !pageVisible || job.loading || job.denied || !created || !['PENDING', 'RUNNING'].includes(job.data?.status || created.status)) return
    const timer = window.setTimeout(job.reload, 3000)
    return () => window.clearTimeout(timer)
  }, [active, pageVisible, created?.job_id, created?.status, job.data?.status, job.loading, job.denied, job.reload])
  useEffect(() => {
    if (job.denied) { const key = created?.job_id + ':DENIED'; if (completedJob.current !== key) { completedJob.current = key; list.reload() } return }
    if (!job.data) return
    if (['PENDING', 'RUNNING'].includes(job.data.status)) { completedJob.current = ''; return }
    const key = job.data.job_id + ':' + job.data.status
    if (completedJob.current !== key) { completedJob.current = key; list.reload() }
  }, [job.data?.job_id, job.data?.status, job.denied, created?.job_id, list.reload])
  useEffect(() => {
    if (waitingList.current.path !== list.path) waitingList.current = { path: list.path, pending: false, awaiting: false }
    if (list.data) {
      const localRunning = created && !job.denied && ['PENDING', 'RUNNING'].includes(job.data?.status || created.status)
      waitingList.current.pending = list.data.items.some(row => !row.awaiting_batch_completion && ['PENDING', 'RUNNING'].includes(row.update_state || '') && (!localRunning || row.report_id !== created.report_id || Boolean(row.current_job_id && row.current_job_id !== created.job_id)))
    }
    if (list.data) waitingList.current.awaiting = list.data.items.some(row => row.report_type === 'BATCH' && row.awaiting_batch_completion)
    if (list.denied || !options.permissions.can_read) { waitingList.current.pending = false; waitingList.current.awaiting = false }
    if (!active || !pageVisible || !list.path || list.loading || list.denied || !(waitingList.current.pending || waitingList.current.awaiting)) return
    let current = true
    const timer = window.setTimeout(() => { if (current && document.visibilityState !== 'hidden') list.reload() }, waitingList.current.pending ? 3000 : 30000)
    return () => { current = false; window.clearTimeout(timer) }
  }, [active, pageVisible, options.permissions.can_read, list.path, list.data, list.loading, list.denied, list.reload, created?.job_id, created?.report_id, created?.status, job.data?.status, job.denied])
  const selectedFromOptions = options.unit_options.find(unit => unit.unit_id === unitId)
  const selectedUnit = acceptedUnit?.unit_id === unitId && selectedFromOptions?.can_generate ? { ...selectedFromOptions, business_timezone: acceptedUnit.business_timezone, timezone_version: acceptedUnit.timezone_version } : selectedFromOptions
  const canGenerate = options.permissions.can_generate && !generationBlocked
  const canView = options.permissions.can_read
  const writableUnits = options.unit_options.filter(unit => unit.can_generate === true)
  function change(set: (value: string) => void, value: string) { if (!busy && !uncertain && !conflict && !checkingSettings) { set(value); body.current = null; if (set === setUnitId) setAcceptedUnit(null); setError('') } }
  useEffect(() => { if (!canGenerate) { setLatestUnit(null); setAcceptedUnit(null) } }, [canGenerate])
  async function readSettings() {
    const original = conflictCommand.current; if (!original || lock.current || !canGenerate) return
    lock.current = true; setCheckingSettings(true); setError(''); const epoch = client.contextVersion?.()
    try {
      const access = await assertQualityCommandAccess(client, company, original, { userId: owner.current.userId || '', active: () => alive.current && client.contextVersion?.() === epoch && currentOwner.current.company === owner.current.company && currentOwner.current.userId === owner.current.userId && currentOwner.current.allowed })
      const unit = access.options.unit_options.find(row => row.unit_id === original.body.unit_id)
      if (!unit || !Number.isSafeInteger(unit.timezone_version) || !unit.business_timezone) throw new Error('当前基地时区设置未完整读取，请保留原稿。')
      setLatestUnit(structuredClone(unit))
    } catch (reason) { if (alive.current) setError(farmError(reason)) } finally { lock.current = false; if (alive.current) setCheckingSettings(false) }
  }
  async function generate(continueOriginal = false) {
    if (currentOwner.current.company !== owner.current.company || currentOwner.current.userId !== owner.current.userId) { setError('请在原账号和原公司处理原操作。'); return }
    if (rejectedInput.current) {
      try { const failure = rejectedInput.current; archiveRejectedQualityCommand(owner.current.company, owner.current.userId, failure); rejectedInput.current = null; body.current = null; onCommandChange?.(null); setUncertain(false); if (failure.reason_code === 'VERSION_CONFLICT') { conflictCommand.current = failure.command; setConflict(true); setLatestUnit(null) } setError('原操作已明确拒绝，失败输入已保留；请核对后另行保存。') }
      catch { setError('本机失败输入尚未保存，请恢复本机空间后保存记录；不会重发原操作。') }
      return
    }
    if (uncertain && !body.current) return
    if (lock.current || conflict || checkingSettings || !canGenerate || kind !== 'POND_PERIOD' || continueOriginal && (!uncertain || !body.current)) return
    if (!body.current) {
      if (!selectedUnit?.can_generate || !/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) { setError('请选择塘和起止日期。'); return }
      if (from > to) { setError('结束日期不能早于开始日期。'); return }
      if (!comparisonReady) { setError('请选择对比期起止日期，结束不能早于开始。'); return }
      owner.current = { company, userId }
      body.current = { client_command_id: crypto.randomUUID(), report_type: 'POND_PERIOD', unit_id: selectedUnit.unit_id, date_from: from, date_to: to, ...(selectedUnit.timezone_version !== null ? { expected_timezone_version: selectedUnit.timezone_version } : {}), ...(compare ? { comparison: compareMode === 'CUSTOM' ? { mode: 'CUSTOM', date_from: referenceFrom, date_to: referenceTo } : { mode: 'PREVIOUS_EQUAL_DAYS' } } : {}) }
    }
    try { onCommandChange?.({ kind: 'REPORT', path, body: structuredClone(body.current!) }) }
    catch (reason) { setError(farmError(reason)); return }
    lock.current = true; setBusy(true); setError('')
    let resumedWrite = false
    try {
      const result = continueOriginal ? await continueQualityCommand<QualityGeneration>(client, company, { kind: 'REPORT', path, body: body.current! }, { userId: owner.current.userId || '', active: () => alive.current && currentOwner.current.company === owner.current.company && currentOwner.current.userId === owner.current.userId && currentOwner.current.allowed, onWrite: () => { resumedWrite = true } }) : uncertain ? await client.request<QualityGeneration>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(body.current!.client_command_id))), 'GET') : await client.request<QualityGeneration>(path, 'POST', body.current)
      if (!alive.current) return
      if (!result || typeof result.report_id !== 'string' || !result.report_id || typeof result.job_id !== 'string' || !result.job_id || !Object.hasOwn(qualityStatusLabels, result.status)) throw new FarmRequestError('RESPONSE_INVALID', '生成结果尚未确认，请核对原操作回执。')
      onCommandChange?.(null); body.current = null; setUncertain(false); setCreated(result); setCompose(false); list.reload()
    } catch (reason) {
      if (!alive.current) return
      setError(farmError(reason)); let rejected = resumedWrite && knownContinuationRejection(reason)
      if (rejected) { rejectedInput.current = { command: { kind: 'REPORT', path, body: structuredClone(body.current!) }, status: (reason as FarmRequestError).status, reason_code: (reason as FarmRequestError).reasonCode }; try { archiveRejectedQualityCommand(owner.current.company, owner.current.userId, rejectedInput.current); rejectedInput.current = null } catch { rejected = false; setError('本机失败输入尚未保存，请恢复本机空间后保存记录；不会重发原操作。') } }
      if (rejected && knownContinuationRejection(reason) && reason.reasonCode === 'VERSION_CONFLICT') { conflictCommand.current = { kind: 'REPORT', path, body: structuredClone(body.current!) }; setConflict(true); setLatestUnit(null) }
      const unknown = uncertain && !rejected || uncertainError(reason); setUncertain(unknown)
      if (!unknown) {
        try { onCommandChange?.(null); body.current = null }
        catch (failure) { setError(farmError(failure)); setUncertain(true) }
      }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <section className="quality-workspace" aria-label="报告中心"><header><h1>报告中心</h1><div className="quality-actions">{options.permissions.can_read && <button type="button" className="secondary" onClick={list.reload}>刷新报告</button>}{canGenerate && kind === 'POND_PERIOD' && <button type="button" className="primary" disabled={!writableUnits.length || busy || uncertain} onClick={() => { if (!unitId && writableUnits.some(unit => unit.unit_id === filterUnit)) setUnitId(filterUnit); if (!from) setFrom(filterFrom); if (!to) setTo(filterTo); setCompose(true) }}>生成报告</button>}</div></header>
    {canView && <div className="quality-tabs" role="group" aria-label="报告类别">{([['POND_PERIOD', '塘口时段'], ['BATCH', '批次报告']] as const).map(([key, label]) => <button type="button" className={kind === key ? 'primary' : 'secondary'} aria-pressed={kind === key} disabled={busy || uncertain} key={key} onClick={() => { setKind(key); setCursor(''); setPrevious([]) }}>{label}</button>)}</div>}
    {kind === 'BATCH' && <div className="quality-toolbar"><label>批次<select aria-label="报告批次" value={batchId} onChange={event => { setBatchId(event.target.value); setCursor(''); setPrevious([]) }}><option value="">全部授权批次</option>{options.batch_options.map(batch => <option key={batch.batch_id} value={batch.batch_id}>{abbreviateIdentifier(String(batch.batch_code??'—'))}{batch.species_name ? ' / ' + batch.species_name : ''}</option>)}</select></label></div>}
    {canView && kind === 'POND_PERIOD' && <div className="quality-toolbar" aria-label="报告筛选"><label>查看塘口<select aria-label="报告塘口" value={filterUnit} onChange={event => { setFilterUnit(event.target.value); setCursor(''); setPrevious([]) }}><option value="">全部塘</option>{options.unit_options.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.base_name} / {unit.name}</option>)}</select></label><label>开始日期<input aria-label="筛选开始日期" type="date" value={filterFrom} onChange={event => { setFilterFrom(event.target.value); setCursor(''); setPrevious([]) }} /></label><label>结束日期<input aria-label="筛选结束日期" type="date" value={filterTo} onChange={event => { setFilterTo(event.target.value); setCursor(''); setPrevious([]) }} /></label></div>}
    {compose && <AssetDialog title="生成报告" closeDisabled={busy || uncertain} onClose={() => { if (!busy && !uncertain) setCompose(false) }}><div className="quality-workspace">
    {canGenerate && <form id={generateFormId} className="quality-form quality-generation-fields" aria-label="生成塘口报告" onSubmit={event => { event.preventDefault(); void generate() }}><label>塘口<select aria-label="生成报告塘口" disabled={busy || uncertain || conflict || checkingSettings} value={unitId} onChange={event => change(setUnitId, event.target.value)}><option value="">请选择可生成报告的塘</option>{writableUnits.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.base_name} / {unit.name || (unit.code ? unit.code + '号塘' : '塘')}</option>)}</select></label><label>开始日期<input aria-label="报告开始日期" type="date" disabled={busy || uncertain || conflict || checkingSettings} value={from} onChange={event => change(setFrom, event.target.value)} /></label><label>结束日期<input aria-label="报告结束日期" type="date" disabled={busy || uncertain || conflict || checkingSettings} value={to} onChange={event => change(setTo, event.target.value)} /></label></form>}
    {canGenerate && <div className="quality-comparison-input"><label><input type="checkbox" aria-label="加入时段对比" checked={compare} disabled={busy || uncertain || conflict || checkingSettings} onChange={event => { if (!busy && !uncertain && !conflict && !checkingSettings) { setCompare(event.target.checked); body.current = null; setError('') } }} />加入时段对比</label>{compare && <div className="quality-toolbar"><label>对比期<select aria-label="对比期选择" value={compareMode} disabled={busy || uncertain || conflict || checkingSettings} onChange={event => change(setCompareMode, event.target.value)}><option value="PREVIOUS_EQUAL_DAYS">上一等长时段</option><option value="CUSTOM">自选时段</option></select></label>{compareMode === 'CUSTOM' && <><label>对比开始日期<input type="date" aria-label="对比开始日期" value={referenceFrom} disabled={busy || uncertain || conflict || checkingSettings} onChange={event => change(setReferenceFrom, event.target.value)} /></label><label>对比结束日期<input type="date" aria-label="对比结束日期" value={referenceTo} disabled={busy || uncertain || conflict || checkingSettings} onChange={event => change(setReferenceTo, event.target.value)} /></label></>}</div>}{compare && preview.data?.current_period && <p className="quality-note">本期：<ComparisonWindowLabel value={preview.data.current_period} /></p>}{compare && preview.data?.comparison && <p className="quality-note">对比期：<ComparisonWindowLabel value={preview.data.comparison} /></p>}</div>}
    {kind === 'POND_PERIOD' && selectedUnit && !selectedUnit.business_timezone && <p className="quality-note">请先完善基地时区</p>}
    {preview.path && <div aria-label="生成前资料核对"><QualityReadStatus {...preview} />{preview.data && <><dl className="quality-facts">{([['production_records', '生产记录'], ['photos', '区间照片'], ['lab_documents', '检测资料'], ['valid_samples', '有效采样']] as const).map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{preview.data!.counts[key] === null ? '暂不能核对' : preview.data!.counts[key]}</dd></div>)}</dl>{preview.data.issues.map((issue, index) => <p className="quality-warning" key={issue.code + index}>{issue.message}</p>)}</>}{preview.error && <p className="quality-note">暂不能核对资料，仍可生成并在报告中查看缺项。</p>}</div>}
    {conflict && <div className="quality-warning"><p>基地时区设置已有新版本，原日期已保留。</p><button type="button" className="secondary" disabled={checkingSettings || !canGenerate} onClick={() => { void readSettings() }}>读取当前基地设置</button>{latestUnit && <><p>{latestUnit.base_name} · {timeZoneLabel(latestUnit.business_timezone)} · 设置第 {latestUnit.timezone_version} 版</p><button type="button" className="secondary" disabled={checkingSettings || !canGenerate} onClick={() => { setAcceptedUnit(latestUnit); setLatestUnit(null); setConflict(false); setError('') }}>已核对当前设置，保留日期</button></>}</div>}{uncertain && !rejectedInput.current && <button type="button" className="secondary" disabled={busy || !canGenerate} onClick={() => { void generate(true) }}>继续本次保存</button>}{error && <p role="alert" className="form-error">{error}</p>}{uncertain && !busy && onDefer && <button type="button" className="secondary" onClick={onDefer}>稍后处理</button>}{uncertain && <p role="status" className="quality-warning">生成结果未确认，所选塘和日期已保留。可核对回执，或继续本次保存；编号和内容保持不变。</p>}
    <div className="quality-form-footer">{canGenerate && <button className="primary" type="submit" form={generateFormId} disabled={busy || conflict || checkingSettings}>{busy ? '正在提交…' : uncertain ? rejectedInput.current ? '保存失败记录' : '核对原操作结果' : '开始生成'}</button>}</div>
    </div></AssetDialog>}
    {created && <div ref={taskReceipt} tabIndex={-1} className="quality-document" aria-label="本次报告任务"><div className="quality-list-row"><div><strong>{job.error ? '暂不能核对生成状态' : qualityStatusLabels[job.data?.status ?? created.status]}</strong>{job.data?.error && <p role="alert">{job.data.error}</p>}</div><button className="secondary" type="button" onClick={() => { job.reload(); list.reload() }}>更新进度</button>{options.permissions.can_read && <button className="primary" type="button" onClick={() => onOpen(created.report_id)}>{(job.data?.status ?? created.status) === 'SUCCEEDED' ? '查看报告' : '查看任务详情'}</button>}</div><QualityReadStatus {...job} /></div>}
    {options.permissions.can_read ? <><QualityReadStatus {...list} />{list.data && <>{list.data.items.length ? <ul className="quality-list">{list.data.items.map(report => <li key={report.report_id}><div className="quality-list-row"><div><strong>{report.title}</strong><p>{report.date_from} 至 {report.date_to} · {timeZoneLabel(report.time_zone)}</p><div className="quality-meta"><span>{report.report_type === 'BATCH' ? '批次报告' : '塘口时段报告'}</span>{report.comparison && <span>对比期：{report.comparison.date_from} 至 {report.comparison.date_to}</span>}<span>{report.latest_version === null ? report.awaiting_batch_completion ? '等待再次结批' : report.update_state === 'FAILED' ? '生成失败' : report.update_state === 'RUNNING' ? '正在生成' : '排队生成' : '第 ' + report.latest_version + ' 版'}</span>{report.awaiting_batch_completion && report.latest_version !== null && <span className="quality-state quality-state--warning">仍在养殖，完整批次报告待再次结批</span>}{report.awaiting_batch_completion && report.latest_version !== null && report.pending_update && <span className="quality-state quality-state--warning">{report.update_state === 'FAILED' ? '原统计期更正暂未完成，旧版仍可查看' : '原统计期有资料待更新，旧版仍可查看'}{report.update_error && <span>：{report.update_error}</span>}</span>}{!report.awaiting_batch_completion && report.latest_version !== null && (report.pending_update || report.update_state === 'FAILED') && <span className="quality-state quality-state--warning">{report.update_state === 'FAILED' ? '有新资料，更新失败' : '有新资料待更新'}</span>}{!report.awaiting_batch_completion && report.update_state === 'FAILED' && report.update_error && <span>{report.update_error}</span>}</div></div><button className="secondary" type="button" onClick={() => onOpen(report.report_id)}>阅读报告</button></div></li>)}</ul> : <p className="quality-empty">还没有报告。选择塘和日期生成；批次结束后，批次报告会自动出现在这里。</p>}<div className="quality-pagination">{previous.length > 0 && <button className="secondary" type="button" onClick={() => { setCursor(previous.at(-1) ?? ''); setPrevious(items => items.slice(0, -1)) }}>上一页</button>}{list.data.has_more && <button className="secondary" type="button" onClick={() => { setPrevious(items => [...items, cursor]); setCursor(list.data!.next_cursor!) }}>下一页</button>}</div></>}</> : <p role="status" className="quality-empty">当前没有报告查看权限，已提交任务会在后台继续生成。</p>}
  </section>
}
