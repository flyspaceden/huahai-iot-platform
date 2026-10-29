import { useCallback, useEffect, useRef, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { AssetDialog } from './AssetWorkspace'
import QualityReportCenter from './QualityReportCenter'
import QualityReportDetail from './QualityReportDetail'
import QualityLabDocuments, { QualityLabHistorical } from './QualityLabDocuments'
import QualityReportStandards from './QualityReportStandards'
import { QualityReadStatus, useQualityRead } from './qualityReportRead'
import { qualityPermissions, type QualityEvidence, type QualityOptions, type QualityPendingCommand, type QualityView } from './qualityReportTypes'
import './quality-reports.css'

const flags = ['can_read', 'can_generate', 'can_download', 'can_read_lab', 'can_edit_lab', 'can_read_standards', 'can_configure_standards'] as const
const validOptions = (data: QualityOptions) => Boolean(data && Array.isArray(data.unit_options) && Array.isArray(data.batch_options) && (!data.metric_options || Array.isArray(data.metric_options) && data.metric_options.every(metric => Number.isSafeInteger(metric.code) && typeof metric.label === 'string' && typeof metric.unit === 'string')) && data.permissions && flags.every(flag => typeof data.permissions[flag] === 'boolean') && data.unit_options.every(unit => typeof unit.unit_id === 'string' && typeof unit.station_id === 'string' && typeof unit.name === 'string' && typeof unit.base_name === 'string' && typeof unit.can_generate === 'boolean' && typeof unit.can_edit_lab === 'boolean' && (unit.business_timezone === null || typeof unit.business_timezone === 'string') && (unit.timezone_version === null || Number.isSafeInteger(unit.timezone_version))) && new Set(data.unit_options.map(unit => unit.unit_id)).size === data.unit_options.length && data.batch_options.every(batch => typeof batch.batch_id === 'string' && typeof batch.batch_code === 'string' && typeof batch.can_generate === 'boolean' && typeof batch.can_edit_lab === 'boolean' && Array.isArray(batch.unit_ids)))
export function qualityViewAllowed(view: QualityView, permissions: string[]) {
  return (view === 'reports' ? ['reports.read', 'reports.generate', 'reports.download'] : view === 'labDocuments' ? ['lab.read', 'lab.edit'] : ['report_standards.read', 'report_standards.configure']).some(code => permissions.includes(code))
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
  const [pending, setPending] = useState({ reports: false, labDocuments: false, reportStandards: false })
  const [command, setCommand] = useState<QualityPendingCommand | null>(null), [recovering, setRecovering] = useState(false), [checking, setChecking] = useState(false), [commandError, setCommandError] = useState(''), [commandNotice, setCommandNotice] = useState('')
  const commandRef = useRef<QualityPendingCommand | null>(null), checkController = useRef<AbortController | null>(null), permissionVersion = useRef(JSON.stringify(permissions))
  const commandChanged = useCallback((value: QualityPendingCommand | null) => { const copy = value ? structuredClone(value) : null; commandRef.current = copy; setCommand(copy); if (!copy) setRecovering(false) }, [])
  const options = useQualityRead<QualityOptions>(client, qualityPermissions.some(code => permissions.includes(code)) || command || pending.labDocuments ? client.organizationPath(company, '/quality-report-options') : null, validOptions)
  const shownOptions = options.data || (pending.labDocuments ? { unit_options: [], batch_options: [], permissions: { can_read: false, can_generate: false, can_download: false, can_read_lab: false, can_edit_lab: false, can_read_standards: false, can_configure_standards: false } } : null)
  const available = (target: QualityView) => Boolean(shownOptions && (target === 'reports' ? shownOptions.permissions.can_read || shownOptions.permissions.can_generate || shownOptions.permissions.can_download : target === 'labDocuments' ? shownOptions.permissions.can_read_lab || shownOptions.permissions.can_edit_lab : shownOptions.permissions.can_read_standards || shownOptions.permissions.can_configure_standards))
  const reportPending = useCallback((value: boolean) => setPending(state => state.reports === value ? state : { ...state, reports: value }), [])
  const labPending = useCallback((value: boolean) => setPending(state => state.labDocuments === value ? state : { ...state, labDocuments: value }), [])
  const standardPending = useCallback((value: boolean) => setPending(state => state.reportStandards === value ? state : { ...state, reportStandards: value }), [])
  useEffect(() => { setVisited(previous => previous.has(view) ? previous : new Set([...previous, view])) }, [view])
  useEffect(() => { onPendingChange(Boolean(command) || Object.values(pending).some(Boolean)); return () => onPendingChange(false) }, [pending, command, onPendingChange])
  useEffect(() => {
    const clear = () => { checkController.current?.abort(); setChecking(false); setReportId(''); setHistoricalLab(null); if (commandRef.current) setRecovering(true); options.reload() }
    window.addEventListener('huahai-permissions-changed', clear); window.addEventListener('huahai-admin-session-ended', clear)
    return () => { window.removeEventListener('huahai-permissions-changed', clear); window.removeEventListener('huahai-admin-session-ended', clear) }
  }, [])
  useEffect(() => {
    const version = JSON.stringify(permissions)
    if (permissionVersion.current !== version) { permissionVersion.current = version; checkController.current?.abort(); setChecking(false); setReportId(''); setHistoricalLab(null); if (commandRef.current) setRecovering(true); options.reload() }
  }, [permissions])
  useEffect(() => () => checkController.current?.abort(), [])
  const canConfirm = Boolean(options.data && command && (command.kind === 'REPORT' ? options.data.permissions.can_generate : command.kind === 'LAB' ? options.data.permissions.can_edit_lab : options.data.permissions.can_configure_standards))
  async function confirmCommand() {
    if (!command || checking || !canConfirm) return
    const controller = new AbortController(); checkController.current = controller; setChecking(true); setCommandError('')
    try {
      const result = await client.request<Record<string, unknown>>(client.organizationPath(company, '/sync/receipts/' + encodeURIComponent(String(command.body.client_command_id))), 'GET', undefined, controller.signal)
      if (controller.signal.aborted) return
      const valid = matchesQualityReceipt(command, result)
      if (!valid) throw new Error('原操作回执尚未核对完整，请继续保留本次内容。')
      commandChanged(null); setRecovering(false); setCommandNotice('原操作已保存，请查看最新资料。'); options.reload()
      if (command.kind === 'REPORT' && typeof result.report_id === 'string') setReportId(result.report_id)
    } catch (reason) { if (!controller.signal.aborted) setCommandError(farmError(reason)) }
    finally { if (!controller.signal.aborted) setChecking(false) }
  }
  function selectReport(id: string) { setReportId(id); const url = new URL(window.location.href); if (id) url.searchParams.set('quality-report', id); else url.searchParams.delete('quality-report'); window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash) }
  function evidence(item: QualityEvidence) {
    const historical = item.path && /^\/lab-documents\/([A-Za-z0-9_-]+)\/versions\/([1-9]\d*)$/.exec(item.path)
    if (!item.can_open || !item.path || !(historical || /^\/(?:records|photos)\/[A-Za-z0-9_-]+$/.test(item.path)) || historical && item.source_version !== Number(historical[2])) { setSourceError('原始依据暂不能打开，请重新读取报告。'); return }
    setSourceError(''); if (historical) setHistoricalLab({ id: historical[1], version: Number(historical[2]) }); else onSource(item.path, item.label)
  }
  return <><QualityReadStatus {...options} />{commandNotice && <p role="status" className="quality-note">{commandNotice}</p>}{recovering && command && <AssetDialog title="核对原操作" closeDisabled onClose={() => {}}><section className="quality-workspace quality-warning" aria-label="待确认的原操作"><p role="status">原操作和输入已保留。权限已刷新，仅核对原操作结果，不会重新提交。</p><button className="secondary" type="button" disabled={checking || !canConfirm} onClick={() => { void confirmCommand() }}>{checking ? '正在核对…' : '核对原操作结果'}</button><button type="button" className="secondary" disabled={checking} onClick={options.reload}>重新读取权限</button>{!canConfirm && <p className="quality-note">请先恢复本次操作权限，再核对回执。</p>}{commandError && <p role="alert">{commandError} 原操作仍保留。</p>}</section></AssetDialog>}{sourceError && <p role="alert" className="form-error">{sourceError}</p>}{shownOptions && !recovering && <>
    {visited.has('reports') && available('reports') && <div hidden={view !== 'reports'}><div hidden={Boolean(shownOptions.permissions.can_read && reportId)}><QualityReportCenter active={view === 'reports' && !Boolean(shownOptions.permissions.can_read && reportId)} client={client} company={company} options={shownOptions} onOpen={selectReport} onPendingChange={reportPending} onCommandChange={commandChanged} /></div>{shownOptions.permissions.can_read && reportId && <QualityReportDetail active={view === 'reports'} key={company + reportId} client={client} company={company} reportId={reportId} onBack={() => selectReport('')} onEvidence={evidence} />}</div>}
    {visited.has('labDocuments') && (available('labDocuments') || pending.labDocuments) && <div hidden={view !== 'labDocuments'}><QualityLabDocuments client={client} company={company} userId={userId} options={shownOptions} onPendingChange={labPending} onCommandChange={commandChanged} onRefreshAccess={options.reload} /></div>}
    {visited.has('reportStandards') && available('reportStandards') && <div hidden={view !== 'reportStandards'}><QualityReportStandards client={client} company={company} options={shownOptions} onPendingChange={standardPending} onCommandChange={commandChanged} /></div>}
    {historicalLab && <QualityLabHistorical client={client} company={company} documentId={historicalLab.id} version={historicalLab.version} onClose={() => setHistoricalLab(null)} />}
    {!available(view) && <p role="status">当前没有此功能的权限。</p>}
  </>}</>
}
