// 照片和存证都是新的在前、只能往前翻：选一天，直接从那天读起。
import { useRef, useState } from 'react'
import { Button, chinaDay, type ServerList, type ServerPage } from '../design'

const today = () => chinaDay(Date.now())
/** 那天的下一天：接口只给比它早的。 */
export const nextDay = (day: string) => chinaDay(Date.parse(`${day}T00:00:00+08:00`) + 86_400_000)

export function DayJump({ day, onDay }: { day: string; onDay: (day: string) => void }) {
  const [typed, setTyped] = useState(day)
  const change = (value: string) => { setTyped(value); onDay(value) }
  return <div className="field-cameras-jump">
    <label>跳到<input type="date" className="ds-control" aria-label="跳到某一天" value={typed} min="2020-01-01" max={today()} onChange={event => {
      const { value, validity } = event.target
      // 年份还没输完时不去读
      if (validity.badInput) return
      if (value && (value < '2020-01-01' || value > today())) setTyped(value)
      else change(value)
    }} /></label>
    {day && <Button variant="text" size="sm" onClick={() => change('')}>回到最新</Button>}
  </div>
}

/** 一页就看完时不摆“跳到某一天”；摆出来以后就一直在，换日期重读时不闪掉。 */
export function useJumpable<P extends ServerPage<unknown>>(list: ServerList<P>, day: string) {
  const long = useRef(false)
  if (day || list.page > 1 || list.hasMore) long.current = true
  return long.current ? list : { ...list, all: 0 }
}
