import { useCallback, useEffect, useRef, useState } from 'react'
import { FarmRequestError, farmError, type FarmClient } from './api/farm'

type Settings = { enabled: boolean; version: number; can_configure: boolean; availability: 'AVAILABLE' | 'UNAVAILABLE' | 'UNKNOWN'; can_enable?: boolean; can_disable?: boolean }
type Pending = { body: { client_command_id: string; expected_version: number; enabled: boolean }; conflict: boolean }
const valid = (value: Settings) => Boolean(value && typeof value.enabled === 'boolean' && Number.isSafeInteger(value.version) && value.version >= 0 && typeof value.can_configure === 'boolean' && ['AVAILABLE', 'UNAVAILABLE', 'UNKNOWN'].includes(value.availability) && ['can_enable', 'can_disable'].every(key => value[key as keyof Settings] === undefined || typeof value[key as keyof Settings] === 'boolean'))
const validPending = (value: Pending) => Boolean(value && typeof value.conflict === 'boolean' && value.body && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.body.client_command_id) && Number.isSafeInteger(value.body.expected_version) && value.body.expected_version >= 0 && typeof value.body.enabled === 'boolean')
const code = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const status = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number(error.status) : 0

export default function LabExternalSettings({ client, company, userId, onPendingChange }: { client: FarmClient; company: string; userId: string; onPendingChange: (pending: boolean) => void }) {
  const key = 'farm:lab-external-pending:' + encodeURIComponent(userId) + ':' + encodeURIComponent(company)
  const [initial] = useState(() => {
    try { const raw = sessionStorage.getItem(key); if (!raw) return { pending: null, error: '' }; const value = JSON.parse(raw) as Pending; if (!validPending(value)) throw new Error(); return { pending: value, error: '' } }
    catch { return { pending: null, error: '本机待确认操作无法读取，请联系负责人核对。' } }
  })
  const [pending, setPending] = useState<Pending | null>(initial.pending), [storageError, setStorageError] = useState(initial.error)
  const [settings, setSettings] = useState<Settings | null>(null), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(''), [denied, setDenied] = useState(false), [sessionEnded, setSessionEnded] = useState(false)
  const [receiptMissing, setReceiptMissing] = useState(false), [savingTarget, setSavingTarget] = useState<boolean | null>(null)
  const alive = useRef(true), sequence = useRef(0), lock = useRef(false), controller = useRef<AbortController | null>(null)
  const path = client.organizationPath(company, '/lab-external-settings')
  useEffect(() => { onPendingChange(busy); return () => onPendingChange(false) }, [busy, onPendingChange])
  const read = useCallback(async () => {
    if (sessionEnded) return
    controller.current?.abort(); const abort = new AbortController(); controller.current = abort; const ticket = ++sequence.current, context = client.contextVersion?.()
    setBusy(false); setLoading(true); setMessage(''); setSettings(null)
    try {
      const value = await client.request<Settings>(path, 'GET', undefined, abort.signal)
      if (!alive.current || abort.signal.aborted || ticket !== sequence.current || client.contextVersion?.() !== context) return
      if (!valid(value)) throw new Error('图片识别设置未完整读取，请重试。')
      if (!value.can_configure) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前没有图片识别设置权限。', 403)
      setSettings(value); setDenied(false)
    } catch (error) { if (alive.current && !abort.signal.aborted && ticket === sequence.current && client.contextVersion?.() === context) {
      if ([401, 403].includes(status(error))) { setDenied(true); setSettings(null); if (status(error) === 401) setSessionEnded(true) }
      setMessage(farmError(error))
    } }
    finally { if (alive.current && ticket === sequence.current) setLoading(false) }
  }, [client, path, sessionEnded])
  useEffect(() => {
    alive.current = true; void read()
    const permissionsChanged = () => { void read() }
    const endSession = () => { sequence.current++; controller.current?.abort(); setSessionEnded(true); setDenied(true); setSettings(null); setBusy(false); setLoading(false); setMessage('登录状态已变化，原操作仍保留。') }
    window.addEventListener('huahai-permissions-changed', permissionsChanged); window.addEventListener('huahai-admin-session-ended', endSession)
    return () => { alive.current = false; sequence.current++; controller.current?.abort(); window.removeEventListener('huahai-permissions-changed', permissionsChanged); window.removeEventListener('huahai-admin-session-ended', endSession) }
  }, [read])
  async function checkReceipt() {
    if (sessionEnded || denied || lock.current || !settings?.can_configure || storageError || !pending || pending.conflict) return
    lock.current = true; setBusy(true); setMessage(''); const abort = new AbortController(); controller.current = abort
    const ticket = ++sequence.current, context = client.contextVersion?.(), active = () => alive.current && !abort.signal.aborted && ticket === sequence.current && client.contextVersion?.() === context
    try {
      const access = await client.request<Settings>(path, 'GET', undefined, abort.signal)
      if (!active()) return
      if (!valid(access) || !access.can_configure) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前没有图片识别设置权限。', 403)
      const result = await client.request<Settings & { receipt_id?: string; replayed?: boolean }>(client.organizationPath(company, '/lab-external-settings/receipts/' + encodeURIComponent(pending.body.client_command_id)), 'GET', undefined, abort.signal)
      if (!active()) return
      if (!valid(result) || result.enabled !== pending.body.enabled || result.version !== pending.body.expected_version + 1 || typeof result.receipt_id !== 'string' || typeof result.replayed !== 'boolean') throw new FarmRequestError('RESPONSE_INVALID', '原操作结果未完整确认。')
      try { sessionStorage.removeItem(key) } catch { setStorageError('本机状态无法更新，原操作已保留，请联系负责人核对。'); return }
      setPending(null); setReceiptMissing(false); void read()
    } catch (error) {
      if (!active()) return
      if ([401, 403].includes(status(error))) { setDenied(true); setSettings(null); if (status(error) === 401) setSessionEnded(true) }
      const missing = status(error) === 404 && code(error) === 'RESOURCE_NOT_FOUND'
      setReceiptMissing(missing); setMessage(missing ? '尚未查到原操作结果，原操作已保留。' : farmError(error) + ' 原操作已保留。')
    } finally { lock.current = false; if (alive.current && ticket === sequence.current) setBusy(false) }
  }
  async function change(enabled: boolean, original?: Pending) {
    if (sessionEnded || denied || lock.current || storageError || original?.conflict) return
    lock.current = true; setBusy(true); setMessage(''); setReceiptMissing(false)
    const abort = new AbortController(); controller.current = abort
    const ticket = ++sequence.current, context = client.contextVersion?.(), current = () => alive.current && ticket === sequence.current && client.contextVersion?.() === context
    let operation = original
    const timer = window.setTimeout(() => abort.abort(), 15000)
    function completed(result: Settings & { receipt_id?: string; replayed?: boolean }) {
      if (!operation || !valid(result) || result.enabled !== operation.body.enabled || result.version !== operation.body.expected_version + 1 || typeof result.receipt_id !== 'string' || typeof result.replayed !== 'boolean') throw new FarmRequestError('RESPONSE_INVALID', '本次设置结果尚未完整确认。')
      try { sessionStorage.removeItem(key) } catch { setStorageError('设置已保存，本机状态无法更新，请核对原操作。'); return }
      setPending(null); setSavingTarget(null); void read()
    }
    try {
      const access = await client.request<Settings>(path, 'GET', undefined, abort.signal)
      if (!current() || abort.signal.aborted) return
      if (!valid(access) || !access.can_configure) throw new FarmRequestError('SCOPE_FORBIDDEN', '当前没有图片识别设置权限。', 403)
      setSettings(access)
      if (original) {
        try {
          const result = await client.request<Settings & { receipt_id?: string; replayed?: boolean }>(client.organizationPath(company, '/lab-external-settings/receipts/' + encodeURIComponent(original.body.client_command_id)), 'GET', undefined, abort.signal)
          if (current() && !abort.signal.aborted) completed(result)
          return
        } catch (error) { if (!(status(error) === 404 && code(error) === 'RESOURCE_NOT_FOUND')) throw error }
      } else if (access.enabled === enabled) { setMessage(enabled ? '当前已开启。' : '当前已关闭。'); return }
      if (!current() || abort.signal.aborted) return
      if ((enabled ? access.can_enable : access.can_disable) !== true) throw new FarmRequestError('DEPENDENCY_NOT_READY', enabled ? '识别服务暂不可用，请稍后再开启。' : '识别服务尚未接通，暂不能修改。', 503)
      operation = original || { body: { client_command_id: crypto.randomUUID(), expected_version: access.version, enabled }, conflict: false }
      try { sessionStorage.setItem(key, JSON.stringify(operation)) } catch { setStorageError('本机无法保存本次设置，未提交。'); return }
      setPending(operation); setSavingTarget(enabled)
      const result = await client.request<Settings & { receipt_id?: string; replayed?: boolean }>(path, 'POST', operation.body, abort.signal)
      if (current() && !abort.signal.aborted) completed(result)
    } catch (error) {
      if (!current()) return
      if ([401, 403].includes(status(error))) { setDenied(true); setSettings(null); if (status(error) === 401) setSessionEnded(true) }
      if (operation && status(error) === 409 && ['VERSION_CONFLICT', 'COMMAND_PAYLOAD_CONFLICT'].includes(code(error))) {
        const rejected = { ...operation, conflict: true }
        try { sessionStorage.setItem(key, JSON.stringify(rejected)); setPending(rejected) } catch { setStorageError('本机状态无法更新，请保留当前页面核对。') }
      }
      setMessage(abort.signal.aborted ? (operation ? '设置结果尚未确认，请核对原操作。' : '读取设置超时，请重试。') : farmError(error) + (operation ? ' 原操作已保留。' : ''))
    } finally { window.clearTimeout(timer); lock.current = false; if (current()) { setBusy(false); setSavingTarget(null) } }
  }
  function archiveConflict() {
    if (!pending?.conflict || busy || denied || sessionEnded || storageError) return
    try { const historyKey = key + ':rejected:' + pending.body.client_command_id, value = JSON.stringify(pending), previous = sessionStorage.getItem(historyKey); if (previous && previous !== value) throw new Error(); sessionStorage.setItem(historyKey, value); sessionStorage.removeItem(key); setPending(null); setReceiptMissing(false); void read() }
    catch { setStorageError('本机记录无法保存，请保留当前页面核对。') }
  }
  const label = settings ? (settings.enabled ? '当前设置：开启' : '当前设置：关闭') : ''
  return <section className="quality-workspace" aria-label="图片识别设置"><header><strong>图片识别设置</strong>{settings && <strong>{label}</strong>}</header>
    {settings && settings.can_disable === undefined && <p className="quality-warning" role="status">识别服务尚未接通。</p>}
    {settings?.can_disable === true && settings.availability !== 'AVAILABLE' && <p className="quality-warning" role="status">识别服务暂不可用，未发送的资料继续等待。</p>}
    {savingTarget !== null && <p role="status">{savingTarget ? '正在开启…' : '正在关闭，等待当前识别结束…'}</p>}
    {loading && <p role="status">正在读取设置…</p>}{message && <p role="alert" className="quality-warning">{message}</p>}{storageError && <p role="alert" className="quality-warning">{storageError}</p>}
    {pending && <div className="quality-actions"><span>{pending.conflict ? '本次设置与最新版本冲突' : '本次操作待核对'}</span>{!pending.conflict && <button className="secondary" type="button" disabled={busy || loading || sessionEnded || denied || !settings?.can_configure || Boolean(storageError)} onClick={() => { void checkReceipt() }}>核对原操作结果</button>}{receiptMissing && !pending.conflict && <button className="primary" type="button" disabled={busy || loading || sessionEnded || denied || Boolean(storageError)} onClick={() => { void change(pending.body.enabled, pending) }}>继续本次设置</button>}{pending.conflict && <button className="secondary" type="button" disabled={busy || loading || sessionEnded || denied || Boolean(storageError)} onClick={archiveConflict}>保留记录并重新设置</button>}</div>}
    {settings && !pending && <div className="quality-actions"><button className="primary" type="button" disabled={busy || loading || denied || sessionEnded || Boolean(storageError) || (settings.enabled ? settings.can_disable : settings.can_enable) !== true} onClick={() => { void change(!settings.enabled) }}>{settings.enabled ? '关闭图片识别' : '开启图片识别'}</button></div>}
    {!settings && !loading && !sessionEnded && <button className="secondary" type="button" onClick={() => { void read() }}>{denied ? '重新读取权限' : '重新读取设置'}</button>}
  </section>
}
