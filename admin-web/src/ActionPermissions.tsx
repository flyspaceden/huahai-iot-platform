import { useEffect, useRef, useState } from 'react'
import { farmError } from './api/farm'

export interface ActionPermission { code: string; label: string; group: string; delegable?: boolean; platform_only?: boolean; deprecated?: boolean }
export interface PermissionGrant { permission_code: string; allowed: boolean }
export interface PermissionState { version: number; grants: PermissionGrant[]; effective_permissions: string[]; is_company_permission_owner?: boolean }
export function samePermissionGrants(actual: unknown, expected: unknown): boolean {
  const normalize = (value: unknown) => {
    if (!Array.isArray(value)) return null
    const codes = new Set<string>(), rows: string[] = []
    for (const item of value) {
      if (!item || typeof item.permission_code !== 'string' || !item.permission_code.trim() || item.permission_code !== item.permission_code.trim() || typeof item.allowed !== 'boolean' || codes.has(item.permission_code)) return null
      codes.add(item.permission_code); rows.push(JSON.stringify([item.permission_code, item.allowed]))
    }
    return rows.sort()
  }
  const left = normalize(actual), right = normalize(expected)
  return left !== null && right !== null && JSON.stringify(left) === JSON.stringify(right)
}
export default function ActionPermissions({ catalog, current, onSave, mutationContext = '', disabledCodes = [], canGrantPlatform = false, onPendingChange, onMutationPendingChange, onDiscard }: { catalog: ActionPermission[]; current: PermissionState; onSave: (grants: PermissionGrant[], commandId: string) => Promise<void>; mutationContext?: string; disabledCodes?: string[]; canGrantPlatform?: boolean; onPendingChange?: (pending: boolean) => void; onMutationPendingChange?: (pending: boolean) => void; onDiscard?: () => void }) {
  const [grants, setGrants] = useState<PermissionGrant[]>(current.grants), [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [search, setSearch] = useState('')
  const [baseline, setBaseline] = useState(current.grants), baselineContext = useRef(mutationContext)
  const lock = useRef(false), command = useRef({ body: '', id: crypto.randomUUID() })
  const pending = useRef<{ grants: PermissionGrant[]; id: string; context: string; save: typeof onSave } | null>(null), notify = useRef(onPendingChange), notifyMutation = useRef(onMutationPendingChange)
  const dirty = !samePermissionGrants(grants, baseline) || mutationContext !== baselineContext.current
  notify.current = onPendingChange
  notifyMutation.current = onMutationPendingChange
  useEffect(() => { notify.current?.(busy || uncertain || dirty); return () => notify.current?.(false) }, [busy, uncertain, dirty])
  useEffect(() => { notifyMutation.current?.(busy || uncertain); return () => notifyMutation.current?.(false) }, [busy, uncertain])
  useEffect(() => {
    if (!busy && !uncertain && !dirty) return
    const guard = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', guard); return () => window.removeEventListener('beforeunload', guard)
  }, [busy, uncertain, dirty])
  const visibleCatalog = catalog.filter(item => !item.deprecated)
  const shownCatalog = visibleCatalog.filter(item => !search || item.label.includes(search))
  const groups = Array.from(new Set(shownCatalog.map(item => item.group)))
  return <section className="farm-permission-editor" aria-label="成员功能权限"><label className="farm-search">查找功能<input type="search" aria-label="查找功能权限" value={search} onChange={event => setSearch(event.target.value)} /></label><form onSubmit={async event => { event.preventDefault(); if (lock.current) return; lock.current = true; setBusy(true); setError(''); try { const editableGrants = grants.filter(grant => { const permission = catalog.find(item => item.code === grant.permission_code); return permission?.deprecated === true || permission?.delegable !== false }); const body = JSON.stringify([editableGrants, mutationContext]); if (!pending.current && command.current.body !== body) command.current = { body, id: crypto.randomUUID() }; pending.current ??= { grants: editableGrants.map(item => ({ ...item })), id: command.current.id, context: mutationContext, save: onSave }; const frozen = pending.current; await frozen.save(frozen.grants, frozen.id); pending.current = null; setBaseline(frozen.grants); setGrants(frozen.grants); baselineContext.current = frozen.context; setUncertain(false) } catch (reason) { setError(farmError(reason)); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0; const unknown = uncertain || !code || status >= 500 || [408, 429].includes(status) || /NETWORK|HTTP_(?:2|5|408|429)|RETRYABLE|RESPONSE_INVALID/.test(code); setUncertain(unknown); if (!unknown) pending.current = null } finally { lock.current = false; setBusy(false) } }}><fieldset disabled={busy || uncertain}>{groups.map(group => <section className="farm-section" key={group}>{shownCatalog.filter(item => item.group === group).map(permission => {
    const grant = grants.find(item => item.permission_code === permission.code)
    return <label className="farm-permission-row" key={permission.code}><span>{permission.label}</span><small>{permission.delegable === false ? '身份限定；' : permission.platform_only ? '平台限定；' : ''}当前{current.effective_permissions.includes(permission.code) ? '允许' : '不允许'}</small><select aria-label={permission.label} disabled={permission.delegable === false || permission.platform_only === true && !canGrantPlatform || disabledCodes.includes(permission.code)} value={grant ? grant.allowed ? 'allow' : 'deny' : 'baseline'} onChange={event => setGrants(previous => [...previous.filter(item => item.permission_code !== permission.code), ...(event.target.value === 'baseline' ? [] : [{ permission_code: permission.code, allowed: event.target.value === 'allow' }])])}><option value="baseline">沿用职责基线</option><option value="allow">单独允许</option><option value="deny">单独禁止</option></select></label>
  })}</section>)}</fieldset>{uncertain && <p role="status">保存结果尚未确认，请用原操作核对。</p>}{error && <p className="form-error" role="alert">{error}</p>}<div className="farm-actions">{dirty && <button className="secondary" type="button" disabled={busy || uncertain} onClick={() => { setGrants(baseline); pending.current = null; command.current = { body: '', id: crypto.randomUUID() }; setError(''); if (onDiscard) onDiscard(); else baselineContext.current = mutationContext }}>放弃未保存权限</button>}<button className="primary" type="submit" disabled={busy}>{busy ? '正在保存…' : uncertain ? '用原操作重试权限' : '保存功能权限'}</button></div></form></section>
}
