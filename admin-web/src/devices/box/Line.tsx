// 盒子页各张卡片共用的一行“名目 内容 按钮”，和几个写法。
import type { ReactNode } from 'react'
import { busCountFrom } from '../../busName'
import { shortDateTime } from '../../timeText'
import type { BoxDetail, Reading } from '../devices.api'
import { unitText } from '../../insurerScreen/model'

export function Line({ name, children, action }: { name: string; children: ReactNode; action?: ReactNode }) {
  return <div className="box-line"><span className="devices-muted">{name}</span><div className="box-line__value">{children}</div>{action}</div>
}

/** “12-16 10:00”，不带秒。 */
export const when = (value: string | null) => shortDateTime(value).replace(/:\d\d$/, '')
export const day = (value: string) => shortDateTime(value).split(' ')[0]
/** “2027 年 1 月 8 日”，东八区。 */
export const fullDay = (value: string) => new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric' }).format(new Date(value)).replace(/^(\d+)\/(\d+)\/(\d+)$/, '$1 年 $2 月 $3 日')
export const readingText = (item: Reading) => item.value === null ? '—' : `${Number(item.value.toPrecision(6))}${unitText(item.unit) && ` ${unitText(item.unit)}`}`

/** 这台盒子有几路：按塘成员看不到通信参数，用探头接过的路数。 */
export const busCount = (detail: BoxDetail) => detail.technical?.buses.length || busCountFrom('', detail.probes.map(probe => probe.bus_id))
/** “第 1 路”；只有一路的盒子返回空。 */
export const busLabel = (busId: string, count: number) => count > 1 ? `第 ${/(\d+)$/.exec(busId)?.[1] ?? busId} 路` : ''
