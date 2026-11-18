import { useEffect, useRef, useState } from 'react'
import { usePondApi } from './AdminPondContext'
import { AssetDialog } from './AssetWorkspace'
import { fileBase64 } from './SensorDocumentUploader'
import { timeZoneLabel } from './timeZoneLabel'

export type CalibrationTarget = { gatewayId: string; channelId: string; title: string }
type Entry = {
  calibration_id: string; version: number; source_type: string; outcome: string
  performed_by: string; performed_at: string; due_at: string | null
  notes: string; has_evidence: boolean; created_at: string
}
type Context = {
  gateway_id: string; channel_id: string; unit_id: string; version: number
  binding: Record<string, unknown>; binding_revision: number; state: string; water_quality: boolean
  items: Entry[]; has_more: boolean
}
export const channelCalibrationStates: Record<string, string> = { VERIFIED: '校准有效', UNVERIFIED: '尚无人工校准记录', REJECTED: '校准未通过', EXPIRED: '校准已到期', POSITION_CHANGED: '位置或探头已变化，需重新核对', NOT_READY: '采集绑定待确认' }
const sources: Record<string, string> = { FACTORY: '厂家出厂校准', FIELD: '现场校准', LAB: '机构校准' }
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })

export function ChannelCalibrationDialog({ target, canWrite, onClose, onSaved }: {
  target: CalibrationTarget; canWrite: boolean; onClose: () => void; onSaved: () => void
}) {
  const api = usePondApi()
  const path = '/gateways/' + encodeURIComponent(target.gatewayId) + '/channel-calibrations/' + encodeURIComponent(target.channelId)
  const [context, setContext] = useState<Context | null>(null)
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [uncertain, setUncertain] = useState(false)
  const [source, setSource] = useState('FACTORY'), [outcome, setOutcome] = useState('')
  const [operator, setOperator] = useState(''), [performedAt, setPerformedAt] = useState('')
  const [dueAt, setDueAt] = useState(''), [noExpiry, setNoExpiry] = useState(false)
  const [notes, setNotes] = useState(''), [file, setFile] = useState<File | null>(null)
  const [refresh, setRefresh] = useState(0)
  const alive = useRef(true), lock = useRef(false)
  const pending = useRef<{ body: Record<string, unknown>; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    let active = true
    setLoading(true)
    api.read<Context>(path + (canWrite ? '?editing=true' : '')).then(value => {
      if (!active) return
      if (value.gateway_id !== target.gatewayId || value.channel_id !== target.channelId || !Array.isArray(value.items)) throw new Error('资料未完整读取')
      setContext(value); setError('')
    }).catch(() => { if (active) { setContext(null); setError('校准资料暂不可读取，请核对当前塘口和探头是否已接通。') } })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [path, refresh, canWrite])
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!canWrite || !context || loading || lock.current) return
    setError(''); setNotice('')
    if (!pending.current) {
      const start = new Date(performedAt).getTime(), end = noExpiry ? null : new Date(dueAt).getTime()
      if (start > Date.now()) { setError('校准时间不能晚于当前时间。'); return }
      if (end !== null && Number.isFinite(end) && end <= start) { setError('有效期必须晚于校准时间。'); return }
      if (!operator.trim() || !notes.trim() || !outcome || !Number.isFinite(start) || end !== null && !Number.isFinite(end)) {
        setError('请核对校准人员、时间、结果和有效期。'); return
      }
      if (file && file.size > 8 * 1024 * 1024) { setError('原件最多8兆字节。'); return }
      lock.current = true; setBusy(true)
      try {
        const original = file ? { filename: file.name, content_base64: await fileBase64(file) } : null
        api.assert(true)
        pending.current = { key: crypto.randomUUID(), body: {
          expected_version: context.version, binding: context.binding, binding_revision: context.binding_revision,
          source_type: source, outcome, performed_by: operator.trim(), performed_at: new Date(start).toISOString(),
          due_at: end === null ? null : new Date(end).toISOString(), notes: notes.trim(), evidence_file: original,
        } }
      } catch { lock.current = false; setBusy(false); setError('原件读取失败，请重新选择图片。'); return }
    }
    lock.current = true; setBusy(true)
    try {
      const result = await api.mutate<{ record: Entry }>(path, 'POST', pending.current.body, { idempotencyKey: pending.current.key })
      if (!result.record?.calibration_id || result.record.version !== Number(pending.current.body.expected_version) + 1) throw new Error('保存结果待核对')
      if (!alive.current) return
      pending.current = null; setUncertain(false); setNotice('校准记录已生效'); setRefresh(value => value + 1); onSaved()
    } catch (reason) {
      if (!alive.current) return
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      const rejected = ['VERSION_CONFLICT', 'CALIBRATION_BINDING_CHANGED', 'CALIBRATION_EVIDENCE_INVALID', 'VALIDATION_FAILED', 'ROLE_FORBIDDEN', 'SCOPE_FORBIDDEN', 'RESOURCE_NOT_FOUND'].includes(code)
      if (rejected) pending.current = null
      setUncertain(!rejected)
      setError(code === 'VERSION_CONFLICT' ? '记录已有更新。请刷新，核对后再保存。' : code === 'CALIBRATION_BINDING_CHANGED'
        ? '探头归属或配置已变化。请刷新核对。' : rejected ? '资料或权限需要核对，请检查后重试。' : '保存结果尚未确认，请继续本次保存。')
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  return <AssetDialog title={target.title + ' · 校准记录'} onClose={onClose} closeDisabled={busy || uncertain}>
    {loading && <p role="status">正在读取…</p>}
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    <div className="page-actions"><strong>{context ? channelCalibrationStates[context.state] || '状态待核对' : '状态待核对'}</strong><button type="button" className="secondary" disabled={loading || busy || uncertain} onClick={() => setRefresh(value => value + 1)}>刷新记录</button></div>
    {context?.state === 'REJECTED' && <p className="boundary-note">最近一次校准未通过，请检查探头。数据异常会单独提醒。</p>}
    {notice && canWrite && <button type="button" className="secondary" onClick={() => { setNotice(''); setOutcome(''); setPerformedAt(''); setDueAt(''); setNoExpiry(false); setOperator(''); setNotes(''); setFile(null) }}>登记新记录</button>}
    {canWrite && context && !notice && <form onSubmit={save}><fieldset className="asset-fields" disabled={busy || uncertain || loading}>
      <div className="mutation-grid">
        <label>资料来源<select value={source} onChange={e => setSource(e.target.value)}>{Object.entries(sources).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        <label>校准人员或机构<input required maxLength={256} value={operator} onChange={e => setOperator(e.target.value)} /></label>
        <label>校准时间<input required type="datetime-local" value={performedAt} onChange={e => setPerformedAt(e.target.value)} /></label>
        <label>校准结果<select required value={outcome} onChange={e => setOutcome(e.target.value)}><option value="">请选择</option><option value="PASS">通过</option><option value="FAIL">未通过</option></select></label>
        <label>有效期至<input type="datetime-local" required={!noExpiry} disabled={noExpiry} value={dueAt} onChange={e => setDueAt(e.target.value)} /></label>
        <label><input type="checkbox" checked={noExpiry} onChange={e => setNoExpiry(e.target.checked)} />资料未注明有效期</label>
      </div>
      <label>结果说明<textarea required maxLength={2000} value={notes} onChange={e => setNotes(e.target.value)} placeholder="填写原件结论或现场校准结果" /></label>
      <label>原件（选填）<input type="file" accept="application/pdf,image/png,image/jpeg" onChange={e => setFile(e.target.files?.[0] ?? null)} /></label>
      <p className="help">时间按{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}填写</p>
    </fieldset><button className="primary" type="submit" disabled={busy || loading}>{busy ? '正在保存…' : uncertain ? '继续本次保存' : '保存并生效'}</button></form>}
    {context && <details className="farm-audit"><summary>历史记录（{context.items.length}{context.has_more ? '+' : ''}）</summary>{context.items.map(entry =>
      <article className="item" key={entry.calibration_id}><strong>第{entry.version}版 · {entry.outcome === 'PASS' ? '通过' : '未通过'}</strong><p>{sources[entry.source_type]} · {entry.performed_by}</p><p>{date(entry.performed_at)} · {entry.due_at ? '有效至 ' + date(entry.due_at) : '有效期未注明'}</p><p>{entry.notes}</p>
        {entry.has_evidence && <a href={'/api/iot/admin/v1' + path + '/' + entry.calibration_id + '/evidence?unit_id=' + encodeURIComponent(api.context!.unit!.unit_id) + (canWrite ? '&editing=true' : '')} download>下载原件</a>}
      </article>)}</details>}
  </AssetDialog>
}
