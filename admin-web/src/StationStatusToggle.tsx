import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'

type Status = { status: string; version?: number }
type Attempt = { target: string; version: number; key: string }
export default function StationStatusToggle({ code, name, status, version, allowed, onRefresh }: { code: string; name: string; status: string; version?: number; allowed: boolean; onRefresh: () => void }) {
  const permission = usePermissionCheck()
  const canToggle = permission(`/stations/${code}/transition`, 'POST', allowed)
  const [current, setCurrent] = useState<Status>({ status, version })
  const [busy, setBusy] = useState(false), [message, setMessage] = useState(''), [uncertain, setUncertain] = useState(false)
  const latest = useRef(current), attempt = useRef<Attempt | null>(null), locked = useRef(false), alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    if (version !== undefined && version >= (latest.current.version ?? 0)) {
      latest.current = { status, version }; setCurrent(latest.current)
      if (attempt.current && version > attempt.current.version) { attempt.current = null; setUncertain(false); setMessage('基地状态已更新，请核对当前开关。') }
    }
  }, [status, version])
  const toggle = async () => {
    if (locked.current || !canToggle || adminApi.mode !== 'api' || !latest.current.version || !['ACTIVE', 'INACTIVE'].includes(latest.current.status)) return
    if (!attempt.current) attempt.current = { target: latest.current.status === 'ACTIVE' ? 'INACTIVE' : 'ACTIVE', version: latest.current.version, key: crypto.randomUUID() }
    const request = attempt.current
    locked.current = true; setBusy(true); setMessage('')
    try {
      const result = await adminApi.mutate<Record<string, unknown>>(`/stations/${encodeURIComponent(code)}/transition`, 'POST', { target_status: request.target, version: request.version }, { version: request.version, idempotencyKey: request.key })
      if (!alive.current) return
      if (result.status !== request.target || typeof result.version !== 'number' || result.version <= request.version) throw { reasonCode: 'ADMIN_RESPONSE_INVALID' }
      const superseded = result.version < (latest.current.version ?? 0)
      if (!superseded) { latest.current = { status: result.status, version: result.version }; setCurrent(latest.current) }
      attempt.current = null; setUncertain(false); setMessage(superseded ? '基地状态已有更新，请核对当前开关。' : request.target === 'ACTIVE' ? '基地已启用' : '基地已停用'); onRefresh()
    } catch (error) {
      if (!alive.current) return
      if ((latest.current.version ?? 0) > request.version && attempt.current !== request) {
        setUncertain(false); setMessage('基地状态已有更新，请核对当前开关。'); onRefresh(); return
      }
      const reason = error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
      const business = reason === 'STATION_ACTIVE_GATEWAYS_PRESENT' ? '这个基地名下还有盒子，暂时不能停用。' : reason === 'STATION_GATEWAYS_INSTALLED_ELSEWHERE' ? '有盒子是在这个基地接入的，现在装在别的基地，停用会让它停止上报，请联系平台。' : reason === 'STATION_ACTIVE_ORGANIZATION_REQUIRED' ? '请先启用所属经营主体，再启用基地。' : ''
      const denied = Boolean(business) || !/RESPONSE_INVALID/.test(reason) && /VERSION|CONFLICT|IF_MATCH|FORBIDDEN|INVALID|REQUIRED|NOT_FOUND|AUTH_SESSION_/.test(reason)
      if (reason.startsWith('AUTH_SESSION_')) window.dispatchEvent(new Event('huahai-admin-session-ended'))
      if (denied) { attempt.current = null; setUncertain(false); setMessage(business || (/FORBIDDEN/.test(reason) ? '没有修改该基地状态的权限。' : '状态未切换，请刷新后核对当前状态。')) }
      else { setUncertain(true); setMessage('结果待确认，可点击开关用原请求重试。') }
      onRefresh()
    } finally { locked.current = false; if (alive.current) setBusy(false) }
  }
  const known = ['ACTIVE', 'INACTIVE'].includes(current.status)
  return <div className="station-status-control">
    <div><button type="button" role="switch" aria-label={`${name}的启用状态`} aria-checked={current.status === 'ACTIVE'} aria-busy={busy} disabled={busy || !canToggle || adminApi.mode !== 'api' || !current.version || !known} title={!known ? '维护状态请使用高级维护' : undefined} onClick={() => void toggle()} className={`station-status-switch ${current.status === 'ACTIVE' ? 'is-on' : ''}`}><span className="station-switch-track" aria-hidden="true"><i /></span></button><span>{current.status === 'ACTIVE' ? '已启用' : current.status === 'INACTIVE' ? '未启用' : current.status === 'MAINTENANCE' ? '维护中' : '状态待核对'}</span></div>
    {message && <small role={uncertain ? 'alert' : 'status'}>{message}</small>}
  </div>
}
