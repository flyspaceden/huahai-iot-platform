// 盒子页已经读到盒子在哪口塘：直接填好塘上下文，当场读、改地址、校准、升级这些旧组件不用改就能用。
// 不画选塘的条，不改地址栏。盒子没装时上下文是 null，这些组件不要显示。
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { AdminPondContext, type AdminPondValue } from '../AdminPondContext'
import { PermissionContext } from '../PermissionContext'
import type { BoxDetail } from './devices.api'

let serial = 0
const STOP_EVENTS = ['huahai-admin-session-ended', 'huahai-permissions-changed']

const StoppedContext = createContext(false)
/** 停住了没有：没权限或权限变了。在 BoxPondProvider 里面用，为 true 时给“重新读取”，读到新的 detail 就恢复。 */
export const useBoxPondStopped = () => useContext(StoppedContext)

/** onRefresh：里面的组件要求重读时叫盒子页重新读资料。没权限、权限变了以后要等新的 detail 才能接着用。 */
export default function BoxPondProvider({ detail, children, onRefresh }: { detail: BoxDetail; children: ReactNode; onRefresh?: () => void }) {
  const permission = JSON.stringify(useContext(PermissionContext))
  const { box, unit, station } = detail
  const [stop, setStop] = useState<{ detail: BoxDetail } | null>(null)
  const blocked = stop?.detail === detail
  // 盒子、塘、权限一变就是新范围，迟到的回应对不上就丢掉；同一台盒子重读资料不算变
  const scope = useMemo(() => ({ key: `${++serial}:${unit?.unit_id ?? ''}` }), [box.gateway_id, unit?.unit_id, unit?.organization_id, station.station_id, permission, stop, blocked])
  const latest = useRef({ scope, detail }), alive = useRef(true), stopped = useRef<object | null>(null)
  latest.current = { scope, detail }
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    // stopped 当场生效，不等下一次渲染
    const end = () => { stopped.current = latest.current.scope; setStop({ detail: latest.current.detail }) }
    for (const name of STOP_EVENTS) window.addEventListener(name, end)
    return () => { for (const name of STOP_EVENTS) window.removeEventListener(name, end) }
  }, [])

  // 停住时 unit 照给：还开着的旧窗口画面上要用它。请求由 isCurrent 挡住
  const value: AdminPondValue | null = unit && {
    unit,
    station: { id: station.station_id, code: station.code, name: station.name, organizationId: unit.organization_id, status: station.status },
    gateways: [{
      id: box.gateway_id, stationId: station.station_id, unitId: unit.unit_id, code: box.gateway_code, name: box.name, stationCode: station.code,
      serialNo: box.serial_no ?? '', firmware: '', lastSeen: box.last_contact_at ?? '', status: box.attention ? '需关注' : '正常',
      rawStatus: detail.technical?.auth_status, version: box.gateway_version, source: 'DEVICE',
    }],
    gatewaysLoading: false, gatewaysError: '',
    canWrite: !blocked && unit.status === 'ACTIVE' && station.status !== 'INACTIVE',
    scope, scopeKey: scope.key,
    isCurrent: () => !blocked && alive.current && latest.current.scope === scope && stopped.current !== scope,
    refresh: () => onRefresh?.(),
    invalidate: () => { stopped.current = scope; setStop({ detail: latest.current.detail }) },
  }
  return <AdminPondContext.Provider value={value}><StoppedContext.Provider value={blocked}>{children}</StoppedContext.Provider></AdminPondContext.Provider>
}
