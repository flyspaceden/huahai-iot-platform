import { isLabV2, type LabV2Detail } from './qualityLabV2'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { archiveRejectedQualityCommand, clearPendingReport, knownContinuationRejection, assertQualityCommandAccess, continueQualityCommand, pendingReport, preservePendingReport, type RejectedQualityCommand, type QualityRestoredDraft } from './qualityCommandRecovery'
import { FarmRequestError } from './api/farm'
import { AssetDialog } from './AssetDialog'
import QualityReportCenter from './QualityReportCenter'
import QualityReportDetail from './QualityReportDetail'
import QualityLabDocuments, { QualityLabHistorical } from './QualityLabDocuments'
import QualityReportStandards from './QualityReportStandards'
import LabExternalSettings from './LabExternalSettings'
import { QualityReadStatus, useQualityRead } from './qualityReportRead'
import { qualityDataPermissions, type QualityEvidence, type QualityOptions, type QualityPendingCommand, type QualityView } from './qualityReportTypes'
import { timeZoneLabel } from './timeZoneLabel'
import './quality-reports.css'
import { Button, compareValues } from './design'

const flags = ['can_read', 'can_generate', 'can_download', 'can_read_lab', 'can_edit_lab', 'can_read_standards', 'can_configure_standards'] as const
const validOptions = (data: QualityOptions) => Boolean(data && Array.isArray(data.unit_options) && Array.isArray(data.batch_options) && (!data.metric_options || Array.isArray(data.metric_options) && data.metric_options.every(metric => Number.isSafeInteger(metric.code) && typeof metric.label === 'string' && typeof metric.unit === 'string')) && data.permissions && flags.every(flag => typeof data.permissions[flag] === 'boolean') && data.unit_options.every(unit => typeof unit.unit_id === 'string' && typeof unit.station_id === 'string' && typeof unit.name === 'string' && typeof unit.base_name === 'string' && typeof unit.can_generate === 'boolean' && typeof unit.can_edit_lab === 'boolean' && (unit.business_timezone === null || typeof unit.business_timezone === 'string') && (unit.timezone_version === null || Number.isSafeInteger(unit.timezone_version))) && new Set(data.unit_options.map(unit => unit.unit_id)).size === data.unit_options.length && data.batch_options.every(batch => typeof batch.batch_id === 'string' && typeof batch.batch_code === 'string' && typeof batch.can_generate === 'boolean' && typeof batch.can_edit_lab === 'boolean' && Array.isArray(batch.unit_ids)))
export function qualityViewAllowed(view: QualityView, permissions: string[]) {
  return (view === 'reports' ? ['reports.read', 'reports.generate', 'reports.download'] : view === 'labDocuments' ? ['lab.read', 'lab.edit', 'lab.external_configure'] : ['report_standards.read', 'report_standards.configure']).some(code => permissions.includes(code))
}

export function matchesQualityReceipt(command: QualityPendingCommand, result: Record<string, unknown>): boolean {
  if (!result || typeof result !== 'object') return false
  const expected = Number(command.body.expected_version || 0) + 1
  const originalId = command.path.match(/\/(?:lab-documents|report-standards)\/([^/]+)/)?.[1]
  return command.kind === 'REPORT' ? typeof result.report_id === 'string' && Boolean(result.report_id) && typeof result.job_id === 'string' && Boolean(result.job_id) && ['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED'].includes(String(result.status)) : command.kind === 'LAB' ? typeof result.document_id === 'string' && Boolean(result.document_id) && (!originalId || result.document_id === originalId) && result.version === expected && result.current_version === expected && result.review_status === 'NONE' : typeof result.standard_id === 'string' && Boolean(result.standard_id) && (!originalId || result.standard_id === originalId) && result.version === expected && result.review_status === 'NONE'

}

