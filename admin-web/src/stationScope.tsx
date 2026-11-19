// 基地级旧页面的范围条：main 顶部一行“基地 [下拉]”，有塘口选择的页面把塘口下拉并入同一行（窄屏自动换行）。
// 视觉与新页面的“公司”筛选一致（design 的 Toolbar + Select）。
import type { ReactNode } from 'react'
import { Select, Toolbar } from './design'
import type { AdminPage } from './AdminSidebar'
import type { Station } from './types'
import './station-scope.css'

/** 需要选基地的旧页面（实际使用当前基地的页面）。 */
export const stationScopedPages: readonly AdminPage[] = [
  'overview', 'stations', 'gateways', 'gateway-onboarding', 'mqtt', 'sensors', 'sensor-config', 'sensor-templates', 'gateway-apps',
  'inspections', 'telemetry', 'ingress', 'corrections', 'protocol', 'security', 'advice',
]

const storageKey = (userId?: string) => `huahai.admin.station.${userId ?? 'anonymous'}`
/** 本用户上次选择的基地（读不到本机存储时当作没有）。 */
export function rememberedStation(userId?: string): string | null {
  try { return window.localStorage.getItem(storageKey(userId)) } catch { return null }
}
export function rememberStation(userId: string | undefined, stationId: string | undefined) {
  if (!stationId) return
  try { window.localStorage.setItem(storageKey(userId), stationId) } catch { /* 本机存储不可用时只是下次不记住。 */ }
}

/**
 * 默认基地：地址栏 station_id > 本用户上次选择 > 第一个在用且有网关或探头的基地 > 第一个在用基地
 * > 第一个有设备的基地 > 第一个基地。优先在用（ACTIVE）基地：停用/维护中的基地不在摘要目录里，选它做默认会在刷新后被换掉。
 */
export function defaultStation(stations: readonly Station[], requestedId: string | null, remembered: string | null): Station | undefined {
  const byId = (id: string | null) => (id ? stations.find(station => station.id === id) : undefined)
  const hasDevices = (station: Station) => (station.gatewayCount ?? 0) > 0 || (station.sensorCount ?? 0) > 0
  const active = (station: Station) => station.status === 'ACTIVE' || station.rawStatus === 'ACTIVE'
  return byId(requestedId)
    ?? byId(remembered)
    ?? stations.find(station => active(station) && hasDevices(station))
    ?? stations.find(active)
    ?? stations.find(hasDevices)
    ?? stations[0]
}

/** 范围条里的“基地”下拉（独立导出，塘口范围条把它放在塘口前面）。 */
export function StationSelect({ stations, value, onChange }: { stations: readonly Station[]; value: string; onChange: (code: string) => void }) {
  return <Select label="基地" aria-label="当前基地" fieldClassName="station-scope__field" value={value} placeholder={stations.length ? undefined : '暂无基地'}
    options={stations.map(station => ({ value: station.code, label: station.name }))} onChange={event => onChange(event.target.value)} />
}

/** 范围条外框：一行，放不下时换行；children 是基地/塘口下拉，end 是靠右的按钮。 */
export function ScopeBar({ children, end, footer }: { children: ReactNode; end?: ReactNode; footer?: ReactNode }) {
  return <section className="station-scope" aria-label="基地与塘口范围">
    <Toolbar label="当前范围" end={end}>{children}</Toolbar>
    {footer}
  </section>
}
