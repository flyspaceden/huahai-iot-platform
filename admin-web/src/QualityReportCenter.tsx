import { useCallback, useEffect, useRef, useState } from 'react'
import { farmError, FarmRequestError, type FarmClient } from './api/farm'
import type { FarmPage } from './farmTypes'
import { QualityReadStatus, useQualityRead } from './qualityReportRead'
import { qualityStatusLabels, type QualityGeneration, type QualityJob, type QualityOptions, type QualityReport, type QualityPreview, type QualityPendingCommand } from './qualityReportTypes'
import { AssetDialog } from './AssetWorkspace'
import { timeZoneLabel } from './timeZoneLabel'

const validList = (data: FarmPage<QualityReport>) => Boolean(data && Array.isArray(data.items) && typeof data.has_more === 'boolean' && (!data.has_more || typeof data.next_cursor === 'string' && data.next_cursor) && data.items.every(row => row && typeof row.report_id === 'string' && typeof row.title === 'string' && ['POND_PERIOD', 'BATCH'].includes(row.report_type) && Array.isArray(row.unit_ids) && (row.latest_version === null || Number.isSafeInteger(row.latest_version))))
const validJob = (data: QualityJob) => Boolean(data && typeof data.job_id === 'string' && typeof data.report_id === 'string' && Object.hasOwn(qualityStatusLabels, data.status))
const validPreview = (data: QualityPreview) => Boolean(data && typeof data.available === 'boolean' && data.counts && (['production_records', 'photos', 'lab_documents', 'valid_samples'] as const).every(key => data.counts[key] === null || Number.isSafeInteger(data.counts[key]) && Number(data.counts[key]) >= 0) && Array.isArray(data.issues) && data.issues.every(issue => typeof issue.message === 'string'))
const uncertainError = (reason: unknown) => {
  const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
  const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
  return !code || status >= 500 || [408, 429].includes(status) || /NETWORK|RETRYABLE|RESPONSE_INVALID/.test(code)
}