export default function QualityReportWorkspace({ client, company, userId, permissions, view, onPendingChange, onSource }: { client: FarmClient; company: string; userId: string; permissions: string[]; view: QualityView; onPendingChange: (value: boolean) => void; onSource: (path: string, label: string) => void }) {
  return <Workspace key={JSON.stringify([company, userId])} client={client} company={company} userId={userId} permissions={permissions} view={view} onPendingChange={onPendingChange} onSource={onSource} />
}
function Workspace({ client, company, userId, permissions, view, onPendingChange, onSource }: Parameters<typeof QualityReportWorkspace>[0]) {
  const [visited, setVisited] = useState<Set<QualityView>>(() => new Set([view])), [reportId, setReportId] = useState(() => new URLSearchParams(window.location.search).get('quality-report') || ''), [sourceError, setSourceError] = useState(''), [historicalLab, setHistoricalLab] = useState<{ id: string; version: number } | null>(null)
  const [pending, setPending] = useState({ reports: false, labDocuments: false, reportStandards: false, labSettings: false })
  const [command, setCommand] = useState<QualityPendingCommand | null>(null), [recovering, setRecovering] = useState(false), [checking, setChecking] = useState(false), [commandError, setCommandError] = useState(''), [commandNotice, setCommandNotice] = useState('')
  const [commandConflict, setCommandConflict] = useState(false), [latestCorrection, setLatestCorrection] = useState<{ version: number; value: unknown } | null>(null), [freshCorrection, setFreshCorrection] = useState(false), [failedCommands, setFailedCommands] = useState<QualityPendingCommand[]>([])
  const [knownRejected, setKnownRejected] = useState(false), [restoredDraft, setRestoredDraft] = useState<QualityRestoredDraft | null>(null)
  const [parkedReport, setParkedReport] = useState<QualityPendingCommand | null>(null), [reportStorageError, setReportStorageError] = useState(''), [reportEditor, setReportEditor] = useState(0)
  const latestLegacyLab = useRef<LabV2Detail | null>(null)
  const rejectedInput = useRef<RejectedQualityCommand | null>(null), checkLock = useRef(false)
  const commandRef = useRef<QualityPendingCommand | null>(null), checkController = useRef<AbortController | null>(null), permissionVersion = useRef(JSON.stringify(permissions))
  const commandChanged = useCallback((value: QualityPendingCommand | null) => {
    const copy = value ? structuredClone(value) : null
    if (copy?.kind === 'REPORT') preservePendingReport(company, userId, copy)
    if (!copy && commandRef.current?.kind === 'REPORT') {
      clearPendingReport(company, userId, commandRef.current)
      setParkedReport(null)
    }
    commandRef.current = copy; setCommand(copy); if (copy) setRestoredDraft(null); if (!copy) setRecovering(false)
  }, [company, userId])
  useEffect(() => {
    try { setParkedReport(pendingReport(company, userId)) }
    catch { setReportStorageError('本机原报告请求暂不能读取，已保留原内容。') }
  }, [company, userId])
  function deferReport() {
    const original = commandRef.current
    if (original?.kind !== 'REPORT' || checking || commandConflict || knownRejected || freshCorrection) return
    try {
      preservePendingReport(company, userId, original)
      setParkedReport(original); commandRef.current = null; setCommand(null); setRecovering(false); setCommandError('')
      setReportEditor(value => value + 1); setPending(previous => ({ ...previous, reports: false }))
    } catch (reason) { setCommandError(farmError(reason)); setRecovering(true) }
  }
  function resumeReport() {
    if (!parkedReport || commandRef.current) return
    try {
      const original = pendingReport(company, userId)
      if (!original || JSON.stringify(original) !== JSON.stringify(parkedReport)) throw new Error('本机报告待办已变化，请重新打开报告中心。')
      commandRef.current = original; setCommand(original); setRecovering(true); setCommandError('')
    } catch (reason) { setReportStorageError(farmError(reason)) }
  }
  const options = useQualityRead<QualityOptions>(client, qualityDataPermissions.some(code => permissions.includes(code)) || command || pending.labDocuments ? client.organizationPath(company, '/quality-report-options') : null, validOptions)
  // 接口按编号给塘口：排成一个基地挨着一个基地、按名字
  const places = useMemo(() => options.data && { ...options.data, unit_options: [...options.data.unit_options].sort((a, b) => compareValues(a.base_name, b.base_name, 'asc') || compareValues(a.name, b.name, 'asc')) }, [options.data])
  const shownOptions = places || (pending.labDocuments ? { unit_options: [], batch_options: [], permissions: { can_read: false, can_generate: false, can_download: false, can_read_lab: false, can_edit_lab: false, can_read_standards: false, can_configure_standards: false } } : null)
  const available = (target: QualityView) => Boolean(shownOptions && (target === 'reports' ? shownOptions.permissions.can_read || shownOptions.permissions.can_generate || shownOptions.permissions.can_download : target === 'labDocuments' ? shownOptions.permissions.can_read_lab || shownOptions.permissions.can_edit_lab : shownOptions.permissions.can_read_standards || shownOptions.permissions.can_configure_standards))
  const reportPending = useCallback((value: boolean) => setPending(state => state.reports === value ? state : { ...state, reports: value }), [])
  const labPending = useCallback((value: boolean) => setPending(state => state.labDocuments === value ? state : { ...state, labDocuments: value }), [])
  const labSettingsPending = useCallback((value: boolean) => setPending(state => state.labSettings === value ? state : { ...state, labSettings: value }), [])
  const standardPending = useCallback((value: boolean) => setPending(state => state.reportStandards === value ? state : { ...state, reportStandards: value }), [])
  useEffect(() => { setVisited(previous => previous.has(view) ? previous : new Set([...previous, view])) }, [view])
  useEffect(() => { onPendingChange(Boolean(command) || Object.values(pending).some(Boolean)); return () => onPendingChange(false) }, [pending, command, onPendingChange])
  useEffect(() => {
    const clear = () => { checkController.current?.abort(); setChecking(false); setReportId(''); setHistoricalLab(null); setLatestCorrection(null); if (commandRef.current) setRecovering(true); options.reload() }
    window.addEventListener('huahai-permissions-changed', clear); window.addEventListener('huahai-admin-session-ended', clear)
    return () => { window.removeEventListener('huahai-permissions-changed', clear); window.removeEventListener('huahai-admin-session-ended', clear) }
  }, [])
  useEffect(() => {
    const version = JSON.stringify(permissions)
    if (permissionVersion.current !== version) { permissionVersion.current = version; checkController.current?.abort(); setChecking(false); setReportId(''); setHistoricalLab(null); setLatestCorrection(null); if (commandRef.current) setRecovering(true); options.reload() }
  }, [permissions])
  useEffect(() => () => checkController.current?.abort(), [])
  const canConfirm = Boolean(options.data && command && (command.kind === 'REPORT' ? options.data.permissions.can_generate : command.kind === 'LAB' ? options.data.permissions.can_edit_lab : options.data.permissions.can_configure_standards))
  async function confirmCommand(continueOriginal = false) {
    if (!command || checkLock.current || checking || !canConfirm || commandConflict || knownRejected) return
    if (rejectedInput.current) { try { const failure = rejectedInput.current; archiveRejectedQualityCommand(company, userId, failure); if (failure.command.kind === 'REPORT') clearPendingReport(company, userId, failure.command); rejectedInput.current = null; setFailedCommands(rows => [...rows, failure.command]); setCommandConflict(failure.reason_code === 'VERSION_CONFLICT'); setKnownRejected(failure.reason_code === 'VALIDATION_FAILED'); setCommandError('原操作已拒绝，失败输入已保留。') } catch { setCommandError('本机失败输入尚未保存，请恢复本机空间后保存记录；不会重发原操作。') } return }
    checkLock.current = true
    const controller = new AbortController(); checkController.current = controller; setChecking(true); setCommandError('')
    let posted = false
    try {
      const original = commandRef.current!, epoch = client.contextVersion?.()
      const guard = { userId, signal: controller.signal, active: () => commandRef.current === original && !controller.signal.aborted && client.contextVersion?.() === epoch, onWrite: () => { posted = true; setFreshCorrection(false) } }
      let result: Record<string, unknown>
      if (freshCorrection) { const access = await assertQualityCommandAccess(client, company, original, guard); if (!guard.active()) throw new DOMException('账号或公司已变化', 'AbortError'); guard.onWrite(); result = await client.request<Record<string, unknown>>(original.path, access.method, structuredClone(original.body), controller.signal) }
      else result = continueOriginal ? await continueQualityCommand<Record<string, unknown>>(client, company, original, guard) : await client.request<Record<string, unknown>>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(original.body.client_command_id))), 'GET', undefined, controller.signal)
      if (controller.signal.aborted || client.contextVersion?.() !== epoch) return
      const valid = matchesQualityReceipt(command, result)
      if (!valid) throw new Error('原操作回执尚未核对完整，请继续保留本次内容。')
      commandChanged(null); setRecovering(false); setCommandNotice('原操作已保存，请查看最新资料。'); options.reload()
      if (command.kind === 'REPORT' && typeof result.report_id === 'string') setReportId(result.report_id)
    } catch (reason) { if (!controller.signal.aborted) { setCommandError(farmError(reason)); if (posted && knownContinuationRejection(reason)) { const failure = { command: structuredClone(command), status: (reason as FarmRequestError).status, reason_code: (reason as FarmRequestError).reasonCode }; rejectedInput.current = failure; try { archiveRejectedQualityCommand(company, userId, failure); if (failure.command.kind === 'REPORT') clearPendingReport(company, userId, failure.command); rejectedInput.current = null; setFailedCommands(rows => [...rows, failure.command]); setCommandConflict(failure.reason_code === 'VERSION_CONFLICT'); setKnownRejected(failure.reason_code === 'VALIDATION_FAILED'); setLatestCorrection(null) } catch { setCommandError('本机失败输入尚未保存，请恢复本机空间后保存记录；不会重发原操作。') } } } }
    finally { checkLock.current = false; if (!controller.signal.aborted) setChecking(false) }
  }
  async function readCorrection() {
    if (!command || checking || !canConfirm) return
    const controller = new AbortController(); checkController.current = controller; setChecking(true); setCommandError('')
    const original = commandRef.current!, epoch = client.contextVersion?.()
    try {
      const access = await assertQualityCommandAccess(client, company, original, { userId, signal: controller.signal, active: () => commandRef.current === original && !controller.signal.aborted && client.contextVersion?.() === epoch })
      if (controller.signal.aborted || client.contextVersion?.() !== epoch) return
      latestLegacyLab.current = original.kind === 'LAB' && original.body.schema_version !== 2 && isLabV2(access.detail) ? access.detail : null
      const value = access.latest as { version?: number } | null
      const unit = access.options.unit_options.find(row => row.unit_id === original.body.unit_id)
      const version = original.kind === 'REPORT' ? unit?.timezone_version : value?.version
      if (!Number.isSafeInteger(version) || Number(version) < 1) throw new Error('当前版本未完整读取，请保留原输入。')
      setLatestCorrection({ version: Number(version), value: original.kind === 'REPORT' ? { time_zone: unit?.business_timezone, version } : value })
    } catch (error) { if (!controller.signal.aborted) setCommandError(farmError(error)) }
    finally { if (!controller.signal.aborted) setChecking(false) }
  }
  async function editRejectedDraft() {
    if (!command || checking || !canConfirm || !knownRejected) return
    const original = commandRef.current!, epoch = client.contextVersion?.(), controller = new AbortController(); checkController.current = controller; setChecking(true); setCommandError('')
    try {
      const access = await assertQualityCommandAccess(client, company, original, { userId, signal: controller.signal, active: () => commandRef.current === original && !controller.signal.aborted && client.contextVersion?.() === epoch })
      if (controller.signal.aborted || client.contextVersion?.() !== epoch) return
      setRestoredDraft({ command: structuredClone(original), detail: access.detail }); setKnownRejected(false); commandChanged(null); setRecovering(false); setCommandNotice('原操作校验未通过，失败输入已保留。请修改原稿后另行保存。')
    } catch (error) { if (!controller.signal.aborted) setCommandError(farmError(error)) }
    finally { if (!controller.signal.aborted) setChecking(false) }
  }
  function acceptCorrection() {
    if (!command || !latestCorrection || checking || !canConfirm) return
    if (command.kind === 'LAB' && command.body.schema_version !== 2 && latestLegacyLab.current) {
      try { archiveRejectedQualityCommand(company, userId, { command: structuredClone(command), status: 409, reason_code: 'VERSION_CONFLICT' }); const original = structuredClone(command); setRestoredDraft({ command: original, detail: latestLegacyLab.current }); commandChanged(null); setRecovering(false); setCommandConflict(false); setLatestCorrection(null); setCommandNotice('旧单样本原稿已保留，请明确打开最新多样本资料。') } catch { setCommandError('旧失败输入尚未完整保存，原请求仍保留。') }
      return
    }
    const body = structuredClone(command.body)
    body.client_command_id = crypto.randomUUID()
    body[command.kind === 'REPORT' ? 'expected_timezone_version' : 'expected_version'] = latestCorrection.version
    commandChanged({ ...command, body }); setFreshCorrection(true); setCommandConflict(false); setLatestCorrection(null); setCommandError('')
  }
  function selectReport(id: string) { setReportId(id); const url = new URL(window.location.href); if (id) url.searchParams.set('quality-report', id); else url.searchParams.delete('quality-report'); window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash) }
  function evidence(item: QualityEvidence) {
    const historical = item.path && /^\/lab-documents\/([A-Za-z0-9_-]+)\/versions\/([1-9]\d*)$/.exec(item.path)
    const record = item.path && /^\/records\/([0-9a-f-]{36})\?revision_id=([0-9a-f-]{36})$/i.exec(item.path)
    if (!item.can_open || !item.path || !(historical || record || /^\/photos\/[A-Za-z0-9_-]+$/.test(item.path)) || historical && item.source_version !== Number(historical[2]) || record && (item.source_id !== record[1] || item.revision_id !== record[2] || !['PRODUCTION', 'INVENTORY'].includes(item.kind))) { setSourceError('原始依据暂不能打开，请重新读取报告。'); return }
    setSourceError(''); if (historical) setHistoricalLab({ id: historical[1], version: Number(historical[2]) }); else onSource(item.path, item.label)
  }
  return <><QualityReadStatus {...options} />{view === 'labDocuments' && permissions.includes('lab.external_configure') && <LabExternalSettings client={client} company={company} userId={userId} onPendingChange={labSettingsPending} />}{commandNotice && <p role="status" className="quality-note">{commandNotice}</p>}{recovering && command && <AssetDialog title="核对原操作" closeDisabled={command.kind !== 'REPORT' || checking || commandConflict || knownRejected || freshCorrection} onClose={deferReport}><section className="quality-workspace quality-warning" aria-label="待确认的原操作">{command.kind === 'REPORT' && <p>{options.data?.unit_options.find(unit => unit.unit_id === command.body.unit_id)?.name || '原塘口'} · {String(command.body.date_from)} 至 {String(command.body.date_to)}</p>}<p role="status">原操作和输入已保留。权限已刷新。可核对原结果，或继续本次保存；继续前会重新检查当前权限。</p><Button disabled={checking || !canConfirm || commandConflict || knownRejected} onClick={() => { void confirmCommand() }}>{checking ? '正在核对…' : rejectedInput.current ? '保存失败记录' : freshCorrection ? '保存已核对的更正' : '核对原操作结果'}</Button>{!freshCorrection && !rejectedInput.current && !knownRejected && <Button disabled={checking || !canConfirm || commandConflict || knownRejected} onClick={() => { void confirmCommand(true) }}>继续本次保存</Button>}{knownRejected && <div><p>原操作未通过校验，原编号和输入已留存。</p><details open><summary>原输入</summary><RecoveryFacts value={command.body} /></details><Button disabled={checking || !canConfirm} onClick={() => { void editRejectedDraft() }}>修改原稿</Button></div>}{commandConflict && <div><p>原操作因版本变化未能保存，原输入仍保留。请先核对最新资料。</p><Button disabled={checking || !canConfirm} onClick={() => { void readCorrection() }}>读取最新资料</Button>{latestCorrection && <><div className="quality-form-grid"><details open><summary>原输入</summary><RecoveryFacts value={command.body} /></details><details open><summary>最新资料</summary>{latestLegacyLab.current && command.kind === 'LAB' && command.body.schema_version !== 2 ? <p>资料已升级为多样本，第 {latestCorrection.version} 版；旧原稿不会自动套入。</p> : <RecoveryFacts value={latestCorrection.value} />}</details></div><Button disabled={checking || !canConfirm} onClick={acceptCorrection}>{latestLegacyLab.current && command.kind === 'LAB' && command.body.schema_version !== 2 ? '查看旧稿与最新资料' : '已核对，按原稿另行更正'}</Button></>}</div>}{failedCommands.length > 0 && <details><summary>已保留的失败输入</summary>{failedCommands.map((row, index) => <RecoveryFacts key={index} value={row.body} />)}</details>}<Button disabled={checking} onClick={options.reload}>重新读取权限</Button>{!canConfirm && <p className="quality-note">请先恢复本次操作权限，再核对回执。</p>}{commandError && <p role="alert">{commandError} 原操作仍保留。</p>}</section></AssetDialog>}{sourceError && <p role="alert" className="form-error">{sourceError}</p>}{view === 'reports' && reportStorageError && <p role="alert">{reportStorageError}</p>}{view === 'reports' && parkedReport && !command && <div className="quality-warning" role="status"><p>报告待确认 · {shownOptions?.unit_options.find(unit => unit.unit_id === parkedReport.body.unit_id)?.name || '原塘口'} · {String(parkedReport.body.date_from)} 至 {String(parkedReport.body.date_to)}</p><Button onClick={resumeReport}>处理原请求</Button></div>}{shownOptions && !recovering && <>
    {visited.has('reports') && available('reports') && <div hidden={view !== 'reports'}><div hidden={Boolean(shownOptions.permissions.can_read && reportId)}><QualityReportCenter key={reportEditor} generationBlocked={Boolean(parkedReport || reportStorageError)} onDefer={deferReport} restoredDraft={restoredDraft} userId={userId} active={view === 'reports' && !Boolean(shownOptions.permissions.can_read && reportId)} client={client} company={company} options={shownOptions} onOpen={selectReport} onPendingChange={reportPending} onCommandChange={commandChanged} /></div>{shownOptions.permissions.can_read && reportId && <QualityReportDetail active={view === 'reports'} key={company + reportId} client={client} company={company} reportId={reportId} onBack={() => selectReport('')} onEvidence={evidence} />}</div>}
    {visited.has('labDocuments') && (available('labDocuments') || pending.labDocuments) && <div hidden={view !== 'labDocuments'}><QualityLabDocuments restoredDraft={restoredDraft} client={client} company={company} userId={userId} options={shownOptions} onPendingChange={labPending} onCommandChange={commandChanged} onRefreshAccess={options.reload} /></div>}
    {visited.has('reportStandards') && available('reportStandards') && <div hidden={view !== 'reportStandards'}><QualityReportStandards restoredDraft={restoredDraft} client={client} company={company} userId={userId} options={shownOptions} onPendingChange={standardPending} onCommandChange={commandChanged} /></div>}
    {historicalLab && <QualityLabHistorical client={client} company={company} documentId={historicalLab.id} version={historicalLab.version} onClose={() => setHistoricalLab(null)} />}
    {!available(view) && !(view === 'labDocuments' && permissions.includes('lab.external_configure')) && <p role="status">当前没有此功能的权限。</p>}
  </>}</>
}

