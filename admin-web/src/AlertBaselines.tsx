import { useEffect, useRef, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import { FarmClient, FarmRequestError, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import { invalidateAlertAccess, type RuleMetricOption } from './alertRuleCenterTypes'
import { pondAlertTime } from './pondAlertTypes'

interface Baseline { baseline_id: string; version: number; unit_id: string; metric_code: number; point_id?: string; value: string; unit: string; status: string; provenance: string; valid_from: string; valid_until: string; created_at: string }
interface Baselines { items: Baseline[]; metric_options: RuleMetricOption[]; permissions: Record<string, boolean>; unit_options?: FarmResource[] }
const str = (value: unknown) => typeof value === 'string' ? value : ''
const unitLabel = (unit?: FarmResource) => (str(unit?.base_name).trim() || '基地待核对') + ' · ' + (str(unit?.name).trim() || '塘口待核对')
const localTime = (value: string) => { const time = new Date(value); return Number.isFinite(time.getTime()) ? new Date(time.getTime() - time.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '' }
export default function AlertBaselines({ client, company, units, canEdit, canConfirm }: { client: FarmClient; company: string; units: FarmResource[]; canEdit: boolean; canConfirm: boolean }) {
  const [revision, setRevision] = useState(0), [data, setData] = useState<Baselines | null>(null), [error, setError] = useState(''), [loading, setLoading] = useState(false), [editor, setEditor] = useState<Baseline | 'new' | null>(null), [confirm, setConfirm] = useState<Baseline | null>(null)
  useEffect(() => {
    const controller = new AbortController(); setData(null); setError(''); setLoading(true)
    void client.request<Baselines>(client.organizationPath(company, '/alert-baselines'), 'GET', undefined, controller.signal).then(value => { if (controller.signal.aborted) return; if (!value || !Array.isArray(value.items) || !Array.isArray(value.metric_options) || !value.items.every(row => typeof row.baseline_id === 'string' && Number.isInteger(row.version))) throw new Error('基线资料未完整读取，请重新读取。'); setData(value) }).catch(reason => { if (!controller.signal.aborted) { invalidateAlertAccess(reason); setError(farmError(reason)) } }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [client, company, revision])
  const changed = () => { setEditor(null); setConfirm(null); setRevision(value => value + 1) }
  return <><header className="alert-page-header"><h2>人工基线</h2>{canEdit && data && <button type="button" className="primary" onClick={() => setEditor('new')}>新增基线候选</button>}</header>{loading && <p role="status">正在读取基线…</p>}{error && <p className="alert-message" role="alert">{error}<button type="button" onClick={() => setRevision(value => value + 1)}>重新读取</button></p>}<ul className="alert-list">{data?.items.map(row => <li key={row.baseline_id}><div className="alert-row-head"><h3>{unitLabel((data.unit_options ?? units).find(unit => unit.unit_id === row.unit_id))} · {str(data.metric_options.find(metric => metric.code === row.metric_code)?.label).trim() || '指标待核对'}</h3><span className={'alert-state' + (row.status === 'CONFIRMED' ? '' : ' alert-state--warning')}>{row.status === 'CONFIRMED' ? '已确认' : '待确认'}</span></div><p><strong>{row.value}</strong> {row.unit} · 第 {row.version} 版</p><div className="alert-inline-facts"><span>{pondAlertTime(row.valid_from)} 至 {pondAlertTime(row.valid_until)}</span></div><p>{row.provenance}</p><div className="alert-row-actions">{canEdit && <button type="button" className="secondary" onClick={() => setEditor(row)}>建立新候选版本</button>}{canConfirm && row.status === 'CANDIDATE' && <button type="button" className="secondary" onClick={() => setConfirm(row)}>确认此基线</button>}</div></li>)}</ul>{data && !data.items.length && <p className="alert-empty">当前没有可见基线。规则引用确认后的固定版本。</p>}{editor && data && <BaselineEditor client={client} company={company} units={data.unit_options ?? units} metrics={data.metric_options} baseline={editor === 'new' ? null : editor} onClose={() => setEditor(null)} onSaved={changed} />}{confirm && <BaselineEditor client={client} company={company} units={data?.unit_options ?? units} metrics={data?.metric_options ?? []} baseline={confirm} confirming onClose={() => setConfirm(null)} onSaved={changed} />}</>
}
function BaselineEditor({ client, company, units, metrics, baseline, confirming = false, onClose, onSaved }: { client: FarmClient; company: string; units: FarmResource[]; metrics: RuleMetricOption[]; baseline: Baseline | null; confirming?: boolean; onClose: () => void; onSaved: () => void }) {
  const [unitId, setUnitId] = useState(baseline?.unit_id ?? ''), [metric, setMetric] = useState(baseline ? String(baseline.metric_code) : ''), [value, setValue] = useState(baseline?.value ?? ''), [provenance, setProvenance] = useState(baseline?.provenance ?? ''), [start, setStart] = useState(baseline ? localTime(baseline.valid_from) : ''), [end, setEnd] = useState(baseline ? localTime(baseline.valid_until) : ''), [reason, setReason] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState(''), [uncertain, setUncertain] = useState(false), [blocked, setBlocked] = useState(false)
  const pending = useRef<FarmResource | null>(null), alive = useRef(true), lock = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  async function save() {
    if (lock.current || blocked) return
    lock.current = true; setBusy(true); setError('')
    try {
      let body = pending.current
      if (!body) {
        if (confirming) body = { client_command_id: crypto.randomUUID(), expected_version: baseline!.version, reason }
        else {
          if (!unitId || !metric || !value.trim() || !provenance.trim() || !start || !end || !Number.isFinite(Date.parse(start)) || !Number.isFinite(Date.parse(end)) || Date.parse(start) >= Date.parse(end)) throw new Error('请填写塘口、指标、人工数值、依据和有效时间。')
          body = { client_command_id: crypto.randomUUID(), ...(baseline ? { expected_version: baseline.version } : {}), unit_id: unitId, metric_code: Number(metric), ...(baseline?.point_id ? { point_id: baseline.point_id } : {}), value, unit: metrics.find(row => row.code === Number(metric))?.unit ?? '', provenance, valid_from: new Date(start).toISOString(), valid_until: new Date(end).toISOString(), reason }
        }
        pending.current = body
      }
      const suffix = '/alert-baselines' + (baseline ? '/' + encodeURIComponent(baseline.baseline_id) : '') + (confirming ? '/confirm' : '')
      const result = await client.request<Baseline>(client.organizationPath(company, suffix), baseline && !confirming ? 'PUT' : 'POST', body)
      if (!alive.current) return
      if (!result || typeof result.baseline_id !== 'string' || result.version !== (baseline?.version ?? 0) + 1 || confirming && result.status !== 'CONFIRMED') throw new FarmRequestError('RESPONSE_INVALID', '基线保存回执未确认，请用原操作重试。')
      onSaved()
    } catch (caught) { if (alive.current) { if (invalidateAlertAccess(caught)) return; const code = caught && typeof caught === 'object' && 'reasonCode' in caught ? String(caught.reasonCode) : ''; setError(farmError(caught)); setUncertain(Boolean(pending.current) && /NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)); setBlocked(/VERSION_CONFLICT|AUTH|FORBIDDEN|SCOPE/.test(code)); if (!/NETWORK|HTTP_5|RETRYABLE|RESPONSE_INVALID/.test(code)) pending.current = null } }
    finally { if (alive.current) { lock.current = false; setBusy(false) } }
  }
  return <AssetDialog title={confirming ? '确认人工基线' : '基线候选'} closeDisabled={busy || uncertain} onClose={() => { if (!busy && !uncertain) onClose() }}><div className="alert-rule-editor">{confirming ? <p>确认 {baseline!.value} {baseline!.unit} 为新的固定基线版本。已启用规则继续引用其原确认版本。</p> : <fieldset disabled={busy || uncertain || blocked}><div className="alert-form-grid"><label>基线塘口<select disabled={Boolean(baseline)} value={unitId} onChange={event => setUnitId(event.target.value)}><option value="">请选择</option>{units.map(unit => <option key={str(unit.unit_id)} value={str(unit.unit_id)}>{unitLabel(unit)}</option>)}</select></label><label>基线指标<select disabled={Boolean(baseline)} value={metric} onChange={event => setMetric(event.target.value)}><option value="">请选择</option>{metrics.map(row => <option key={row.code} value={row.code}>{row.label}（{row.unit}）</option>)}</select></label><label>人工基线值<input inputMode="decimal" value={value} onChange={event => setValue(event.target.value)} /></label><label>确认依据<textarea value={provenance} onChange={event => setProvenance(event.target.value)} /></label><label>有效开始<input type="datetime-local" value={start} onChange={event => setStart(event.target.value)} /></label><label>有效结束<input type="datetime-local" value={end} onChange={event => setEnd(event.target.value)} /></label></div><p>电脑时区：{Intl.DateTimeFormat().resolvedOptions().timeZone}</p></fieldset>}<label>变更原因<textarea disabled={busy || uncertain || blocked} value={reason} onChange={event => setReason(event.target.value)} /></label>{error && <p className="alert-message" role="alert">{error}</p>}{uncertain && <p role="status">结果未知，请用原操作重试。</p>}<div className="alert-editor-actions"><button type="button" className="secondary" disabled={busy || uncertain} onClick={onClose}>返回</button><button type="button" className="primary" disabled={busy || blocked} onClick={() => { void save() }}>{uncertain ? '用原操作重试' : confirming ? '确认此基线' : '保存候选'}</button></div></div></AssetDialog>
}
