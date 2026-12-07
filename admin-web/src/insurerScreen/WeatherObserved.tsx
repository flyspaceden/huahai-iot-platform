// 基地气象站实测的七项小格子（顺序、标签、单位都照后端 weather_observed.read 给的，前端不改名）。
// 30 分钟到 6 小时没更新的（STALE）在数值下面写多久以前；没有数据的写“无数据”；近 24 小时雨量有中断时加说明。
// 基地没配气象站时整块写“这个基地还没有气象站”；后端读实测出错（error）时写“气象站实测暂时读不到”。
import type { Observed, ObservedItem } from './insurerScreen.api'

const MINUTE = 60_000
const UNREADABLE = '气象站实测暂时读不到'

/** STALE 的“X 分钟前”（不满 60 分钟）或“X 小时前”（向下取整）；和小程序 field-monitor.observedView 同一规则。 */
export function agoText(observedAt: string | null, now = Date.now()): string {
  const at = observedAt ? Date.parse(observedAt) : NaN
  if (!Number.isFinite(at)) return ''
  const minutes = Math.max(0, Math.floor((now - at) / MINUTE))
  return minutes < 60 ? `${minutes} 分钟前` : `${Math.floor(minutes / 60)} 小时前`
}

/** 一项的数值、单位和下方说明；没有数据时不带单位。 */
export function observedTile(item: ObservedItem, now = Date.now()): { value: string; unit: string; note: string; empty: boolean } {
  const empty = item.state === 'NO_DATA' || item.value_text === null || item.value_text === ''
  const notes = [
    !empty && item.state === 'STALE' ? agoText(item.observed_at, now) : '',
    !empty && item.incomplete ? '数据有中断，实际可能更多' : '',
  ].filter(Boolean)
  return { value: empty ? '无数据' : item.value_text!, unit: empty ? '' : item.unit ?? '', note: notes.join(' · '), empty }
}

/** observed 缺失（后端还没给这个键）也按“暂时读不到”处理，不当成没有气象站。 */
export default function WeatherObserved({ observed }: { observed: Observed | null | undefined }) {
  if (!observed || observed.error) return <p className="isc-muted">{UNREADABLE}</p>
  if (!observed.configured) return <p className="isc-muted">这个基地还没有气象站</p>
  if (!observed.items.length) return <p className="isc-muted">{UNREADABLE}</p>
  const now = Date.now()
  return <div className="isc-reads isc-observed">{observed.items.map(item => {
    const tile = observedTile(item, now)
    return <div key={item.code} className={tile.empty ? 'isc-observed__empty' : undefined}>
      <small>{item.label}</small><b>{tile.value}</b>{tile.unit && <small>{tile.unit}</small>}
      {tile.note && <small className={item.state === 'STALE' ? 'st-warn' : undefined}>{tile.note}</small>}
    </div>
  })}</div>
}
