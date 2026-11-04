import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'
import type { FarmBootstrap } from './farmTypes'

type Props = { client: FarmClient; company: string; userId: string; record: { record_id: string; revision: number; review_status: string }; allowed: boolean; onSaved?: (result: Record<string, unknown>) => void; onRefresh?: () => void; onPendingChange?: (pending: boolean) => void }

export default function FarmRecordReview(props: Props) {
  return <RecordReview key={props.company + ':' + props.userId + ':' + props.record.record_id + ':' + props.record.revision + ':' + props.record.review_status} {...props} />
}

function RecordReview({ client, company, userId, record, allowed, onSaved, onRefresh, onPendingChange }: Props) {
  const [decision, setDecision] = useState(''), [note, setNote] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false)
  const [access, setAccess] = useState(allowed), [checking, setChecking] = useState(false)
  const [blocked, setBlocked] = useState(false), [complete, setComplete] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const pending = useRef<Record<string, unknown> | null>(null), lock = useRef(false), alive = useRef(true), callback = useRef(onPendingChange)
  const authority = useRef(0), lastAllowed = useRef(allowed)
  if (lastAllowed.current !== allowed) { lastAllowed.current = allowed; authority.current++ }
  callback.current = onPendingChange
  useEffect(() => { alive.current = true; return () => { alive.current = false; callback.current?.(false) } }, [])
  useEffect(() => { setAccess(allowed) }, [allowed])
  useEffect(() => { callback.current?.(busy || uncertain || !complete && Boolean(decision || note)) }, [busy, uncertain, complete, decision, note])
  const eligible = record.review_status === 'PENDING' && Number.isSafeInteger(record.revision) && record.revision >= 1, available = eligible && access
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!available || lock.current || blocked || complete || checking) return
    if (!pending.current && !['VERIFIED', 'NEEDS_CORRECTION'].includes(decision)) { setError('请选择复核结论。'); return }
    const body = pending.current ?? { client_command_id: crypto.randomUUID(), revision: record.revision, decision, note }
    const permission = authority.current
    pending.current = body; lock.current = true; setBusy(true); setError(''); setNotice('')
    try {
      const result = await client.request<Record<string, unknown>>(client.organizationPath(company, `/records/${encodeURIComponent(record.record_id)}/reviews`), 'POST', body)
      if (!alive.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，复核结果待核对；内容和原操作已保留。'); return }
      if (!result || result.record_id !== record.record_id || result.revision !== body.revision || result.review_status !== body.decision || typeof result.review_id !== 'string' || !result.review_id) throw new FarmRequestError('RESPONSE_INVALID', '复核结果尚未确认，请用原操作重试。')
      pending.current = null; setUncertain(false); setComplete(true); setNotice(body.decision === 'VERIFIED' ? '已复核无误。' : '已标记需更正，原记录仍保留。'); onSaved?.(result)
    } catch (failure) {
      if (!alive.current) return
      if (permission !== authority.current) { setUncertain(true); setError('权限已变化，复核结果待核对；内容和原操作已保留。'); return }
      const code = failure && typeof failure === 'object' && 'reasonCode' in failure ? String(failure.reasonCode) : ''
      const status = failure && typeof failure === 'object' && 'status' in failure ? Number(failure.status) : 0
      const denied = [401, 403].includes(status) || /FORBIDDEN|^AUTH_|HTTP_(?:401|403)/.test(code)
      const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code)
      setError(farmError(failure)); setUncertain(unknown)
      if (denied) { authority.current++; setAccess(false) }
      if (!unknown) { if (!denied) pending.current = null; setBlocked(code === 'VERSION_CONFLICT') }
    } finally { lock.current = false; if (alive.current) setBusy(false) }
  }
  async function refreshAccess() {
    if (busy || checking) return
    const permission = authority.current; setChecking(true); setError('')
    try {
      const bootstrap = await client.request<FarmBootstrap>(client.organizationPath(company, '/bootstrap'))
      if (!alive.current || permission !== authority.current) return
      if (bootstrap.organization?.organization_id !== company || bootstrap.member?.user_id !== userId) throw new Error('登录身份已变化，请恢复原账号后核对本次复核。')
      if (bootstrap.organization?.organization_id !== company || !Array.isArray(bootstrap.member?.permissions) || typeof bootstrap.member.is_reviewer !== 'boolean') throw new Error('复核权限尚未完整读取，请重试。')
      const granted = Boolean((bootstrap.member.is_reviewer || bootstrap.member.is_company_permission_owner) && bootstrap.member.permissions.includes('records.review')); authority.current++; setAccess(granted)
      if (!granted) setError('当前账号没有事后复核权限，原内容已保留。')
    } catch (failure) { if (alive.current && permission === authority.current) setError(farmError(failure)) }
    finally { if (alive.current) setChecking(false) }
  }
  if (!eligible || !access && !decision && !note && !uncertain && !busy) return null
  return <section className="farm-section" aria-label="事后复核"><form onSubmit={event => { void submit(event) }}>
    {!access && <div className="farm-actions"><p role="status">当前没有事后复核权限，原内容已保留。</p><button className="secondary" type="button" disabled={busy || checking} onClick={() => { void refreshAccess() }}>{checking ? '正在读取权限…' : '重新读取复核权限'}</button></div>}
    <fieldset className="farm-form-grid" disabled={!access || busy || uncertain || blocked || complete || checking}>
      <label>复核结论<select aria-label="复核结论" required value={decision} onChange={event => { if (!available || busy || uncertain || blocked || complete || checking) return; pending.current = null; setDecision(event.target.value); setError('') }}><option value="">请选择结论</option><option value="VERIFIED">复核无误</option><option value="NEEDS_CORRECTION">需更正</option></select></label>
      <label>复核备注<textarea aria-label="复核备注" maxLength={2000} rows={3} value={note} onChange={event => { if (!available || busy || uncertain || blocked || complete || checking) return; pending.current = null; setNote(event.target.value); setError('') }} /></label>
    </fieldset>
    <div className="farm-actions"><button className="primary" type="submit" disabled={!access || busy || blocked || complete || checking}>{busy ? '正在复核…' : uncertain ? '用原操作重试复核' : '提交事后复核'}</button>{!complete && <button className="secondary" type="button" disabled={busy || uncertain || checking} onClick={() => { setDecision(''); setNote(''); pending.current = null; setError('') }}>清空复核内容</button>}{blocked && onRefresh && <button className="secondary" type="button" onClick={onRefresh}>重新读取记录</button>}</div>
    {uncertain && <p role="status">复核结果尚未确认，结论和内容已锁定，请用原操作重试。</p>}
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status">{notice}</p>}
  </form></section>
}