export default function QualityReportCenter({ client, company, options, onOpen, onPendingChange, onCommandChange, active = true }: { client: FarmClient; company: string; options: QualityOptions; onOpen: (reportId: string) => void; onPendingChange: (value: boolean) => void; onCommandChange?: (command: QualityPendingCommand | null) => void; active?: boolean }) {
  const [pageVisible, setPageVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => { const update = () => setPageVisible(document.visibilityState !== 'hidden'); document.addEventListener('visibilitychange', update); return () => document.removeEventListener('visibilitychange', update) }, [])
  const completedJob = useRef('')
  const waitingList = useRef<{ path: string | null; pending: boolean }>({ path: null, pending: false })
  const [cursor, setCursor] = useState(''), [previous, setPrevious] = useState<string[]>([])
  const [compose, setCompose] = useState(false), [filterUnit, setFilterUnit] = useState(''), [filterFrom, setFilterFrom] = useState(''), [filterTo, setFilterTo] = useState('')
  const [kind, setKind] = useState<'POND_PERIOD' | 'BATCH'>('POND_PERIOD'), [batchId, setBatchId] = useState('')
  const [unitId, setUnitId] = useState(''), [from, setFrom] = useState(''), [to, setTo] = useState('')
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [created, setCreated] = useState<QualityGeneration | null>(null)
  const body = useRef<Record<string, unknown> | null>(null), lock = useRef(false), alive = useRef(true)
  const path = client.organizationPath(company, '/quality-reports')
  const query = new URLSearchParams({ limit: '50', report_type: kind }); if (kind === 'BATCH' && batchId) query.set('batch_id', batchId); if (cursor) query.set('cursor', cursor); if (kind === 'POND_PERIOD' && filterUnit) query.set('unit_id', filterUnit); if (kind === 'POND_PERIOD' && filterFrom) query.set('date_from', filterFrom); if (kind === 'POND_PERIOD' && filterTo) query.set('date_to', filterTo)
  const list = useQualityRead<FarmPage<QualityReport>>(client, active && pageVisible && options.permissions.can_read ? path + '?' + query : null, validList)
  const previewQuery = new URLSearchParams({ report_type: 'POND_PERIOD', unit_id: unitId, date_from: from, date_to: to })
  const preview = useQualityRead<QualityPreview>(client, compose && unitId && from && to && from <= to ? client.organizationPath(company, '/quality-report-preview?' + previewQuery) : null, validPreview)
  const validateJob = useCallback((value: QualityJob) => validJob(value) && value.job_id === created?.job_id && value.report_id === created?.report_id, [created?.job_id, created?.report_id])
  const job = useQualityRead<QualityJob>(client, active && pageVisible && created && (options.permissions.can_read || options.permissions.can_generate) ? client.organizationPath(company, '/quality-report-jobs/' + encodeURIComponent(created.job_id)) : null, validateJob)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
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
    if (waitingList.current.path !== list.path) waitingList.current = { path: list.path, pending: false }
    if (list.data) {
      const localRunning = created && !job.denied && ['PENDING', 'RUNNING'].includes(job.data?.status || created.status)
      waitingList.current.pending = list.data.items.some(row => ['PENDING', 'RUNNING'].includes(row.update_state || '') && (!localRunning || row.report_id !== created.report_id || Boolean(row.current_job_id && row.current_job_id !== created.job_id)))
    }
    if (list.denied || !options.permissions.can_read) waitingList.current.pending = false
    if (!active || !pageVisible || !list.path || list.loading || list.denied || !waitingList.current.pending) return
    let current = true
    const timer = window.setTimeout(() => { if (current && document.visibilityState !== 'hidden') list.reload() }, 3000)
    return () => { current = false; window.clearTimeout(timer) }
  }, [active, pageVisible, options.permissions.can_read, list.path, list.data, list.loading, list.denied, list.reload, created?.job_id, created?.report_id, created?.status, job.data?.status, job.denied])
  const selectedUnit = options.unit_options.find(unit => unit.unit_id === unitId)
  const canGenerate = options.permissions.can_generate
  const canView = options.permissions.can_read
  const writableUnits = options.unit_options.filter(unit => unit.can_generate === true)
  function change(set: (value: string) => void, value: string) { if (!busy && !uncertain) { set(value); body.current = null; setError('') } }
  async function generate() {
    if (lock.current || !canGenerate || kind !== 'POND_PERIOD') return
    if (!body.current) {
      if (!selectedUnit?.can_generate || !/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) { setError('请选择塘和起止日期。'); return }
      if (from > to) { setError('结束日期不能早于开始日期。'); return }
      body.current = { client_command_id: crypto.randomUUID(), report_type: 'POND_PERIOD', unit_id: selectedUnit.unit_id, date_from: from, date_to: to, ...(selectedUnit.timezone_version !== null ? { expected_timezone_version: selectedUnit.timezone_version } : {}) }
    }
    lock.current = true; onCommandChange?.({ kind: 'REPORT', path, body: structuredClone(body.current!) }); setBusy(true); setError('')
    try {
      const result = uncertain ? await client.request<QualityGeneration>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(body.current!.client_command_id))), 'GET') : await client.request<QualityGeneration>(path, 'POST', body.current)
      if (!alive.current) return
      if (!result || typeof result.report_id !== 'string' || !result.report_id || typeof result.job_id !== 'string' || !result.job_id || !Object.hasOwn(qualityStatusLabels, result.status)) throw new FarmRequestError('RESPONSE_INVALID', '生成结果尚未确认，请核对原操作回执。')
      body.current = null; onCommandChange?.(null); setUncertain(false); setCreated(result); setCompose(false); list.reload()
    } catch (reason) {
      if (!alive.current) return
      setError(farmError(reason)); const unknown = uncertain || uncertainError(reason); setUncertain(unknown)
      if (!unknown) { body.current = null; onCommandChange?.(null) }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <section className="quality-workspace" aria-label="报告中心"><header><h2>报告中心</h2><div className="quality-actions">{options.permissions.can_read && <button type="button" className="secondary" onClick={list.reload}>刷新报告</button>}{canGenerate && kind === 'POND_PERIOD' && <button type="button" className="primary" disabled={!writableUnits.length || busy || uncertain} onClick={() => { if (!unitId && writableUnits.some(unit => unit.unit_id === filterUnit)) setUnitId(filterUnit); if (!from) setFrom(filterFrom); if (!to) setTo(filterTo); setCompose(true) }}>生成报告</button>}</div></header>
    {canView && <div className="quality-actions" role="group" aria-label="报告类别">{([['POND_PERIOD', '塘口时段'], ['BATCH', '批次报告']] as const).map(([key, label]) => <button type="button" className={kind === key ? 'primary' : 'secondary'} aria-pressed={kind === key} disabled={busy || uncertain} key={key} onClick={() => { setKind(key); setCursor(''); setPrevious([]) }}>{label}</button>)}</div>}
    {kind === 'BATCH' && <div className="quality-toolbar"><label>批次<select aria-label="报告批次" value={batchId} onChange={event => { setBatchId(event.target.value); setCursor(''); setPrevious([]) }}><option value="">全部授权批次</option>{options.batch_options.map(batch => <option key={batch.batch_id} value={batch.batch_id}>{batch.batch_code}{batch.species_name ? ' / ' + batch.species_name : ''}</option>)}</select></label></div>}
    {canView && kind === 'POND_PERIOD' && <div className="quality-toolbar" aria-label="报告筛选"><label>查看塘口<select aria-label="报告塘口" value={filterUnit} onChange={event => { setFilterUnit(event.target.value); setCursor(''); setPrevious([]) }}><option value="">全部塘</option>{options.unit_options.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.base_name} / {unit.name}</option>)}</select></label><label>开始日期<input aria-label="筛选开始日期" type="date" value={filterFrom} onChange={event => { setFilterFrom(event.target.value); setCursor(''); setPrevious([]) }} /></label><label>结束日期<input aria-label="筛选结束日期" type="date" value={filterTo} onChange={event => { setFilterTo(event.target.value); setCursor(''); setPrevious([]) }} /></label></div>}
    {compose && <AssetDialog title="生成报告" closeDisabled={busy || uncertain} onClose={() => { if (!busy && !uncertain) setCompose(false) }}><div className="quality-workspace">
    {canGenerate && <form className="quality-toolbar" aria-label="生成塘口报告" onSubmit={event => { event.preventDefault(); void generate() }}><label>塘口<select aria-label="生成报告塘口" disabled={busy || uncertain} value={unitId} onChange={event => change(setUnitId, event.target.value)}><option value="">请选择可生成报告的塘</option>{writableUnits.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.base_name} / {unit.name || (unit.code ? unit.code + '号塘' : '塘')}</option>)}</select></label><label>开始日期<input aria-label="报告开始日期" type="date" disabled={busy || uncertain} value={from} onChange={event => change(setFrom, event.target.value)} /></label><label>结束日期<input aria-label="报告结束日期" type="date" disabled={busy || uncertain} value={to} onChange={event => change(setTo, event.target.value)} /></label>{canGenerate && <button className="primary" type="submit" disabled={busy}>{busy ? '正在提交…' : uncertain ? '核对原操作结果' : '开始生成'}</button>}</form>}
    {kind === 'POND_PERIOD' && selectedUnit && <p className="quality-note">{timeZoneLabel(selectedUnit.business_timezone)}{selectedUnit.business_timezone ? '，包含起止两天。' : '，请先完善基地时区。'}</p>}
    {preview.path && <div aria-label="生成前资料核对"><QualityReadStatus {...preview} />{preview.data && <><dl className="quality-facts">{([['production_records', '生产记录'], ['photos', '区间照片'], ['lab_documents', '检测资料'], ['valid_samples', '有效采样']] as const).map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{preview.data!.counts[key] === null ? '暂不能核对' : preview.data!.counts[key]}</dd></div>)}</dl>{preview.data.issues.map((issue, index) => <p className="quality-warning" key={issue.code + index}>{issue.message}</p>)}</>}{preview.error && <p className="quality-note">暂不能核对资料，仍可生成并在报告中查看缺项。</p>}</div>}
    {error && <p role="alert" className="form-error">{error}</p>}{uncertain && <p role="status" className="quality-warning">生成结果未确认，所选塘和日期已保留。请稍后核对原操作回执，不要重复新建。</p>}
    </div></AssetDialog>}
    {created && <div className="quality-document" aria-label="本次报告任务"><div className="quality-list-row"><div><strong>{job.error ? '暂不能核对生成状态' : qualityStatusLabels[job.data?.status ?? created.status]}</strong>{job.data?.error && <p role="alert">{job.data.error}</p>}</div><button className="secondary" type="button" onClick={() => { job.reload(); list.reload() }}>更新进度</button>{options.permissions.can_read && <button className="primary" type="button" onClick={() => onOpen(created.report_id)}>查看报告</button>}</div><QualityReadStatus {...job} /></div>}
    {options.permissions.can_read ? <><QualityReadStatus {...list} />{list.data && <>{list.data.items.length ? <ul className="quality-list">{list.data.items.map(report => <li key={report.report_id}><div className="quality-list-row"><div><strong>{report.title}</strong><p>{report.date_from} 至 {report.date_to} · {timeZoneLabel(report.time_zone)}</p><div className="quality-meta"><span>{report.report_type === 'BATCH' ? '批次报告' : '塘口时段报告'}</span><span>{report.latest_version === null ? report.update_state === 'FAILED' ? '生成失败' : report.update_state === 'RUNNING' ? '正在生成' : '排队生成' : '第 ' + report.latest_version + ' 版'}</span>{report.latest_version !== null && (report.pending_update || report.update_state === 'FAILED') && <span className="quality-state quality-state--warning">{report.update_state === 'FAILED' ? '有新资料，更新失败' : '有新资料待更新'}</span>}{report.update_state === 'FAILED' && report.update_error && <span>{report.update_error}</span>}</div></div><button className="secondary" type="button" onClick={() => onOpen(report.report_id)}>阅读报告</button></div></li>)}</ul> : <p className="quality-empty">还没有报告。选择塘和日期生成；批次结束后，批次报告会自动出现在这里。</p>}<div className="quality-pagination">{previous.length > 0 && <button className="secondary" type="button" onClick={() => { setCursor(previous.at(-1) ?? ''); setPrevious(items => items.slice(0, -1)) }}>上一页</button>}{list.data.has_more && <button className="secondary" type="button" onClick={() => { setPrevious(items => [...items, cursor]); setCursor(list.data!.next_cursor!) }}>下一页</button>}</div></>}</> : <p role="status" className="quality-empty">当前没有报告查看权限，已提交任务会在后台继续生成。</p>}
  </section>
}
