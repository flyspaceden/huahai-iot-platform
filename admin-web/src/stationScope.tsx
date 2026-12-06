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

export type PondProbeOperation = 'gateways' | 'sensors' | 'telemetry'
/**
 * 当前基地有没有可访问的塘（只认在用的塘口；地块不算，旧后台不带 unit_type 的按塘口）。读不到（无权限、网络）时返回 null，不当作“没有”。
 * 落地探测只为“没指定基地时先落到哪个基地”服务：只有地块的基地不当作首选，用户仍可在基地下拉里手选它再选地块。
 */
async function hasAccessiblePond(stationId: string, operation: PondProbeOperation, read: (path: string) => Promise<unknown>): Promise<boolean | null> {
  try {
    const result = await read('/ponds?' + new URLSearchParams({ station_id: stationId, operation }))
    const items = result && typeof result === 'object' && Array.isArray((result as { items?: unknown }).items) ? (result as { items: Array<{ status?: unknown; unit_type?: unknown }> }).items : null
    return items ? items.some(item => item?.status === 'ACTIVE' && (item.unit_type === undefined || item.unit_type === 'POND')) : null
  } catch { return null }
}

/** 落地探测最多看 30 个候选，同时最多读 3 个。 */
export const PROBE_LIMIT = 30
export const PROBE_PARALLEL = 3
let probe: { key: string; result: Promise<string | null> } | null = null
/** 登出/换账号时清掉本会话的“有塘基地”探测结果。 */
export function resetPondProbe() { probe = null }

/**
 * 落地时（地址栏没有基地、也没有上次选择）找一个“在用且当前账号至少有一口可访问的塘”的基地：
 * 先看按原规则选出的默认基地，再依次看其他在用基地（有设备的在前），最多 30 个；同时最多读 3 个（共用读取队列的 4 路并发，留一路给页面），
 * 按候选顺序裁决：排在前面的候选优先，即使后面的先返回；一旦确定最靠前的有塘基地就停止，不再发新的读取。
 * 候选只取 eligible 通过的基地（当前页面与探测操作在该基地所属公司有权限）。
 * 本会话只探测一次（同一账号、同一批候选复用结果）；不阻塞首屏，调用方拿到结果后再决定是否切换。
 * 某个基地读失败（无权限、网络）只跳过它；都找不到时返回 null，退回原规则。
 */
export function stationWithPonds(stations: readonly Station[], first: Station | undefined, operation: PondProbeOperation, read: (path: string) => Promise<unknown>, account = '', eligible: (station: Station) => boolean = () => true): Promise<string | null> {
  // 候选只保留“当前页面在该基地所属公司有权限、且该公司允许探测操作”的在用基地，不会把用户带到显示“无权限”的基地
  const active = stations.filter(station => station.id && station.status === 'ACTIVE' && eligible(station))
  const devices = (station: Station) => (station.gatewayCount ?? 0) > 0 || (station.sensorCount ?? 0) > 0
  const ordered = [...(first?.id && first.status === 'ACTIVE' && eligible(first) ? [first] : []), ...active.filter(devices), ...active.filter(station => !devices(station))]
    .filter((station, index, list) => list.findIndex(other => other.id === station.id) === index).slice(0, PROBE_LIMIT)
  const key = account + '|' + operation + '|' + ordered.map(station => station.id).join(',')
  if (probe?.key === key) return probe.result
  const result = new Promise<string | null>(resolve => {
    // found[i]：undefined = 还没读完；true/false = 有/没有可访问塘（读不到按 false，只跳过这个基地）
    const found: Array<boolean | undefined> = new Array(ordered.length)
    let next = 0, running = 0, done = false
    const settle = () => {
      if (done) return
      for (let i = 0; i < ordered.length; i += 1) {
        if (found[i] === undefined) return   // 更靠前的候选还没结果：继续等
        if (found[i]) { done = true; resolve(ordered[i].id!); return }
      }
      if (next >= ordered.length && running === 0) { done = true; resolve(null) }
    }
    const launch = () => {
      while (!done && running < PROBE_PARALLEL && next < ordered.length) {
        const index = next++
        running += 1
        void hasAccessiblePond(ordered[index].id!, operation, read).then(value => {
          running -= 1
          found[index] = value === true
          settle()
          launch()
        })
      }
      settle()
    }
    launch()
  })
  probe = { key, result }
  return result
}
