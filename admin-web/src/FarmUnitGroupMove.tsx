import { useEffect, useRef, useState } from 'react'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'

type Unit = { unit_id: string; station_id: string; group_id: string; name: string; version: number }
type Group = { group_id: string; station_id: string; name: string; status?: string }
type Result = { unit: Unit; change: { from_group_id: string; to_group_id: string } }

export default function FarmUnitGroupMove({ client, company, unit, groups, allowed, onMoved, onRefresh, onPendingChange }: {
  client: FarmClient; company: string; unit: Unit; groups: Group[]; allowed: boolean;
  onMoved?: () => void; onRefresh?: () => void; onPendingChange?: (pending: boolean) => void
}) {
  const [group, setGroup] = useState(''), [reason, setReason] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [conflict, setConflict] = useState(false), [complete, setComplete] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const pendingCallback = useRef(onPendingChange); pendingCallback.current = onPendingChange
  useEffect(() => { pendingCallback.current?.(busy || uncertain || !complete && Boolean(group || reason)) }, [busy, uncertain, complete, group, reason])
  useEffect(() => () => { pendingCallback.current?.(false) }, [])
  const scope = `${company}:${unit.unit_id}:${unit.version}:${allowed}`, currentScope = useRef(scope), lock = useRef(false), epoch = useRef(0), command = useRef<Record<string, unknown> | null>(null)
  currentScope.current = scope
  useEffect(() => { epoch.current += 1; setGroup(''); setReason(''); setBusy(false); setUncertain(false); setConflict(false); setComplete(false); setError(''); setNotice(''); command.current = null; lock.current = false; return () => { epoch.current += 1 } }, [scope])
  if (!allowed) return null
  const targets = groups.filter(item => item.station_id === unit.station_id && item.group_id !== unit.group_id)
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (lock.current || conflict || complete || !allowed) return
    const captured = scope, ticket = epoch.current
    if (!command.current && (!targets.some(item => item.group_id === group) || !reason.trim())) { setError('请选择同基地目标管理组，并填写调整原因。'); return }
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      command.current ??= { client_command_id: crypto.randomUUID(), expected_version: unit.version, group_id: group, reason: reason.trim() }
      const result = await client.request<Result>(client.organizationPath(company, `/units/${encodeURIComponent(unit.unit_id)}/group-moves`), 'POST', command.current)
      if (currentScope.current !== captured || epoch.current !== ticket) return
      if (!result?.unit || result.unit.unit_id !== unit.unit_id || result.unit.station_id !== unit.station_id || result.unit.group_id !== group || result.unit.version !== unit.version + 1 || result.change?.from_group_id !== unit.group_id || result.change?.to_group_id !== group) throw new FarmRequestError('RESPONSE_INVALID', '调整回执尚未确认，请用原操作重试。')
      setUncertain(false); setComplete(true); setNotice('所属管理组已调整。'); command.current = null; onMoved?.()
    } catch (failure) {
      if (currentScope.current !== captured || epoch.current !== ticket) return
      setError(farmError(failure))
      const code = failure && typeof failure === 'object' && 'reasonCode' in failure ? String(failure.reasonCode) : ''
      const status = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_[25]|RETRYABLE|RESPONSE_INVALID/.test(code)
      setUncertain(unknown); setConflict(!unknown && code === 'VERSION_CONFLICT')
      if (!unknown) command.current = null
    } finally { if (currentScope.current === captured && epoch.current === ticket) { lock.current = false; setBusy(false) } }
  }
  return <section className="farm-section" aria-label="调整所属管理组"><h3>调整所属管理组</h3><form onSubmit={event => { void submit(event) }}><fieldset disabled={busy || uncertain || conflict || complete}><legend>{unit.name}</legend><label>目标管理组<select aria-label="目标管理组" value={group} onChange={event => setGroup(event.target.value)}><option value="">请选择同基地管理组</option>{targets.map(item => <option key={item.group_id} value={item.group_id}>{item.name}{item.status === 'INACTIVE' ? '（停用）' : ''}</option>)}</select></label><label>调整原因<textarea aria-label="调整原因" value={reason} maxLength={2000} onChange={event => setReason(event.target.value)} /></label></fieldset><p>历史记录保留原组，查看权限按当前塘授权。</p><div className="farm-actions"><button className="primary" type="submit" disabled={busy || conflict || complete || !targets.length}>{busy ? '正在调整…' : uncertain ? '用原操作重试调整' : '确认调整管理组'}</button>{onRefresh && <button className="secondary" type="button" disabled={busy || uncertain} onClick={onRefresh}>重新读取单元</button>}</div></form>{!targets.length && <p>暂无可调整的同基地管理组。</p>}{notice && <p role="status">{notice}</p>}{uncertain && <p role="status">结果尚未确认，请用原操作重试。</p>}{error && <p role="alert" className="form-error">{error}</p>}</section>
}