const recoveryLabels: Record<string, string> = { expected_version: '原版本', expected_timezone_version: '时区版本', title: '名称', reason: '原因', unit_id: '塘口标识', batch_id: '批次标识', report_type: '报告类别', date_from: '开始日期', date_to: '结束日期', asset_id: '原件标识', filename: '原件名称', sample: '样本信息', results: '检测项目', institution: '机构', report_number: '报告编号', sample_number: '样品编号', sample_matrix: '基质', species_name: '鱼种', sampled_at: '准确采样时刻', sample_date: '采样日期', report_date: '报告日期', sampling_location: '采样位置', name: '项目名称', raw_result: '原文结果', qualifier: '结果限定', value: '数值', unit: '单位', method: '方法', lod: '检出限', loq: '定量限', page: '原文页码', analyte_form: '化学形态', status: '状态', number: '标准编号', version_label: '版本名称', category: '类别', official_url: '来源地址', effective_from: '起始有效日', effective_until: '有效至', clauses: '条款', matrix: '基质', lower: '下限', upper: '上限', metric_code: '指标编号', verified: '已核实', version: '当前版本', time_zone: '业务时区', standard_id: '依据标识', document_id: '资料标识', created_at: '创建时间', created_by: '提交人', institution_verified: '机构真实性已核验', asset: '原件资料', content_type: '文件类型', byte_size: '文件字节数', sha256: '校验值' }
const recoveryValues: Record<string, string> = { ACTIVE: '直接引用', INACTIVE: '已停用', DRAFT: '待核实', VERIFIED: '已核实', WATER: '水体要求', PRODUCT: '产品检测', COMPANY: '公司资料（仅存档）', POND_PERIOD: '塘口时段', BATCH: '批次', VALUE: '明确数值', LT: '小于', LE: '不大于', GT: '大于', GE: '不小于', NOT_DETECTED: '未检出', UNREADABLE: '未识别', MISSING: '未提供' }
function RecoveryFacts({ value }: { value: unknown }): React.ReactNode {
  if (value == null || value === '') return '未提供'
  if (Array.isArray(value)) return <ol>{value.map((row, index) => <li key={index}><RecoveryFacts value={row} /></li>)}</ol>
  if (typeof value === 'object') return <dl className="farm-facts">{Object.entries(value).filter(([key]) => key !== 'client_command_id').map(([key, item]) => <div key={key}><dt>{recoveryLabels[key] || '附加字段'}</dt><dd>{key === 'time_zone' && typeof item === 'string' ? timeZoneLabel(item) : <RecoveryFacts value={item} />}</dd></div>)}</dl>
  if (typeof value === 'boolean') return value ? '是' : '否'
  return recoveryValues[String(value)] || String(value)
}
